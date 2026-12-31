import base64
import ctypes
import json
import os
import sqlite3
from ctypes import wintypes

from .config import CLIENT_SECRET_FILE, STATE_DB, TOKEN_FILE, ensure_directories


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _blob(data):
    buffer = ctypes.create_string_buffer(data)
    return DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte))), buffer


def protect_bytes(data):
    if os.name != "nt":
        return base64.b64encode(data)
    in_blob, in_buffer = _blob(data)
    out_blob = DATA_BLOB()
    if not ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(in_blob), "CoolMemo Calendar", None, None, None, 0, ctypes.byref(out_blob)
    ):
        raise ctypes.WinError()
    try:
        protected = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        return base64.b64encode(protected)
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


def unprotect_bytes(data):
    raw = base64.b64decode(data)
    if os.name != "nt":
        return raw
    in_blob, in_buffer = _blob(raw)
    out_blob = DATA_BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)
    ):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


def save_secure_json(path, value):
    ensure_directories()
    path.write_bytes(protect_bytes(json.dumps(value, ensure_ascii=False).encode("utf-8")))


def load_secure_json(path):
    if not path.exists():
        return None
    return json.loads(unprotect_bytes(path.read_bytes()).decode("utf-8"))


def save_client_config(value):
    save_secure_json(CLIENT_SECRET_FILE, value)


def load_client_config():
    return load_secure_json(CLIENT_SECRET_FILE)


def save_token(value):
    save_secure_json(TOKEN_FILE, value)


def load_token():
    return load_secure_json(TOKEN_FILE)


def remove_google_connection():
    for path in (CLIENT_SECRET_FILE, TOKEN_FILE):
        if path.exists():
            path.unlink()


def connect():
    ensure_directories()
    con = sqlite3.connect(STATE_DB)
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS event_links (
            source_table TEXT NOT NULL,
            source_key INTEGER NOT NULL,
            occurrence_key TEXT NOT NULL,
            google_event_id TEXT NOT NULL,
            payload_hash TEXT,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (source_table, source_key, occurrence_key)
        )
        """
    )
    columns = {row[1] for row in con.execute("PRAGMA table_info(event_links)")}
    if "calendar_id" not in columns:
        con.execute("ALTER TABLE event_links ADD COLUMN calendar_id TEXT DEFAULT 'primary'")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS dismissed (
            candidate_id TEXT PRIMARY KEY,
            dismissed_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS task_marks (
            source_key INTEGER PRIMARY KEY,
            status TEXT NOT NULL CHECK (status IN ('done', 'open')),
            marked_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    # 마지막 "전체 완료"로 바꾼 쪽지와 그 전에 직접 누른 상태(없으면 NULL)
    con.execute("CREATE TABLE IF NOT EXISTS bulk_marks (source_key INTEGER PRIMARY KEY, previous TEXT)")
    # Google에 만든 것의 기록. 중복 생성을 막는 데 쓴다.
    con.execute(
        "CREATE TABLE IF NOT EXISTS drive_items (key TEXT PRIMARY KEY, kind TEXT NOT NULL, file_id TEXT NOT NULL,"
        " link TEXT, name TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)"
    )
    # 쪽지 문서에 마지막으로 쓴 첨부 링크와 그때의 수정 시각. pending은 쓰기 직전에 남기는 시각이다.
    con.execute(
        "CREATE TABLE IF NOT EXISTS note_docs (key TEXT PRIMARY KEY, links TEXT, modified TEXT, pending TEXT, state TEXT)"
    )
    # 올린 파일이 이 PC에 어떤 이름으로 있었는지. 내용이 같아 올리지 않은 것도 남긴다.
    con.execute(
        "CREATE TABLE IF NOT EXISTS file_copies (path TEXT, key TEXT, name TEXT, size INTEGER, born REAL, PRIMARY KEY (path, key))"
    )
    con.execute("CREATE TABLE IF NOT EXISTS known_files (path TEXT PRIMARY KEY, stamp TEXT NOT NULL)")
    con.execute("CREATE TABLE IF NOT EXISTS docs_baseline (stamp TEXT PRIMARY KEY)")
    con.execute(
        "CREATE TABLE IF NOT EXISTS google_tasks (source_key INTEGER PRIMARY KEY, ref TEXT, list_id TEXT, task_id TEXT,"
        " title TEXT, due TEXT, done INTEGER, state TEXT)"
    )
    con.execute(
        "CREATE TABLE IF NOT EXISTS alert_events (day TEXT PRIMARY KEY, event_id TEXT, calendar_id TEXT, hash TEXT)"
    )
    con.execute("CREATE TABLE IF NOT EXISTS app_values (name TEXT PRIMARY KEY, value TEXT)")
    con.commit()
    return con


def linked_event(source_table, source_key, occurrence_key):
    con = connect()
    row = con.execute(
        "SELECT google_event_id, payload_hash, calendar_id FROM event_links WHERE source_table=? AND source_key=? AND occurrence_key=?",
        (source_table, source_key, occurrence_key),
    ).fetchone()
    con.close()
    return {"event_id": row[0], "payload_hash": row[1], "calendar_id": row[2] or "primary"} if row else None


def save_link(source_table, source_key, occurrence_key, event_id, payload_hash, calendar_id="primary"):
    con = connect()
    con.execute(
        """
        INSERT INTO event_links(source_table, source_key, occurrence_key, google_event_id, payload_hash, calendar_id)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(source_table, source_key, occurrence_key) DO UPDATE SET
          google_event_id=excluded.google_event_id,
          payload_hash=excluded.payload_hash,
          calendar_id=excluded.calendar_id,
          updated_at=CURRENT_TIMESTAMP
        """,
        (source_table, source_key, occurrence_key, event_id, payload_hash, calendar_id),
    )
    con.commit()
    con.close()


def dismiss(candidate_ids):
    con = connect()
    con.executemany("INSERT OR IGNORE INTO dismissed(candidate_id) VALUES (?)", [(value,) for value in candidate_ids])
    con.commit()
    con.close()


def dismissed_ids():
    con = connect()
    values = {row[0] for row in con.execute("SELECT candidate_id FROM dismissed")}
    con.close()
    return values


def mark_task(source_key, status):
    """직접 누른 상태를 저장한다. status가 None이면 지워서 자동 판정으로 되돌린다."""
    if status not in ("done", "open", None):
        raise ValueError("알 수 없는 상태입니다.")
    con = connect()
    if status is None:
        con.execute("DELETE FROM task_marks WHERE source_key=?", (int(source_key),))
    else:
        con.execute(
            "INSERT INTO task_marks(source_key, status) VALUES (?, ?) "
            "ON CONFLICT(source_key) DO UPDATE SET status=excluded.status, marked_at=CURRENT_TIMESTAMP",
            (int(source_key), status),
        )
    # 따로 고친 항목은 전체 되돌리기에서 뺀다.
    con.execute("DELETE FROM bulk_marks WHERE source_key=?", (int(source_key),))
    con.commit()
    con.close()


def mark_many_done(source_keys):
    """여러 건을 한꺼번에 완료로 바꾸고, 되돌릴 수 있게 전 상태를 남긴다. 모두 바뀌거나 하나도 안 바뀐다."""
    keys = {int(key) for key in source_keys}
    if not keys:
        raise ValueError("완료로 바꿀 항목이 없습니다.")
    con = connect()
    try:
        with con:
            before = dict(con.execute("SELECT source_key, status FROM task_marks"))
            keys = [key for key in keys if before.get(key) != "done"]
            if keys:
                con.execute("DELETE FROM bulk_marks")
            con.executemany("INSERT INTO bulk_marks(source_key, previous) VALUES (?, ?)", [(key, before.get(key)) for key in keys])
            con.executemany(
                "INSERT INTO task_marks(source_key, status) VALUES (?, 'done') "
                "ON CONFLICT(source_key) DO UPDATE SET status='done', marked_at=CURRENT_TIMESTAMP", [(key,) for key in keys])
    finally:
        con.close()
    return len(keys)


def undo_many():
    con = connect()
    try:
        with con:
            rows = con.execute("SELECT source_key, previous FROM bulk_marks").fetchall()
            con.executemany("DELETE FROM task_marks WHERE source_key=?", [(key,) for key, _ in rows])
            con.executemany("INSERT INTO task_marks(source_key, status) VALUES (?, ?)", [row for row in rows if row[1]])
            con.execute("DELETE FROM bulk_marks")
    finally:
        con.close()
    return len(rows)


def undo_count():
    return _query("SELECT COUNT(*) FROM bulk_marks")[0][0]


def task_marks():
    con = connect()
    values = dict(con.execute("SELECT source_key, status FROM task_marks"))
    con.close()
    return values


def _query(sql, values=()):
    con = connect()
    try:
        return con.execute(sql, values).fetchall()
    finally:
        con.close()


def _write(sql, rows):
    con = connect()
    try:
        with con:
            con.executemany(sql, rows)
    finally:
        con.close()


def drive_item(key):
    rows = _query("SELECT file_id, link, name FROM drive_items WHERE key=?", (key,))
    return dict(zip(("file_id", "link", "name"), rows[0])) if rows else None


def drive_keys(kind):
    return {row[0] for row in _query("SELECT key FROM drive_items WHERE kind=?", (kind,))}


def save_drive_item(key, kind, file_id, link, name):
    _write("INSERT OR REPLACE INTO drive_items(key, kind, file_id, link, name) VALUES (?, ?, ?, ?, ?)",
           [(key, kind, file_id, link, name)])


def clear_drive_items():
    for table in ("drive_items", "known_files", "file_copies", "note_docs"):
        _write(f"DELETE FROM {table}", [()])


def note_docs():
    names = ("links", "modified", "pending", "state")
    return {row[0]: dict(zip(names, row[1:])) for row in _query(f"SELECT key, {', '.join(names)} FROM note_docs")}


def save_note_doc(key, links, modified, pending="", state="active"):
    _write("INSERT OR REPLACE INTO note_docs(key, links, modified, pending, state) VALUES (?, ?, ?, ?, ?)",
           [(key, links, modified, pending, state)])


def file_copies():
    names = ("key", "name", "size", "born", "file_id")
    return [dict(zip(names, row)) for row in _query(
        "SELECT c.key, c.name, c.size, c.born, d.file_id FROM file_copies c JOIN drive_items d ON d.key = c.key")]


def save_file_copy(path, key, name, size, born):
    _write("INSERT OR REPLACE INTO file_copies(path, key, name, size, born) VALUES (?, ?, ?, ?, ?)", [(path, key, name, size, born)])


def known_files():
    # file_copies에 없는 것은 예전 버전이 올린 것이다. 한 번 더 살펴 기록만 채우고 다시 올리지는 않는다.
    return dict(_query("SELECT path, stamp FROM known_files WHERE path IN (SELECT path FROM file_copies)"))


def save_known_file(path, stamp):
    _write("INSERT OR REPLACE INTO known_files(path, stamp) VALUES (?, ?)", [(path, stamp)])


def baseline():
    return {row[0] for row in _query("SELECT stamp FROM docs_baseline")}


def save_baseline(stamps):
    _write("INSERT OR IGNORE INTO docs_baseline(stamp) VALUES (?)", [(stamp,) for stamp in stamps])


def google_tasks():
    names = ("ref", "list_id", "task_id", "title", "due", "done", "state")
    return {row[0]: {**dict(zip(names, row[1:])), "done": bool(row[6])}
            for row in _query(f"SELECT source_key, {', '.join(names)} FROM google_tasks")}


def save_google_task(source_key, ref, list_id, task_id, title, due, done, state):
    _write("INSERT OR REPLACE INTO google_tasks(source_key, ref, list_id, task_id, title, due, done, state)"
           " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [(source_key, ref, list_id, task_id, title, due, int(done), state)])


def alert_events():
    names = ("event_id", "calendar_id", "hash")
    return {row[0]: dict(zip(names, row[1:])) for row in _query(f"SELECT day, {', '.join(names)} FROM alert_events")}


def save_alert_event(day, event_id, calendar_id, digest):
    _write("INSERT OR REPLACE INTO alert_events(day, event_id, calendar_id, hash) VALUES (?, ?, ?, ?)",
           [(day, event_id, calendar_id, digest)])


def delete_alert_event(day):
    _write("DELETE FROM alert_events WHERE day=?", [(day,)])


def get_value(name):
    rows = _query("SELECT value FROM app_values WHERE name=?", (name,))
    return rows[0][0] if rows else ""


def set_value(name, value):
    _write("INSERT OR REPLACE INTO app_values(name, value) VALUES (?, ?)", [(name, value)])
