import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from coolmemo_app import config, drive_sync, google_api, google_calendar, server, storage, sync, task_sync
from coolmemo_app.drive_sync import KST
from tests.fake_google import FakeGoogle, error

# 지어낸 쪽지와 가짜 Google만 쓴다. 진짜 네트워크를 부르면 바로 실패한다.
MONDAY = datetime(2027, 1, 4, 7, 0, tzinfo=KST)


class GoogleCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.received, self.docs, self.db = self.root / "received", self.root / "docs", self.root / "sample.udb"
        self.received.mkdir()
        self.docs.mkdir()
        self.make_db()
        self.google = FakeGoogle()
        self.token = {"access_token": "fake", "scope": google_calendar.SCOPES}
        for target, name, value in (
            (storage, "STATE_DB", self.root / "state.sqlite"), (storage, "ensure_directories", lambda: None),
            (config, "SETTINGS_FILE", self.root / "settings.json"), (config, "ensure_directories", lambda: None),
            (config, "get_source_db", lambda: self.db), (server, "get_source_db", lambda: self.db),
            (google_calendar, "load_token", lambda: self.token), (google_calendar, "access_token", lambda: "fake"),
            (google_api, "send", self.google.send), (google_api._OPENER, "open", mock.Mock(side_effect=AssertionError("network"))),
            (google_api.time, "sleep", lambda seconds: None), (drive_sync, "QUIET_SECONDS", 0),
            (drive_sync, "default_received_dir", lambda: ""),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        drive_sync._SEEN.clear()
        drive_sync._FIRST.clear()
        sync._LOCAL["key"] = None
        sync._PREVIEW["id"] = ""
        sync.STATE.update(error="", counts={}, last=0)

    def make_db(self):
        with closing(sqlite3.connect(self.db)) as con:
            for table, day, person in (("tbl_recv", "ReceiveDate", "Sender"), ("tbl_send", "SendDate", "Receiver")):
                con.execute(f"CREATE TABLE {table} (MessageKey INTEGER, Title TEXT, {person} TEXT, {person}Key TEXT, {day} TEXT,"
                            " MessageText TEXT, MessageBody TEXT, FilePath TEXT, DeletedDate TEXT)")
            con.executemany("INSERT INTO tbl_recv VALUES (?, '', '가나다', '|1|1201|', ?, ?, '', ?, ?)", [
                (1, "2026/12/31 23:59:59 (목)", "작년 쪽지입니다.", "", ""),
                (2, "2027/01/01 00:00:00 (금)", "계획서를 1월 5일까지 제출해 주세요.\n<b>둘째 줄</b>", "|1|5;5|C:\\x|계획서.hwp|1|", ""),
                (3, "2027/01/02 09:00:00 (토)", "지운 쪽지입니다.", "", "2027/01/03"),
            ])
            con.execute("INSERT INTO tbl_send VALUES (11, '제목', '라마바', '|1|1305|', '2027/01/03 10:00:00 (일)', '보낸 글입니다.', '', '', '')")
            con.commit()

    def turn_on(self, *features):
        sync._save(received_dir=str(self.received), docs_dir=str(self.docs), **{name: True for name in features})

    def run_sync(self, now=None):
        self.assertTrue(sync.run_once(now))
        return sync.STATE["counts"]

    def put(self, folder, name, data=b"12345", new=True):
        path = folder / name
        path.write_bytes(data)
        if new:
            return path
        return path

    def born_after_start(self):
        """파일이 생긴 때를 바꿀 수 없으니 기준 날짜를 옮긴다."""
        patcher = mock.patch.object(drive_sync, "file_start", lambda: datetime(2020, 1, 1, tzinfo=KST))
        patcher.start()
        self.addCleanup(patcher.stop)


class SwitchTests(GoogleCase):
    def test_scopes_are_limited(self):
        self.assertEqual({"drive.file", "tasks", "calendar.events", "calendar.calendarlist.readonly"},
                         {scope.rsplit("/", 1)[1] for scope in google_calendar.SCOPES.split()})

    def test_everything_is_off_by_default(self):
        self.assertFalse(any(sync.settings()[name] for name in sync.FEATURES))
        self.assertFalse(sync.run_once())
        self.assertEqual([], self.google.calls)

    def test_enable_needs_permission_and_preview(self):
        with self.assertRaises(ValueError):
            sync.enable("notes", True, "")
        shown = sync.preview()
        self.token = {"scope": google_api.TASKS_SCOPE}
        with self.assertRaises(ValueError):
            sync.enable("notes", True, shown["id"])
        sync.enable("tasks", True, shown["id"])
        self.assertEqual([False, False, True, False], [sync.settings()[name] for name in sync.FEATURES])

    def test_preview_counts_without_uploading(self):
        self.born_after_start()
        sync.set_folder("received", self.received)
        self.put(self.received, "가.txt")
        shown = sync.preview()
        self.assertEqual((2, 1), (shown["notes"]["count"], shown["notes"]["older"]))
        self.assertEqual({"count": 1, "bytes": 5}, shown["received"])
        self.assertEqual(600, shown["free"])
        self.assertEqual({"GET"}, {method for method, _ in self.google.calls})

    def test_turning_off_midway_stops(self):
        self.turn_on("notes")
        original = drive_sync.upload_note

        def once(note, folders, files):
            original(note, folders, files)
            sync.enable("notes", False)

        with mock.patch.object(drive_sync, "upload_note", once):
            self.assertEqual(1, self.run_sync()["notes"])

    def test_lost_login_is_reported(self):
        self.turn_on("notes")
        self.google.faults.append(("GET", "drive/v3/files", error(401)))
        self.run_sync()
        self.assertIn("다시 연결", sync.STATE["error"])
        with mock.patch.object(google_calendar, "access_token", side_effect=RuntimeError('{"error": "invalid_grant"}')):
            self.run_sync()
        self.assertIn("다시 연결", sync.STATE["error"])


class NoteTests(GoogleCase):
    def test_new_notes_become_documents_once(self):
        self.turn_on("notes")
        self.assertEqual(2, self.run_sync()["notes"])
        self.assertEqual(0, self.run_sync()["notes"])
        docs = [item for item in self.google.files.values() if item.get("mimeType") == drive_sync.DOC_MIME]
        self.assertEqual(2, len(docs))
        received = next(item for item in docs if "받음" in item["name"])
        self.assertIn("2027-01-01 받음 가나다 - 계획서를", received["name"])
        self.assertIn("&lt;b&gt;둘째 줄&lt;/b&gt;", received["data"])
        self.assertIn("계획서.hwp", received["data"])
        month = self.google.files[received["parents"][0]]
        group = self.google.files[month["parents"][0]]
        root = self.google.files[group["parents"][0]]
        self.assertEqual(["2027-01", "쪽지", "업무 알림"], [month["name"], group["name"], root["name"]])
        self.assertNotIn("parents", root)

    def test_lost_answer_does_not_duplicate(self):
        self.turn_on("notes")
        self.google.faults += [("POST", "/drive/v3/files?", "lost"), ("POST", "uploadType=multipart", "lost")]
        for _ in range(4):
            self.run_sync()
        self.assertEqual("", sync.STATE["error"])
        names = [item["name"] for item in self.google.files.values()]
        self.assertEqual(sorted(set(names)), sorted(names))
        self.assertEqual(5, len(names))

    def test_lost_local_record_reuses_drive_files(self):
        self.turn_on("notes")
        self.run_sync()
        drive_sync.reset()
        self.run_sync()
        self.assertEqual(5, len(self.google.files))

    def test_removed_folder_stops_until_reset(self):
        self.turn_on("notes")
        self.run_sync()
        root = self.google.named("업무 알림")[0]
        root["trashed"] = True
        with closing(sqlite3.connect(self.db)) as con:
            con.execute("INSERT INTO tbl_send VALUES (12, '', '라마바', '|1|1305|', '2027/01/04 10:00:00 (월)', '글', '', '', '')")
            con.commit()
        before = len(self.google.files)
        self.run_sync()
        self.assertIn("'업무 알림' 폴더", sync.STATE["error"])
        self.assertEqual(before, len(self.google.files))

    def test_temporary_errors_are_retried(self):
        self.turn_on("notes")
        self.google.faults += [("GET", "drive/v3/files", error(503)), ("POST", "/drive/v3/files?", error(403, "userRateLimitExceeded"))]
        self.assertEqual(2, self.run_sync()["notes"])

    def test_full_storage_stops(self):
        self.turn_on("notes")
        self.google.faults.append(("POST", "uploadType=multipart", error(403, "storageQuotaExceeded")))
        self.run_sync()
        self.assertIn("저장 공간", sync.STATE["error"])
        self.assertEqual(1, self.google.count("POST", "uploadType=multipart"))


class StartDateTests(GoogleCase):
    def names(self):
        return sorted(item["name"][:10] for item in self.google.files.values() if item.get("mimeType") == drive_sync.DOC_MIME)

    def test_earlier_date_needs_a_new_preview_then_adds_old_notes(self):
        self.turn_on("notes", "files", "tasks")
        self.run_sync()
        shown = sync.preview()
        sync.set_start_dates({"start_date": "2025-01-01"})
        self.assertEqual([False, False, True], [sync.settings()[name] for name in ("notes", "files", "tasks")])
        with self.assertRaises(ValueError):
            sync.enable("notes", True, shown["id"])
        shown = sync.preview()
        self.assertEqual((1, 0), (shown["notes"]["count"], shown["notes"]["older"]))
        sync.enable("notes", True, shown["id"])
        self.run_sync()
        self.assertEqual(["2026-12-31", "2027-01-01", "2027-01-03"], self.names())
        self.assertEqual(1, len(self.google.named("2026-12")))

    def test_later_date_keeps_running(self):
        self.turn_on("notes", "files")
        sync.set_start_dates({"start_date": "2027-01-03"})
        self.assertTrue(sync.settings()["notes"] and sync.settings()["files"])
        self.run_sync()
        self.assertEqual(["2027-01-03"], self.names())

    def test_files_may_start_later_than_notes(self):
        sync.set_start_dates({"start_date": "2025-01-01", "files_start_date": "2027-01-02"})
        self.turn_on("notes", "files")
        self.run_sync()
        doc = next(item for item in self.google.files.values() if "받음" in item["name"] and "계획서" in item["name"])
        self.assertIn("계획서.hwp (저장하지 않음)", doc["data"])
        status = sync.status()
        self.assertEqual(("2025-01-01", "2027-01-02", False, "2026-12-31"),
                         tuple(status[name] for name in ("start_date", "files_start_date", "files_start_same", "oldest")))
        sync.set_start_dates({"files_start_date": ""})
        self.assertEqual(["2025-01-01"] * 2, [day.isoformat() for day in config.get_start_dates()])
        self.assertFalse(sync.settings()["files"])
        self.assertTrue(sync.settings()["notes"])

    def test_bad_dates_are_refused(self):
        for bad in ({"start_date": ""}, {"start_date": "1월"}, {"start_date": None}, {"files_start_date": "0001-01-01"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                sync.set_start_dates(bad)
        self.assertEqual("2027-01-01", config.get_start_dates()[0].isoformat())

    def test_long_backlog_continues_newest_first(self):
        self.turn_on("notes")
        with mock.patch.object(sync, "ROUND_SECONDS", 0):
            self.assertEqual((1, 1), (lambda c: (c["notes"], c["left"]))(self.run_sync()))
            self.assertEqual(["2027-01-03"], self.names())
            self.assertNotIn("left", {k: v for k, v in self.run_sync().items() if v})
        self.assertEqual(["2027-01-01", "2027-01-03"], self.names())

    def test_drive_trouble_does_not_stop_the_rest(self):
        self.turn_on("notes", "alerts")
        self.google.faults.append(("POST", "uploadType=multipart", error(403, "storageQuotaExceeded")))
        self.assertIn("alerts", self.run_sync())
        self.assertIn("저장 공간", sync.STATE["error"])


class FileTests(GoogleCase):
    def test_waits_then_uploads_and_links_note(self):
        self.born_after_start()
        self.turn_on("notes", "files")
        self.put(self.received, "계획서 (1).hwp")
        self.assertEqual((0, 1), (lambda c: (c["files"], c["waiting"]))(self.run_sync()))
        # 파일은 오늘 생겼으므로 쪽지가 그보다 앞서게 시계를 맞춘다.
        with mock.patch.object(drive_sync, "_born", lambda stat: MONDAY.timestamp()):
            drive_sync._SEEN.clear()
            self.run_sync()
            self.assertEqual(1, self.run_sync()["files"])
        item = self.google.named("계획서 (1).hwp")[0]
        self.assertIn("받은 때: 2027/01/01", item["description"])
        self.assertEqual("2027-01", self.google.files[item["parents"][0]]["name"])

    def test_same_content_is_uploaded_once(self):
        self.born_after_start()
        self.turn_on("files")
        self.put(self.received, "가.hwp")
        self.put(self.received, "~이상한 이름.tmp", b"other")
        self.put(self.docs, "나.hwp")
        self.run_sync()
        self.assertEqual(2, self.run_sync()["files"])
        self.assertEqual(0, self.run_sync()["files"])

    def test_old_received_files_are_left_alone(self):
        self.put(self.received, "가.hwp")
        self.turn_on("files")
        with mock.patch.object(drive_sync, "file_start", lambda: datetime(2100, 1, 1, tzinfo=KST)):
            self.run_sync()
            self.assertEqual({"notes": 0, "files": 0, "waiting": 0, "failed": 0}, self.run_sync())

    def test_docs_folder_takes_files_moved_in_later(self):
        self.put(self.docs, "있던 것.pdf", b"old")
        sync.set_folder("docs", self.docs)
        self.put(self.docs, "옮겨 온 것.pdf", b"moved")
        with mock.patch.object(drive_sync, "file_start", lambda: datetime(2100, 1, 1, tzinfo=KST)):
            self.assertEqual(["옮겨 온 것.pdf"], [item["name"] for item in drive_sync.new_files(str(self.docs), "docs")])

    @unittest.skipUnless(os.name == "nt", "Windows 전용")
    def test_file_being_written_waits(self):
        path = self.put(self.received, "가.hwp")
        with open(path, "ab"):
            self.assertTrue(drive_sync._being_written(str(path)))
        self.assertFalse(drive_sync._being_written(str(path)))

    def test_large_file_resumes(self):
        self.born_after_start()
        self.turn_on("files")
        data = os.urandom(6 * 1024 * 1024 + 17)
        self.put(self.received, "큰 파일.bin", data)
        self.run_sync()
        with mock.patch.object(drive_sync, "CHUNK", 2 * 1024 * 1024):
            self.google.faults += [("PUT", "/session/", ConnectionResetError()), ("PUT", "/session/", error(503))]
            self.assertEqual(1, self.run_sync()["files"])
        self.assertEqual(drive_sync._sha256(self.received / "큰 파일.bin"), self.google.named("큰 파일.bin")[0]["sha256Checksum"])

    def test_wrong_copy_is_trashed_and_retried(self):
        self.born_after_start()
        self.turn_on("files")
        self.put(self.received, "가.hwp")
        self.run_sync()
        with mock.patch.object(drive_sync, "_sha256", return_value="0" * 64):
            self.assertEqual(1, self.run_sync()["failed"])
        self.assertTrue(self.google.named("가.hwp")[0]["trashed"])
        self.run_sync()
        self.assertEqual(1, self.run_sync()["files"])

    def test_folders_may_not_overlap(self):
        sync.set_folder("received", self.received)
        with self.assertRaises(ValueError):
            sync.set_folder("docs", self.root)

    def test_very_long_path(self):
        folder = self.received
        for _ in range(8):
            folder = folder / ("긴" * 40)
        os.makedirs(drive_sync._long(folder))
        self.addCleanup(__import__("shutil").rmtree, drive_sync._long(self.received), True)
        Path(drive_sync._long(folder), "가.txt").write_bytes(b"1")
        self.born_after_start()
        self.assertEqual(["가.txt"], [item["name"] for item in drive_sync.new_files(str(self.received), "received")])


class LinkTests(GoogleCase):
    """쪽지 2번에는 5바이트짜리 계획서.hwp가 붙어 있다."""

    def setUp(self):
        super().setUp()
        self.born_after_start()
        self.born = {}
        patcher = mock.patch.object(
            drive_sync, "_born", lambda stat: self.born.get(stat.st_ino, datetime(2027, 1, 1, 1, tzinfo=KST).timestamp()))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.turn_on("notes", "files")

    def put_at(self, name, data, when, folder=None):
        path = self.put(folder or self.received, name, data)
        self.born[os.stat(path).st_ino] = when.timestamp()

    def add(self, table, key, when, files, text="글"):
        path = f"|{len(files)}|0;{';'.join(str(size) for _, size in files)}|" + "".join(f"C:\\x|{name}|1|" for name, _ in files)
        with closing(sqlite3.connect(self.db)) as con:
            con.execute(f"INSERT INTO {table} VALUES (?, '', '가나다', '|1|1201|', ?, ?, '', ?, '')", (key, when, text, path))
            con.commit()

    def doc(self, start):
        return next(item for item in self.google.files.values() if item["appProperties"]["coolmemoKey"].startswith(f"note-{start}-"))

    def info(self, start):
        return json.loads(self.doc(start)["description"])

    def test_link_is_there_from_the_start(self):
        self.put(self.received, "계획서 (1).hwp")
        self.assertEqual((1, 1), (self.run_sync()["notes"], sync.STATE["counts"]["waiting"]))  # 첨부 없는 쪽지만
        self.assertEqual((1, 1), (self.run_sync()["files"], sync.STATE["counts"]["notes"]))
        file, doc = self.google.named("계획서 (1).hwp")[0], self.doc("recv-2")
        url = f"https://drive.google.com/file/d/{file['id']}/view"
        self.assertIn(f'<p><b>첨부파일:</b> <a href="{url}">계획서.hwp</a></p>', doc["data"])
        self.assertEqual({"v": 1, "dir": "recv", "at": "2027-01-01T00:00:00+09:00",
                          "files": [{"name": "계획서.hwp", "id": file["id"], "url": url}]}, self.info("recv-2"))
        self.assertEqual({"v": 1, "dir": "send", "at": "2027-01-03T10:00:00+09:00", "files": []}, self.info("send-11"))
        self.assertNotIn("가나다", doc["description"])
        self.assertEqual(0, self.google.count("PATCH", "/files/"))
        calls = len(self.google.calls)
        self.run_sync()
        self.assertEqual(calls, len(self.google.calls))

    def late_file(self):
        self.run_sync()
        doc = self.doc("recv-2")
        self.assertIn("계획서.hwp (PC에 없음)", doc["data"])
        self.put(self.received, "계획서.hwp")
        self.run_sync()
        return doc

    def test_late_file_is_linked_in_the_same_document(self):
        doc = self.late_file()
        before = (doc["id"], doc["webViewLink"], doc["name"], doc["parents"], dict(doc["appProperties"]))
        self.assertEqual(1, self.run_sync()["linked"])
        self.assertIn('">계획서.hwp</a>', doc["data"])
        self.assertIn("둘째 줄", doc["data"])
        self.assertEqual(before, (doc["id"], doc["webViewLink"], doc["name"], doc["parents"], doc["appProperties"]))
        self.assertNotIn("linked", self.run_sync())
        self.assertEqual(1, self.google.count("PATCH", "/upload/"))

    def test_edited_document_is_left_alone(self):
        doc = self.late_file()
        doc.update(data="직접 적은 메모", modifiedTime="2030-01-01T00:00:00.000Z")
        for _ in range(3):
            self.assertEqual(1, self.run_sync()["edited"])
        self.assertEqual("직접 적은 메모", doc["data"])
        self.assertEqual(0, self.google.count("PATCH", "/upload/"))

    def test_trashed_document_is_left_alone(self):
        self.late_file()["trashed"] = True
        self.run_sync()
        self.run_sync()
        self.assertEqual(2, sum(item.get("mimeType") == drive_sync.DOC_MIME for item in self.google.files.values()))
        self.assertEqual(0, self.google.count("PATCH", "/upload/"))

    def test_interrupted_write_is_finished_once(self):
        doc = self.late_file()
        self.google.faults += [("PATCH", "/upload/", "lost")] * google_api.TRIES
        self.run_sync()
        self.assertTrue(sync.STATE["error"])
        self.assertIn('">계획서.hwp</a>', doc["data"])
        writes = self.google.count("PATCH", "/upload/")
        self.assertEqual(0, self.run_sync()["edited"])
        self.assertEqual("", storage.note_docs()[doc["appProperties"]["coolmemoKey"]]["pending"])
        self.assertEqual(writes, self.google.count("PATCH", "/upload/"))

    def test_interrupted_then_edited_is_left_alone(self):
        doc = self.late_file()
        self.google.faults += [("PATCH", "/upload/", "lost")] * google_api.TRIES
        self.run_sync()
        doc.update(data="직접 적은 메모", modifiedTime="2030-01-01T00:00:00.000Z")
        self.assertEqual(1, self.run_sync()["edited"])
        self.assertEqual("직접 적은 메모", doc["data"])

    def test_lost_create_answer_does_not_duplicate(self):
        self.google.faults.append(("POST", "uploadType=multipart", "lost"))
        for _ in range(3):
            self.run_sync()
        self.assertEqual(5, len(self.google.files))
        self.assertEqual(2, len(storage.note_docs()))

    def test_documents_from_the_old_version_are_filled_in(self):
        """예전 버전은 링크도 description도 기록도 없이 올렸다."""
        self.put(self.received, "계획서.hwp")
        self.run_sync()
        self.run_sync()
        docs = [self.doc("recv-2"), self.doc("send-11")]
        for doc in docs:
            doc.pop("description")
            doc["data"] = doc["data"].replace("<a ", "<s ").replace("</a>", "</s>")
        storage._write("DELETE FROM note_docs", [()])
        storage._write("DELETE FROM file_copies", [()])
        self.run_sync()
        self.run_sync()
        file = self.google.named("계획서.hwp")
        self.assertEqual(1, len(file))
        url = f"https://drive.google.com/file/d/{file[0]['id']}/view"
        self.assertIn(f'<a href="{url}">계획서.hwp</a>', docs[0]["data"])
        self.assertEqual([{"name": "계획서.hwp", "id": file[0]["id"], "url": url}], self.info("recv-2")["files"])
        self.assertEqual("send", self.info("send-11")["dir"])
        self.assertEqual(2, self.google.count("PATCH", "/upload/"))

    def test_same_file_is_linked_to_every_note(self):
        self.add("tbl_recv", 5, "2027/01/09 09:00:00 (토)", [("계획서.hwp", 5)])
        self.add("tbl_send", 12, "2027/01/10 09:00:00 (일)", [("계획서.hwp", 5), ("다른 것.hwp", 7)])
        self.add("tbl_send", 13, "2027/01/10 09:00:00 (일)", [("사본.hwp", 5)])
        self.put(self.received, "계획서.hwp")
        self.put(self.docs, "사본.hwp")  # 내용이 같아 올리지 않는다.
        for _ in range(3):
            self.run_sync()
        self.assertEqual(1, sum("sha256Checksum" in item for item in self.google.files.values()))
        ids = {self.info(start)["files"][0]["id"] for start in ("recv-2", "recv-5", "send-12", "send-13")}
        self.assertEqual(1, len(ids - {""}))
        self.assertNotIn("", ids)
        self.assertEqual("", self.info("send-12")["files"][1]["id"])
        self.assertIn("다른 것.hwp (PC에 없음)", self.doc("send-12")["data"])

    def test_different_contents_with_same_name(self):
        self.add("tbl_recv", 5, "2027/01/09 09:00:00 (토)", [("계획서.hwp", 5)])
        self.add("tbl_recv", 6, "2027/01/05 00:30:00 (화)", [("계획서.hwp", 5)])  # 두 파일의 가운데
        self.put_at("계획서.hwp", b"first", datetime(2027, 1, 1, 0, 5, tzinfo=KST))
        self.put_at("계획서 (1).hwp", b"other", datetime(2027, 1, 9, 9, 5, tzinfo=KST))
        self.run_sync()
        self.run_sync()
        self.assertEqual(self.google.named("계획서.hwp")[0]["id"], self.info("recv-2")["files"][0]["id"])
        self.assertEqual(self.google.named("계획서 (1).hwp")[0]["id"], self.info("recv-5")["files"][0]["id"])
        self.assertEqual("", self.info("recv-6")["files"][0]["id"])

    def test_stuck_file_does_not_hold_the_note_forever(self):
        self.put(self.received, "계획서.hwp")
        with mock.patch.object(drive_sync, "is_ready", return_value=False):
            self.run_sync()
            self.assertEqual(1, len(storage.drive_keys("note")))
            with mock.patch.object(drive_sync, "HOLD_SECONDS", 0):
                self.run_sync()
        self.assertIn("계획서.hwp (올리는 중)", self.doc("recv-2")["data"])

    def test_files_off_does_not_claim_missing(self):
        sync.enable("files", False)
        self.run_sync()
        self.assertIn("<b>첨부파일:</b> 계획서.hwp</p>", self.doc("recv-2")["data"])

    def test_long_description_is_cut(self):
        note = {"when": "2027/01/05 09:10:00 (화)", "received": True}
        files = [{"name": f"긴 이름 {i}" * 10, "id": "x" * 33, "url": "https://drive.example/" + "x" * 60, "mark": ""} for i in range(60)]
        text = drive_sync.note_description(note, files)
        value = json.loads(text)
        self.assertLessEqual(len(text), drive_sync.DESCRIPTION_LIMIT)
        self.assertTrue(value["more"] and 0 < len(value["files"]) < 60)

    def test_large_document_is_rewritten_in_parts(self):
        self.add("tbl_recv", 5, "2027/01/02 09:00:00 (토)", [("늦은 것.hwp", 3)], text="가나다라마\n" * 60000)
        with mock.patch.object(drive_sync, "SMALL", 1000):
            self.run_sync()
            doc = self.doc("recv-5")
            self.put(self.received, "늦은 것.hwp", b"abc")
            self.run_sync()
            self.run_sync()
        self.assertIn('">늦은 것.hwp</a>', doc["data"])
        self.assertTrue(doc["data"].endswith("</html>"))


class MaskTests(unittest.TestCase):
    def test_hides_students_and_phones(self):
        for text, secret in (
            ("김가나 학생 상담 010-1234-5678", ("김가나", "1234-5678")), ("10203 박다라 결석계", ("박다라",)),
            ("2학년 3반 5번 이마바 서류", ("이마바",)), ("최사아(20415) 확인", ("최사아", "20415")),
            ("대상: 정자차, 강카타, 조파하", ("정자차", "강카타", "조파하")), ("연락처 01012345678", ("01012345678",)),
            ("교무실 051-123-4567", ("123-4567",)), ("학생: 한나다", ("한나다",)), ("051229-3123456", ("3123456",)),
        ):
            hidden = task_sync.mask(text)
            for value in secret:
                with self.subTest(text=text):
                    self.assertNotIn(value, hidden)

    def test_keeps_ordinary_words(self):
        for text in ("신청서, 동의서를 1월 5일까지 제출", "2학년 3반 명단 제출", "신청한 학생 명단", "2026-2027 계획 15:00까지",
                     "3학년 전체 학생 안내문 10000원", "이번 학생 조사", "예산 12345원 정산"):
            with self.subTest(text=text):
                self.assertEqual(text, task_sync.mask(text))


class TaskTests(GoogleCase):
    def setUp(self):
        super().setUp()
        self.task = {"source_key": 2, "message_date": "2027/01/01 00:00:00 (금)", "person": "가나다", "title": "김가나 학생 서류 제출",
                     "key_lines": ["김가나 학생 서류를 010-1234-5678로 보내 주세요."], "dates": [{"date": "2027-01-05", "time": "15:00"}]}

    def send(self, key=2, due="2027-01-05", title="서류 제출"):
        return task_sync.send_tasks([{"source_key": key, "ref": f"recv-{key}-20270101000000", "title": title, "due": due, "notes": "메모"}])

    def remote(self):
        return [task for tasks in self.google.tasks.values() for task in tasks.values()]

    def test_draft_is_masked_and_linked(self):
        self.turn_on("notes")
        self.run_sync()
        draft = task_sync.make_draft(self.task, date(2027, 1, 2))
        self.assertEqual(("2027-01-05", "(이름 가림) 학생 서류 제출"), (draft["due"], draft["title"]))
        for text in ("보낸 사람: 가나다", "마감: 2027-01-05 15:00", "쪽지 원문: https://drive.example/"):
            self.assertIn(text, draft["notes"])
        self.assertNotIn("김가나", draft["notes"])
        self.assertNotIn("1234", draft["notes"])

    def test_sends_once_to_own_list(self):
        self.assertEqual((1, 0), (self.send(), self.send()))
        self.assertEqual(["업무 알림"], [item["title"] for item in self.google.lists.values()])
        self.assertEqual("2027-01-05T00:00:00.000Z", self.remote()[0]["due"])

    def test_lost_answer_does_not_duplicate(self):
        self.google.faults.append(("POST", "/tasks/v1/lists/", "lost"))
        with self.assertRaises(google_api.GoogleError):
            self.send()
        self.assertEqual(1, self.send())
        self.assertEqual(1, len(self.remote()))

    def test_completion_goes_both_ways(self):
        self.send()
        self.turn_on("tasks")
        task = self.remote()[0]
        storage.mark_task(2, "done")
        self.run_sync()
        self.assertEqual("completed", task["status"])
        task["status"] = "needsAction"
        self.run_sync()
        self.assertEqual({2: "open"}, storage.task_marks())
        task.update(status="completed", hidden=True)
        self.run_sync()
        self.assertEqual({2: "done"}, storage.task_marks())
        storage.mark_task(2, "open")
        self.run_sync()
        self.assertEqual(("needsAction", None), (task["status"], task["completed"]))

    def test_deleted_in_google_is_not_done(self):
        self.send()
        self.turn_on("tasks")
        self.remote()[0]["deleted"] = True
        self.assertEqual(1, self.run_sync()["gone"])
        self.assertEqual({}, storage.task_marks())
        self.assertEqual(1, self.send())

    def test_all_pages_are_read(self):
        for key in range(20, 25):
            self.send(key)
        self.assertEqual({"pushed": 5, "pulled": 0, "gone": 0}, task_sync.sync_status({key: True for key in range(20, 25)}))


class AlertTests(GoogleCase):
    def plan(self, rows=(), unsent=(), now=MONDAY, **extra):
        return task_sync.plan_alerts(
            [dict(zip(("due", "title", "done", "time"), row)) for row in rows], list(unsent), now, **extra)

    def event(self, start):
        return next(event for event in self.google.events.values() if event["start"]["dateTime"] == start)

    def test_weekdays_only_and_weekend_moves_to_friday(self):
        plan = self.plan([("2027-01-09", "토요일 마감", False), ("2027-01-06", "끝난 일", True)])
        self.assertEqual("[업무 목록] 오늘 할 일 1건", plan["2027-01-08"]["summary"])
        self.assertEqual("[업무 알림] 오늘 마감 미완료 1건", plan["2027-01-08 noon"]["summary"])
        self.assertIn("- 토요일 마감 (1/9 마감)", plan["2027-01-08 noon"]["description"])
        self.assertNotIn("2027-01-06", plan)
        self.assertTrue(all(date.fromisoformat(key[:10]).weekday() < 5 for key in plan))

    def test_lines_have_time_and_late_is_apart(self):
        plan = self.plan([("2027-01-04", "시각 없음", False), ("2027-01-04", "시각 있음", False, "15:00"),
                          ("2027-01-01", "지난 일", False, "09:00"), ("2027-01-04", "끝난 일", True)], ["2027-01-04"])
        self.assertEqual("오늘 마감\n- 시각 있음 (15:00 마감)\n- 시각 없음\n\n기한이 지난 미완료\n- 지난 일 (1/1 09:00 마감)",
                         plan["2027-01-04 noon"]["description"])
        self.assertEqual("[업무 목록] 오늘 할 일 2건 · 지난 일 1건 · 확인할 쪽지 1건", plan["2027-01-04"]["summary"])
        self.assertNotIn("2027-01-12 noon", plan)

    def test_unsent_notes_do_not_ring(self):
        self.assertEqual(["2027-01-05"], list(self.plan([], ["2027-01-05"])))

    def test_passed_times_are_skipped(self):
        rows = [("2027-01-04", "일", False)]
        self.assertEqual("2027-01-04 noon", next(iter(self.plan(rows, now=MONDAY.replace(hour=9)))))
        self.assertNotIn("2027-01-04 noon", self.plan(rows, now=MONDAY.replace(hour=13)))
        self.assertIn("2027-01-04 noon", self.plan(rows, now=MONDAY.replace(hour=13), noon="15:00"))

    def test_only_noon_rings_and_done_removes_it(self):
        rows = [("2027-01-04", "가", False, "15:00")]
        plan = self.plan(rows)
        task_sync.sync_alerts(plan, now=MONDAY)
        self.assertEqual({"useDefault": False, "overrides": []}, self.event("2027-01-04T08:00:00+09:00")["reminders"])
        noon = self.event("2027-01-04T12:20:00+09:00")
        self.assertEqual({"useDefault": False, "overrides": [{"method": "popup", "minutes": 0}]}, noon["reminders"])
        self.assertIn("1/4 07:00에 마지막으로 맞춘 내용입니다.", noon["description"])
        later = MONDAY.replace(hour=10)  # 아침 목록은 이미 지났으니 남기고, 낮 알림만 지운다.
        task_sync.sync_alerts(self.plan([("2027-01-04", "가", True)], now=later), now=later)
        self.assertEqual(["2027-01-04T08:00:00+09:00"],
                         [event["start"]["dateTime"] for event in self.google.events.values() if event["start"]["dateTime"] < "2027-01-05"])

    def test_checked_time_is_refreshed_without_rewriting_every_time(self):
        rows = [("2027-01-04", "가", False), ("2027-01-20", "나", False)]
        task_sync.sync_alerts(self.plan(rows), now=MONDAY)
        soon = MONDAY.replace(minute=5)
        calls = len(self.google.calls)
        self.assertEqual({"written": 0, "removed": 0}, task_sync.sync_alerts(self.plan(rows, now=soon), now=soon))
        self.assertEqual(calls, len(self.google.calls))
        later = MONDAY.replace(hour=9)
        # 하루 안에 시작하는 것(오늘 낮)만 다시 적는다. 내일 아침 8시도 23시간 뒤라 함께 적힌다.
        self.assertEqual(2, task_sync.sync_alerts(self.plan(rows, now=later), now=later)["written"])
        self.assertIn("1/4 09:00에", self.event("2027-01-04T12:20:00+09:00")["description"])

    def test_time_can_be_changed(self):
        rows = [("2027-01-05", "가", False)]
        task_sync.sync_alerts(self.plan(rows), now=MONDAY)
        count = len(self.google.events)
        task_sync.sync_alerts(self.plan(rows, noon="15:30"), now=MONDAY, noon="15:30")
        self.assertEqual(count, len(self.google.events))
        self.event("2027-01-05T15:30:00+09:00")
        for wrong in ("25:00", None, "23:50", "가", "08:00"):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                sync.set_alert_options({"alert_time": wrong})
        sync.set_alert_options({"alert_time": "13:05", "weekends": True})
        self.assertEqual(("08:00", "13:05", True), tuple(sync.settings()[name] for name in ("list_time", "alert_time", "weekends")))

    def test_list_time_off_and_weekends(self):
        rows = [("2027-01-09", "토요일", False)]
        task_sync.sync_alerts(self.plan(rows), now=MONDAY)
        plan = self.plan(rows, noon="16:00", listing="", weekends=True)
        self.assertEqual({"2027-01-09 noon"}, {key for key in plan if key < "2027-01-10"})
        task_sync.sync_alerts(plan, now=MONDAY, noon="16:00", listing="")
        self.event("2027-01-09T16:00:00+09:00")
        self.assertFalse([1 for event in self.google.events.values() if event["start"]["dateTime"][11:16] == "08:00"])
        both = self.plan(rows, noon="", listing="17:30")
        task_sync.sync_alerts(both, now=MONDAY, noon="", listing="17:30")
        self.assertTrue(both)
        self.assertEqual({"17:30"}, {event["start"]["dateTime"][11:16] for event in self.google.events.values()})
        self.assertTrue(all(not event["reminders"]["overrides"] for event in self.google.events.values()))

    def test_time_comes_from_the_note(self):
        task_sync.send_tasks([{"source_key": 2, "ref": "recv-2-20270101000000", "title": "제출", "due": "2027-01-05", "notes": ""}])
        task = {"dates": [{"date": "2027-01-05", "time": "15:00"}], "status": "open"}
        with mock.patch.object(sync, "local_tasks", lambda days=60: {2: task}):
            self.assertIn("- 제출 (15:00 마감)", sync._alert_plan(MONDAY)["2027-01-05 noon"]["description"])

    def test_lost_answer_does_not_duplicate(self):
        plan = {"2027-01-05": {"summary": "가", "description": ""}}
        self.google.faults.append(("POST", "/events", "lost"))
        with self.assertRaises(google_api.GoogleError):
            task_sync.sync_alerts(plan, now=MONDAY)
        task_sync.sync_alerts(plan, now=MONDAY)
        self.assertEqual(1, len(self.google.events))

    def test_calendar_change_moves_events(self):
        plan = {"2027-01-05": {"summary": "가", "description": ""}}
        task_sync.sync_alerts(plan, now=MONDAY)
        task_sync.sync_alerts(plan, "other", now=MONDAY)
        self.assertEqual(["other"], [calendar for calendar, _ in self.google.events])


class ServerTests(GoogleCase):
    def setUp(self):
        super().setUp()
        server.TASK_CACHE["key"] = None
        self.server = server.AppServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, path, body=None, token=server.APP_TOKEN):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.server.server_address[1]}{path}",
            data=json.dumps(body).encode() if body is not None else None, headers={"X-App-Token": token})
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.loads(response.read())

    def test_token_is_required(self):
        for path in ("/api/sync", "/api/sync/preview"):
            with self.subTest(path=path), self.assertRaises(urllib.error.HTTPError) as raised:
                self.call(path, token="x")
            raised.exception.close()

    def test_draft_does_not_send_and_send_does(self):
        self.call("/api/google/tasks/draft", {"source_keys": [2], "days": 365})
        self.assertEqual([], self.google.calls)
        item = {"source_key": 2, "ref": "recv-2-20270101000000", "title": "제출", "due": "2027-01-05", "notes": ""}
        self.assertEqual(1, self.call("/api/google/tasks/send", {"items": [item]})["sent"])

    def test_switch_and_disconnect(self):
        shown = self.call("/api/sync/preview")
        self.assertTrue(self.call("/api/sync/enable", {"feature": "alerts", "on": True, "preview_id": shown["id"]})["alerts"])
        with mock.patch.object(server, "remove_google_connection"):
            self.call("/api/google/disconnect", {})
        self.assertFalse(self.call("/api/sync")["alerts"])


if __name__ == "__main__":
    unittest.main()
