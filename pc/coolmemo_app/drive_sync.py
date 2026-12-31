"""쪽지 전문과 받은 파일을 드라이브의 전용 폴더에만 저장한다.

- 프로그램이 만든 파일에는 appProperties.coolmemoKey를 붙인다. 만들기 전에 저장된 기록과 이 값을 확인해 중복을 막는다.
- 올린 파일은 고치지 않는다. 쪽지 문서는 첨부 링크가 바뀔 때만 다시 쓰고, 사용자가 고친 문서는 건드리지 않는다.
- 지우거나 공유 설정을 바꾸지 않는다.
"""

import ctypes
import hashlib
import html
import io
import json
import mimetypes
import os
import re
import time
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import google_api, storage
from .completion import file_names
from .config import OPTIONS, get_start_dates, open_source_db
from .extractor import compact, message_text
from .google_api import GoogleError

KST = timezone(timedelta(hours=9))
ROOT_NAME = OPTIONS["folder_name"]
FILES_URL = "https://www.googleapis.com/drive/v3/files"
UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER_MIME = "application/vnd.google-apps.folder"
DOC_MIME = "application/vnd.google-apps.document"
FIELDS = "id,name,webViewLink,sha256Checksum,trashed,createdTime,modifiedTime"
SMALL = 5 * 1024 * 1024  # 이보다 크면 이어 올리기를 쓴다.
CHUNK = 8 * 1024 * 1024
DOC_LIMIT = 1_000_000  # Google 문서 한도는 102만 자
QUIET_SECONDS = 60  # 이 시간 동안 바뀌지 않은 파일만 올린다.
DESCRIPTION_LIMIT = 4000  # 공식 문서에 한도가 없어 넉넉히 작게 잡는다.
HOLD_SECONDS = 600  # 첨부가 곧 올라갈 쪽지를 기다리는 최대 시간
KINDS = {"received": "첨부파일", "docs": "공문"}


def note_start():
    """이 날짜부터 주고받은 쪽지를 저장한다. 환경 설정에서 바꿀 수 있어 쓸 때마다 읽는다."""
    return datetime.combine(get_start_dates()[0], datetime.min.time(), KST)


def file_start():
    return datetime.combine(get_start_dates()[1], datetime.min.time(), KST)


class FolderGone(GoogleError):
    def __init__(self):
        super().__init__(f"드라이브의 '{ROOT_NAME}' 폴더가 없거나 휴지통에 있습니다. 폴더를 되살리거나 새 폴더로 다시 시작해 주세요.", 404, True)


# ---- 드라이브 ----

def find(key):
    data = google_api.call("GET", FILES_URL, params={
        "q": f"appProperties has {{ key='coolmemoKey' and value='{key}' }} and trashed = false",
        "fields": f"files({FIELDS})", "orderBy": "createdTime", "pageSize": 1})
    return (data.get("files") or [None])[0]


def _metadata(name, key, parent, **extra):
    return {"name": name, "appProperties": {"coolmemoKey": key}, **({"parents": [parent]} if parent else {}), **extra}


def _target(file_id):
    return ("PATCH", f"{UPLOAD_URL}/{file_id}") if file_id else ("POST", UPLOAD_URL)


def _upload_small(metadata, data, mime, file_id=""):
    method, url = _target(file_id)
    boundary = uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
            f"{json.dumps(metadata, ensure_ascii=False)}\r\n--{boundary}\r\nContent-Type: {mime}\r\n\r\n").encode("utf-8")
    body += data + f"\r\n--{boundary}--".encode()
    _, reply = google_api.request(method, f"{url}?uploadType=multipart&fields={FIELDS}", body,
                                  {"Content-Type": f"multipart/related; boundary={boundary}"})
    return json.loads(reply)


def _upload_large(metadata, stream, size, mime, file_id=""):
    method, url = _target(file_id)
    headers, _ = google_api.request(
        method, f"{url}?uploadType=resumable&fields={FIELDS}", json.dumps(metadata, ensure_ascii=False).encode("utf-8"),
        {"Content-Type": "application/json; charset=UTF-8", "X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(size)})
    session = headers.get("location", "")
    if not session.startswith("https://www.googleapis.com/"):
        raise GoogleError("이어 올리기 주소를 받지 못했습니다.")
    offset, failures, ask = 0, 0, False
    while True:
        if ask:  # 어디까지 받았는지 묻는다.
            body, content_range = b"", f"bytes */{size}"
        else:
            stream.seek(offset)
            body = stream.read(CHUNK)
            if not body:
                raise GoogleError("올리는 동안 파일이 줄었습니다.")
            content_range = f"bytes {offset}-{offset + len(body) - 1}/{size}"
        try:
            status, headers, reply = google_api.send(
                "PUT", session, body, {**google_api.bearer(), "Content-Range": content_range}, timeout=300)
        except OSError:
            status, reply = 503, b""
        if status in (200, 201):
            return json.loads(reply)
        if status == 308:
            match = re.search(r"-(\d+)$", headers.get("range", ""))
            received = int(match.group(1)) + 1 if match else 0
            failures = 0 if received > offset else failures + 1
            offset, ask = received, False
        elif status >= 500 or status == 429:
            failures, ask = failures + 1, True
        else:
            raise google_api.failure(status, reply)
        if failures >= google_api.TRIES:
            raise GoogleError("파일을 끝까지 올리지 못했습니다. 다음에 다시 합니다.", status)
        if failures:
            time.sleep(2 ** failures)


class Folders:
    """한 번의 동기화 동안 쓰는 폴더 id. 처음 쓸 때 한 번씩 아직 있는지 확인한다."""

    def __init__(self):
        self.ids = {}

    def _get(self, key, name, parent):
        if key in self.ids:
            return self.ids[key]
        saved = storage.drive_item(key)
        if saved:
            try:
                alive = not google_api.call("GET", f"{FILES_URL}/{saved['file_id']}", params={"fields": FIELDS}).get("trashed")
            except GoogleError as error:
                if error.status != 404:
                    raise
                alive = False
            if not alive:
                if parent is None:
                    raise FolderGone()
                saved = None
        if not saved:
            found = find(key) or google_api.call(
                "POST", f"{FILES_URL}?fields={FIELDS}", _metadata(name, key, parent, mimeType=FOLDER_MIME))
            storage.save_drive_item(key, "folder", found["id"], found.get("webViewLink", ""), name)
            saved = {"file_id": found["id"]}
        self.ids[key] = saved["file_id"]
        return saved["file_id"]

    def root(self):
        return self._get("folder-root", ROOT_NAME, None)

    def month(self, group, month):
        parent = self._get(f"folder-{group}", group_name(group), self.root())
        return self._get(f"folder-{group}-{month}", month, parent)


def group_name(group):
    return "쪽지" if group == "notes" else KINDS[group]


def reset():
    """새 폴더로 다시 시작한다. 드라이브의 파일은 그대로 두고 이 PC의 기록만 지운다."""
    storage.clear_drive_items()


# ---- 쪽지 ----

def note_ref(table, key, when):
    # 다른 PC나 새로 만든 UDB와 번호가 겹쳐도 구별되게 날짜를 함께 쓴다.
    return f"{'recv' if table == 'tbl_recv' else 'send'}-{key}-{re.sub(r'[^0-9]', '', when[:19])}"


def _attached(value):
    """[(이름, 크기 글자)]. FilePath 둘째 칸은 "전체;첫째;둘째…" 크기다."""
    names = file_names(value)
    sizes = (str(value or "").split("|") + ["", "", ""])[2].split(";")[1:]
    return [(name, sizes[i] if i < len(sizes) else "") for i, name in enumerate(names)]


def notes_since(source_db):
    start = note_start().strftime("%Y/%m/%d")
    notes = []
    with closing(open_source_db(source_db)) as con:
        for table, day, person in (("tbl_recv", "ReceiveDate", "Sender"), ("tbl_send", "SendDate", "Receiver")):
            for key, when, title, who, text, body, path in con.execute(
                f"SELECT MessageKey, {day}, Title, {person}, MessageText, MessageBody, FilePath FROM {table} "
                f"WHERE {day} >= ? AND (DeletedDate IS NULL OR DeletedDate = '') ORDER BY {day}", (start,)):
                when, text = compact(when), message_text(text, body)
                notes.append({
                    "ref": note_ref(table, key, when), "received": table == "tbl_recv", "when": when,
                    "title": " ".join((compact(title) or text or "(제목 없음)").split())[:100],
                    "person": compact(who), "text": text, "files": _attached(path)})
    return notes


def oldest_day(source_db):
    """이 PC의 쪽지 파일에 남아 있는 가장 오래된 쪽지의 날짜. 없으면 빈 글자."""
    with closing(open_source_db(source_db)) as con:
        days = [con.execute(f"SELECT MIN({day}) FROM {table} WHERE {day} LIKE '20%' AND (DeletedDate IS NULL OR DeletedDate = '')").fetchone()[0]
                for table, day in (("tbl_recv", "ReceiveDate"), ("tbl_send", "SendDate"))]
    return min((day[:10].replace("/", "-") for day in days if day), default="")


def older_count(source_db):
    start = note_start().strftime("%Y/%m/%d")
    with closing(open_source_db(source_db)) as con:
        return sum(con.execute(f"SELECT COUNT(*) FROM {table} WHERE {day} < ?", (start,)).fetchone()[0]
                   for table, day in (("tbl_recv", "ReceiveDate"), ("tbl_send", "SendDate")))


def note_name(note):
    person = note["person"] if len(note["person"]) <= 30 else note["person"][:30] + "…"
    return f"{note['when'][:10].replace('/', '-')} {'받음' if note['received'] else '보냄'} {person} - {note['title'][:80]}"


def _instant(note):
    """쪽지 시각. 읽을 수 없으면 None."""
    try:
        return datetime.strptime(note["when"][:19], "%Y/%m/%d %H:%M:%S").replace(tzinfo=KST)
    except ValueError:
        return None


def file_index():
    """{(이름, 크기 글자): {내용 키: {"id", "url", "born": [생긴 때]}}}. 올라가 있는 파일만 있다."""
    index = {}
    for copy in storage.file_copies():
        same = index.setdefault((_plain_name(copy["name"]), str(copy["size"])), {})
        same.setdefault(copy["key"], {"id": copy["file_id"], "url": f"https://drive.google.com/file/d/{copy['file_id']}/view", "born": []})["born"].append(copy["born"])
    return index


def _choose(files, when):
    """이름과 크기가 같은데 내용이 다르면 쪽지 시각과 가장 가까운 것. 차이가 뚜렷하지 않으면 None."""
    files = list(files.values())
    if len(files) == 1:
        return files[0]
    if not when:
        return None
    ranked = sorted(((min(abs(born - when.timestamp()) for born in file["born"]), i) for i, file in enumerate(files)))
    (best, i), (second, _) = ranked[:2]
    return files[i] if second - best >= 600 and second >= best * 3 else None


def attachments(note, index, waiting=(), checked=True, since=None):
    """쪽지의 첨부마다 {"name", "id", "url", "mark"}. checked가 아니면 파일 저장이 꺼져 있어 없다고 말할 수 없다.

    since는 첨부파일 시작 날짜. 그보다 먼저 받은 것은 PC에 있어도 올리지 않는다.
    """
    when, result = _instant(note), []
    for name, size in note["files"]:
        key = (_plain_name(name), size)
        same = index.get(key, {})
        file = _choose(same, when) if same else None
        if file or not checked:
            mark = ""
        elif key in waiting:
            mark = " (올리는 중)"
        elif not same and since and when and when < since:
            mark = " (저장하지 않음)"
        else:
            mark = " (같은 이름의 파일이 여러 개)" if same else " (PC에 없음)"
        result.append({"name": name, "id": file["id"] if file else "", "url": file["url"] if file else "", "mark": mark})
    return result


def _signature(files):
    return json.dumps([[file["name"], file["id"]] for file in files], ensure_ascii=False)


def note_description(note, files):
    """다른 앱이 읽는 한 줄. 사람 이름과 본문은 넣지 않는다."""
    when = _instant(note)
    value = {"v": 1, "dir": "recv" if note["received"] else "send", "at": when.isoformat() if when else "",
             "files": [{name: file[name] for name in ("name", "id", "url")} for file in files]}
    while True:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        if len(text) <= DESCRIPTION_LIMIT or not value["files"]:
            return text
        value["files"].pop()
        value["more"] = True


def _file_html(file):
    name = html.escape(file["name"])
    return f'<a href="{html.escape(file["url"])}">{name}</a>' if file["url"] else name + file["mark"]


def note_html(note, files=None):
    rows = [("받은 때" if note["received"] else "보낸 때", note["when"]),
            ("보낸 사람" if note["received"] else "받는 사람", note["person"])]
    head = "".join(f"<p><b>{label}:</b> {html.escape(value)}</p>" for label, value in rows)
    if note["files"]:
        files = files or attachments(note, {}, checked=False)
        head += f"<p><b>첨부파일:</b> {', '.join(map(_file_html, files))}</p>"
    body = "".join(f"<p>{html.escape(line) or '&nbsp;'}</p>" for line in note["text"].splitlines())
    return (f"<!doctype html><html><head><meta charset='utf-8'></head><body><h2>{html.escape(note['title'])}</h2>"
            f"{head}<hr>{body}</body></html>").encode("utf-8")


def pending_notes(source_db):
    done = storage.drive_keys("note")
    return [note for note in notes_since(source_db) if f"note-{note['ref']}" not in done]


def _write_note(note, files, metadata, file_id=""):
    data = note_html(note, files)
    metadata = {**metadata, "mimeType": DOC_MIME, "description": note_description(note, files)}
    if len(data) <= SMALL:
        return _upload_small(metadata, data, "text/html", file_id)
    return _upload_large(metadata, io.BytesIO(data), len(data), "text/html", file_id)


def upload_note(note, folders, files):
    key = f"note-{note['ref']}"
    if len(note["text"]) > DOC_LIMIT:
        raise GoogleError("Google 문서 한도보다 긴 쪽지입니다.")
    found = find(key)
    if not found:
        parent = folders.month("notes", note["when"][:7].replace("/", "-"))
        found = _write_note(note, files, _metadata(note_name(note), key, parent))
        storage.save_note_doc(key, _signature(files), found.get("modifiedTime", ""))
    # 이미 있던 문서는 무엇이 적혔는지 모르므로 기록을 남기지 않는다. refresh_note가 확인한다.
    storage.save_drive_item(key, "note", found["id"], found.get("webViewLink", ""), "")


def needs_refresh(note, files, docs):
    doc = docs.get(f"note-{note['ref']}")
    return not doc or (doc["state"] == "active" and (bool(doc["pending"]) or doc["links"] != _signature(files)))


def _near(value, base, seconds):
    try:
        return abs((datetime.fromisoformat(value) - datetime.fromisoformat(base)).total_seconds()) <= seconds
    except (TypeError, ValueError):
        return False


def refresh_note(note, files):
    """같은 문서의 첨부 줄을 새로 쓴다. "written", "same", "edited"(사용자가 고침), "gone"(지움) 중 하나.

    문서를 통째로 다시 쓰는 방법뿐이라, 마지막으로 쓴 뒤 수정 시각이 달라졌으면 쓰지 않는다.
    """
    key = f"note-{note['ref']}"
    item, doc = storage.drive_item(key), storage.note_docs().get(key)
    links, saved = _signature(files), doc or {"links": "", "modified": "", "pending": ""}

    def leave(state):
        storage.save_note_doc(key, saved["links"], saved["modified"], "", state)
        return state

    try:
        found = google_api.call("GET", f"{FILES_URL}/{item['file_id']}", params={"fields": f"{FIELDS},description"})
    except GoogleError as error:
        if error.status != 404:
            raise
        return leave("gone")
    if found.get("trashed"):
        return leave("gone")
    changed = found.get("modifiedTime", "")
    # Google이 문서로 바꾸며 시각을 조금 뒤로 적을 수 있어 몇 초는 우리가 쓴 것으로 본다.
    ours = (_near(changed, saved["modified"], 10) or _near(changed, saved["pending"], 10)) if doc else _near(
        changed, found.get("createdTime", ""), 60)
    if not ours:
        return leave("edited")
    if found.get("description") == note_description(note, files):  # 지난번에 쓰고 응답만 받지 못했다.
        storage.save_note_doc(key, links, changed)
        return "same"
    # 쓸 시각을 먼저 남기고 그 시각으로 저장한다. 중간에 끊겨도 우리가 쓴 것인지 알 수 있다.
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    storage.save_note_doc(key, saved["links"], saved["modified"] or changed, now)
    found = _write_note(note, files, {"modifiedTime": now}, item["file_id"])
    storage.save_note_doc(key, links, found.get("modifiedTime") or now)
    return "written"


# ---- 파일 ----

def _long(path):
    """260자가 넘는 경로도 열 수 있게 한다."""
    path = os.path.abspath(path)
    if os.name != "nt" or path.startswith("\\\\?\\"):
        return path
    return "\\\\?\\UNC\\" + path[2:] if path.startswith("\\\\") else "\\\\?\\" + path


def _born(stat):
    return getattr(stat, "st_birthtime", stat.st_ctime)


def _stamp(stat):
    return f"{stat.st_size}-{stat.st_mtime_ns}-{int(_born(stat) * 1000)}"


def _walk(folder):
    for base, _, names in os.walk(_long(folder)):
        for name in names:
            path = os.path.join(base, name)
            try:
                if not os.path.islink(path):
                    yield path, os.stat(path)
            except OSError:
                continue  # 훑는 사이 사라진 파일


def remember_existing(folder):
    """공문 폴더를 고른 순간 이미 있던 파일. 이것은 올리지 않는다."""
    storage.save_baseline([_stamp(stat) for _, stat in _walk(folder)])


def new_files(folder, kind):
    """아직 올리지 않은 새 파일. 이름으로 거르지 않는다.

    받은 파일은 이 PC에 생긴 때가 첨부파일 시작 날짜 이후인 것이다. 최근 것부터 돌려준다. 공문 폴더는 옮겨 넣으면 옛 생성 시각이 남으므로,
    폴더를 고를 때 없던 파일도 새 파일로 본다.
    """
    if not folder or not os.path.isdir(_long(folder)):
        return []
    known, baseline = storage.known_files(), storage.baseline() if kind == "docs" else set()
    result, start = [], file_start().timestamp()
    for path, stat in _walk(folder):
        stamp = _stamp(stat)
        fresh = _born(stat) >= start
        if (fresh or kind == "docs") and stamp not in baseline and known.get(path) != stamp:
            result.append({"path": path, "name": os.path.basename(path), "size": stat.st_size, "stamp": stamp,
                           "born": _born(stat), "kind": kind})
    return sorted(result, key=lambda item: item["born"], reverse=True)


def _being_written(path):
    """다른 프로그램이 쓰려고 열어 둔 파일이면 True."""
    if os.name != "nt":
        return False
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                   ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.CreateFileW(path, 0x80000000, 1, None, 3, 0, None)  # 읽기, 읽기만 공유, 있는 파일
    if handle in (None, ctypes.c_void_p(-1).value):
        return True
    kernel.CloseHandle(handle)
    return False


_SEEN = {}
_FIRST = {}


def waiting_names(items, now=None):
    """(올리지 못한 파일의 {(이름, 크기 글자)}, 그중 곧 올라갈 것으로 보고 쪽지를 미룰 것)"""
    now = time.monotonic() if now is None else now
    for path in set(_FIRST) - {item["path"] for item in items}:
        del _FIRST[path]
    names = {(_plain_name(item["name"]), str(item["size"])): now - _FIRST.setdefault(item["path"], now) for item in items}
    return set(names), {key for key, age in names.items() if age < HOLD_SECONDS}


def must_hold(note, hold):
    return any((_plain_name(name), size) in hold for name, size in note["files"])


def is_ready(item, now=None):
    """두 번 이상 봐서 QUIET_SECONDS 동안 그대로이고 쓰는 프로그램이 없을 때만 True."""
    now = time.monotonic() if now is None else now
    stamp, since = _SEEN.get(item["path"], ("", now))
    if stamp != item["stamp"]:
        _SEEN[item["path"]] = (item["stamp"], now)
        return False
    return now - since >= QUIET_SECONDS and not _being_written(item["path"])


def _plain_name(name):
    return re.sub(r"\s*\(\d+\)(?=\.[^.]*$|$)", "", name).strip().lower()


def link_note(item, notes):
    """이름과 크기가 모두 같은 첨부가 있는 쪽지 중 파일이 생기기 직전의 것."""
    born = datetime.fromtimestamp(item["born"], KST).strftime("%Y/%m/%d %H:%M:%S")
    found = None
    for note in notes:
        if note["received"] and note["when"][:19] <= born and any(
            size == str(item["size"]) and _plain_name(name) == _plain_name(item["name"]) for name, size in note["files"]):
            found = note
    return found


def _sha256(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def upload_file(item, notes, folders):
    """올렸으면 True, 같은 내용이 이미 있으면 False."""
    digest = _sha256(item["path"])
    key = f"file-{digest}"
    found = None
    if not storage.drive_item(key):
        found = find(key)
        uploaded = not found
        if not found:
            note = link_note(item, notes) if item["kind"] == "received" else None
            extra = {}
            if note:
                extra["description"] = f"쪽지: {note['title']}\n보낸 사람: {note['person']}\n받은 때: {note['when']}"
            month = datetime.fromtimestamp(max(item["born"], file_start().timestamp()), KST).strftime("%Y-%m")
            metadata = _metadata(item["name"], key, folders.month(item["kind"], month), **extra)
            mime = mimetypes.guess_type(item["name"])[0] or "application/octet-stream"
            with open(item["path"], "rb") as stream:
                if item["size"] <= SMALL:
                    found = _upload_small(metadata, stream.read(), mime)
                else:
                    found = _upload_large(metadata, stream, item["size"], mime)
            if found.get("sha256Checksum", digest) != digest:
                # 읽는 사이 내용이 바뀌었다. 방금 만든 잘못된 사본만 휴지통에 넣고 다음에 다시 올린다.
                google_api.call("PATCH", f"{FILES_URL}/{found['id']}", {"trashed": True})
                _SEEN.pop(item["path"], None)
                raise GoogleError("올리는 동안 파일이 바뀌었습니다.")
        storage.save_drive_item(key, "file", found["id"], found.get("webViewLink", ""), item["name"])
    else:
        uploaded = False
    storage.save_file_copy(item["path"], key, item["name"], item["size"], item["born"])
    storage.save_known_file(item["path"], item["stamp"])
    _SEEN.pop(item["path"], None)
    return uploaded


def free_bytes():
    quota = google_api.call("GET", "https://www.googleapis.com/drive/v3/about", params={"fields": "storageQuota"})["storageQuota"]
    return int(quota["limit"]) - int(quota["usage"]) if quota.get("limit") else None


def default_received_dir():
    for name in ("coolmessenger files", "CoolMessenger Files"):
        path = Path.home() / "Documents" / name / "received files"
        if path.is_dir():
            return str(path)
    return ""
