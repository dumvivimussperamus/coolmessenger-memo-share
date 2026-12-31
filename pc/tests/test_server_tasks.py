import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from coolmemo_app import config, server, storage
from coolmemo_app.extractor import extract_from_database

# 지어낸 쪽지로 만든 임시 DB와 임시 데이터 폴더만 쓴다.
QUOTE = "\n가나다(1)님이 보낸글 >>{} (수)\n원래 부탁"


def make_db(path):
    day = (datetime.now() - timedelta(days=2)).strftime("%Y/%m/%d")
    due = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d")
    with closing(sqlite3.connect(path)) as con:
        for table, date, person in (("tbl_recv", "ReceiveDate", "Sender"), ("tbl_send", "SendDate", "Receiver")):
            con.execute(f"CREATE TABLE {table} (MessageKey INTEGER, Title TEXT, {person} TEXT, {person}Key TEXT, {date} TEXT,"
                        " MessageText TEXT, MessageBody TEXT, FilePath TEXT, DeletedDate TEXT)")
        recv = [(1, "명단을 보내 주세요."), (2, f"{due}까지 계획서를 제출해 주세요."), (3, "의자를 옮겨도 될까요?"), (4, "감사합니다.")]
        for key, text in recv:
            con.execute("INSERT INTO tbl_recv VALUES (?, '', '가나다', '|1|1201|', ?, ?, '', '', '')", (key, f"{day} 09:0{key}:00 (수)", text))
        for key, target, text in ((11, 1, "네"), (12, 3, "네 옮기셔도 됩니다."), (13, 4, f"{due}까지 회신해 주세요.")):
            con.execute("INSERT INTO tbl_send VALUES (?, '', '가나다', '|1|1201|', ?, ?, '', '', '')",
                        (key, f"{day} 10:00:00 (수)", text + QUOTE.format(f"{day} 09:0{target}:00")))
        con.commit()


class ServerTaskTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = self.root / "sample.udb"
        make_db(self.db)
        for patcher in (
            mock.patch.object(storage, "STATE_DB", self.root / "state.sqlite"),
            mock.patch.object(storage, "ensure_directories", lambda: None),
            mock.patch.object(server, "get_source_db", lambda: self.db),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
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

    def statuses(self):
        return {item["source_key"]: (item["status"], item["manual"]) for item in self.call("/api/tasks?days=30")["items"]}

    def test_groups_and_reply(self):
        self.assertEqual({1: ("confirm", False), 2: ("open", False), 3: ("done", False)}, self.statuses())
        items = {item["source_key"]: item for item in self.call("/api/tasks?days=30")["items"]}
        self.assertEqual("네", items[1]["reply"]["text"])
        self.assertIsNone(items[2]["reply"])
        self.assertEqual((1, 0), (len(items[2]["dates"]), len(items[1]["dates"])))

    def test_manual_mark_wins_persists_and_can_be_undone(self):
        self.call("/api/tasks/mark", {"source_key": 1, "status": "done"})
        self.call("/api/tasks/mark", {"source_key": 3, "status": "open"})
        server.TASK_CACHE["key"] = None  # 다시 실행한 것과 같다.
        self.assertEqual({1: ("done", True), 2: ("open", False), 3: ("open", True)}, self.statuses())
        self.call("/api/tasks/mark", {"source_key": 1, "status": None})
        self.assertEqual(("confirm", False), self.statuses()[1])

    def test_bulk_done_changes_only_given_items_and_can_be_undone(self):
        self.call("/api/tasks/mark", {"source_key": 2, "status": "open"})
        before = self.statuses()
        self.assertEqual({"changed": 2}, self.call("/api/tasks/mark-many", {"source_keys": [1, 2]}))
        self.assertEqual({1: ("done", True), 2: ("done", True), 3: ("done", False)}, self.statuses())
        self.assertEqual(2, self.call("/api/tasks?days=30")["undo"])
        self.assertEqual({"restored": 2}, self.call("/api/tasks/undo-many", {}))
        self.assertEqual(before, self.statuses())
        self.assertEqual({"restored": 0}, self.call("/api/tasks/undo-many", {}))

    def test_bulk_undo_keeps_items_changed_afterwards(self):
        self.call("/api/tasks/mark-many", {"source_keys": [1, 2]})
        self.assertEqual(1, self.call("/api/tasks/mark", {"source_key": 1, "status": "open"})["undo"])
        self.call("/api/tasks/undo-many", {})
        self.assertEqual({1: ("open", True), 2: ("open", False), 3: ("done", False)}, self.statuses())

    def test_bulk_is_all_or_nothing(self):
        for keys in ([], [1, "x"]):
            with self.subTest(keys=keys), self.assertRaises(urllib.error.HTTPError) as raised:
                self.call("/api/tasks/mark-many", {"source_keys": keys})
            raised.exception.close()
        self.assertEqual(("confirm", False), self.statuses()[1])

    def test_view_settings_persist(self):
        with mock.patch.object(config, "SETTINGS_FILE", self.root / "settings.json"), \
                mock.patch.object(config, "ensure_directories", lambda: None):
            self.assertEqual({"text_size": "normal", "list_share": None, "review_first": False, "period": "60"}, config.get_ui())
            self.call("/api/ui", {"text_size": "xlarge"})
            self.call("/api/ui", {"period": "2025-01-01"})
            self.call("/api/ui", {"list_share": 60, "review_first": True})
            self.assertEqual({"text_size": "xlarge", "list_share": 60, "review_first": True, "period": "2025-01-01"}, self.call("/api/bootstrap")["ui"])
            for bad in ({"text_size": "huge"}, {"list_share": 95}, {"list_share": "60"}, {"period": "45"}, {"period": "2100-01-01"}):
                with self.subTest(bad=bad), self.assertRaises(urllib.error.HTTPError) as raised:
                    self.call("/api/ui", bad)
                raised.exception.close()
            with urllib.request.urlopen(f"http://127.0.0.1:{self.server.server_address[1]}/", timeout=5) as response:
                self.assertIn('data-text-size="xlarge"', response.read().decode())
            self.call("/api/ui", {"list_share": None, "review_first": False})
            self.assertEqual({"text_size": "xlarge", "list_share": None, "review_first": False, "period": "2025-01-01"}, config.get_ui())

    def test_token_and_status_are_checked(self):
        for path, body, token in (("/api/tasks", None, "x"), ("/api/tasks/mark", {"source_key": 1, "status": "done"}, "x"),
                                  ("/api/tasks/mark", {"source_key": 1, "status": "bad"}, server.APP_TOKEN)):
            with self.subTest(path=path, token=token), self.assertRaises(urllib.error.HTTPError) as raised:
                self.call(path, body, token)
            raised.exception.close()
        self.assertEqual(("confirm", False), self.statuses()[1])

    def test_only_received_messages_become_candidates(self):
        self.assertEqual({"tbl_recv"}, {item["source_table"] for item in extract_from_database(self.db, 30)})

    def test_source_is_read_without_side_files(self):
        with closing(sqlite3.connect(self.db)) as con:
            con.execute("PRAGMA journal_mode=WAL")
        before = self.db.read_bytes()
        self.statuses()
        self.assertEqual(before, self.db.read_bytes())
        self.assertEqual([], [path.name for path in self.root.glob("sample.udb-*")])


class SeparationTests(unittest.TestCase):
    def test_copy_does_not_share_with_installed_app(self):
        self.assertEqual("127.0.0.1", config.HOST)
        self.assertNotIn(config.BASE_PORT, range(8766, 8776))
        self.assertNotEqual("CoolMemoCalendar", config.DATA_DIR.name)
        self.assertNotEqual("coolmemo-calendar", server.APP_ID)



if __name__ == "__main__":
    unittest.main()
