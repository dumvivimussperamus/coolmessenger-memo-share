import hashlib
import json
import logging
import mimetypes
import secrets
import sys
import threading
import time
import urllib.request
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import autostart, config, drive_sync, sync, task_sync, updater
from .config import (
    BASE_PORT,
    CLIENT_SECRET_FILE,
    discover_source_dbs,
    get_source_db,
    get_calendar_id,
    get_theme,
    set_calendar_id,
    HOST,
    LOG_FILE,
    PORT_TRIES,
    set_source_db,
    set_theme,
    STATIC_DIR,
    TOKEN_FILE,
    ensure_directories,
)
from .completion import build_tasks
from .extractor import build_ics, extract_from_database
from .google_api import TASKS_SCOPE
from .google_calendar import (
    auth_url,
    create_event,
    exchange_code,
    granted,
    has_list_scope,
    list_calendars,
    move_event,
    update_event,
)
from .storage import (
    dismiss,
    dismissed_ids,
    google_tasks,
    linked_event,
    mark_many_done,
    mark_task,
    remove_google_connection,
    save_client_config,
    save_link,
    task_marks,
    undo_count,
    undo_many,
)


APP_ID = "coolmemo-calendar-share"
APP_TOKEN = secrets.token_urlsafe(32)
OAUTH_STATES = {}
EXTRACT_CACHE = {"path": "", "mtime": 0, "days": 0, "items": [], "updated": 0}


def setup_logging():
    ensure_directories()
    logging.basicConfig(
        filename=LOG_FILE,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        encoding="utf-8",
    )


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def candidate_items(days, force=False):
    source_db = get_source_db()
    source_path = str(source_db) if source_db else ""
    mtime = source_db.stat().st_mtime if source_db else 0
    if force or source_path != EXTRACT_CACHE["path"] or mtime != EXTRACT_CACHE["mtime"] or days != EXTRACT_CACHE["days"]:
        items = extract_from_database(source_db, days=days) if source_db else []
        ignored = dismissed_ids()
        for item in items:
            link = linked_event(item["source_table"], item["source_key"], item["occurrence_key"])
            item["synced"] = bool(link)
            item["google_event_id"] = link["event_id"] if link else ""
            item["dismissed"] = item["id"] in ignored
        EXTRACT_CACHE.update({"path": source_path, "mtime": mtime, "days": days, "items": items, "updated": time.time()})
    return EXTRACT_CACHE["items"]


TASK_CACHE = {"key": None, "items": [], "updated": 0}


def task_items(days, force=False):
    """할 일 목록. 직접 누른 상태가 자동 판정보다 우선한다."""
    source_db = get_source_db()
    key = (str(source_db), source_db.stat().st_mtime, days) if source_db else None
    if force or key != TASK_CACHE["key"]:
        TASK_CACHE.update(
            {"items": build_tasks(source_db, days) if source_db else [], "key": key, "updated": time.time()}
        )
    marks = task_marks()
    sent = {key for key, row in google_tasks().items() if row["state"] == "active"}
    return [
        {**item, "sent": item["source_key"] in sent, "manual": item["source_key"] in marks, "status": marks.get(item["source_key"], item["auto_status"])}
        for item in TASK_CACHE["items"]
    ]


def choose_folder(kind):
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        selected = filedialog.askdirectory(parent=root, title=f"{drive_sync.KINDS[kind]} 폴더 선택", mustexist=True)
    finally:
        root.destroy()
    if selected:
        sync.set_folder(kind, selected)


def choose_source_db():
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        selected = filedialog.askopenfilename(
            parent=root,
            title="쿨메신저 UDB 파일 선택",
            filetypes=[("쿨메신저 데이터베이스", "*.udb"), ("모든 파일", "*.*")],
        )
    finally:
        root.destroy()
    return set_source_db(selected) if selected else None


def event_hash(value):
    return hashlib.sha256(json_bytes(value)).hexdigest()


class Handler(BaseHTTPRequestHandler):
    server_version = "CoolMemoCalendar/1.0"

    def log_message(self, fmt, *args):
        logging.info("%s - %s", self.address_string(), fmt % args)

    def _send(self, status, body=b"", content_type="text/plain; charset=utf-8", extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' https://cdn.jsdelivr.net; font-src 'self' https://cdn.jsdelivr.net; img-src 'self' data:; connect-src 'self'; script-src 'self'")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, value):
        self._send(status, json_bytes(value), "application/json; charset=utf-8")

    def _read_json(self, max_bytes=2_000_000):
        length = int(self.headers.get("Content-Length", "0"))
        if length > max_bytes:
            raise ValueError("요청 데이터가 너무 큽니다.")
        return json.loads(self.rfile.read(length).decode("utf-8") or "{}")

    def _require_token(self):
        if self.headers.get("X-App-Token") != APP_TOKEN:
            self._json(HTTPStatus.FORBIDDEN, {"error": "요청 확인 토큰이 올바르지 않습니다."})
            return False
        return True

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/ping":
            self._json(HTTPStatus.OK, {"app": APP_ID})
            return
        if parsed.path == "/api/bootstrap":
            source_db = get_source_db()
            latest = source_db.stat().st_mtime if source_db else 0
            self._json(
                HTTPStatus.OK,
                {
                    "token": APP_TOKEN,
                    "sourceExists": bool(source_db),
                    "sourcePath": str(source_db) if source_db else "",
                    "sourceCandidates": [str(path) for path in discover_source_dbs()[:10]],
                    "theme": get_theme(),
                    "ui": config.get_ui(),
                    **autostart.status(),
                    "version": updater.current_version(),
                    "sourceUpdated": latest,
                    "googleConfigured": CLIENT_SECRET_FILE.exists(),
                    "googleConnected": TOKEN_FILE.exists(),
                    "googleCanListCalendars": TOKEN_FILE.exists() and has_list_scope(),
                    "calendarId": get_calendar_id(),
                },
            )
            return
        if parsed.path == "/api/candidates":
            query = urllib.parse.parse_qs(parsed.query)
            days = int(query.get("days", ["90"])[0])
            force = query.get("force", ["0"])[0] == "1"
            try:
                items = candidate_items(days, force=force)
                self._json(HTTPStatus.OK, {"items": items, "updated": EXTRACT_CACHE["updated"]})
            except Exception as error:
                logging.exception("candidate extraction failed")
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(error)})
            return
        if parsed.path == "/api/tasks":
            if not self._require_token():
                return
            query = urllib.parse.parse_qs(parsed.query)
            try:
                items = task_items(int(query.get("days", ["60"])[0]), force=query.get("force", ["0"])[0] == "1")
                self._json(HTTPStatus.OK, {"items": items, "updated": TASK_CACHE["updated"], "undo": undo_count()})
            except Exception as error:
                logging.exception("task list failed")
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(error)})
            return
        if parsed.path in ("/api/sync", "/api/sync/preview"):
            if not self._require_token():
                return
            try:
                self._json(HTTPStatus.OK, sync.preview() if parsed.path.endswith("preview") else sync.status())
            except Exception as error:
                logging.exception("sync status failed")
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(error)})
            return
        if parsed.path == "/api/google/calendars":
            if not self._require_token():
                return
            try:
                self._json(HTTPStatus.OK, {"calendars": list_calendars(), "selected": get_calendar_id()})
            except PermissionError as error:
                self._json(HTTPStatus.OK, {"calendars": [], "selected": get_calendar_id(), "needsReconnect": True, "error": str(error)})
            except Exception as error:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            return
        if parsed.path == "/api/google/auth-url":
            if not self._require_token():
                return
            try:
                self._json(HTTPStatus.OK, {"url": auth_url(OAUTH_STATES)})
            except Exception as error:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            return
        if parsed.path == "/oauth/callback":
            query = urllib.parse.parse_qs(parsed.query)
            try:
                if query.get("error"):
                    raise ValueError(query["error"][0])
                exchange_code(query.get("code", [""])[0], query.get("state", [""])[0], OAUTH_STATES)
                body = """<!doctype html><html lang='ko'><meta charset='utf-8'><meta http-equiv='refresh' content='2;url=/'><title>연결 완료</title><body style='font-family:sans-serif;padding:40px;background:#fff6ef;color:#367060'><h1>Google 연결 완료</h1><p>잠시 후 메모 일정함으로 돌아갑니다.</p></body></html>""".encode("utf-8")
                self._send(HTTPStatus.OK, body, "text/html; charset=utf-8")
            except Exception as error:
                self._send(HTTPStatus.BAD_REQUEST, f"연결 실패: {error}".encode("utf-8"))
            return
        self._serve_static(parsed.path)

    def _serve_static(self, request_path):
        relative = "index.html" if request_path in ("", "/") else request_path.lstrip("/")
        target = (STATIC_DIR / relative).resolve()
        if STATIC_DIR.resolve() not in target.parents and target != STATIC_DIR.resolve():
            self._send(HTTPStatus.FORBIDDEN, b"Forbidden")
            return
        if not target.exists() or not target.is_file():
            self._send(HTTPStatus.NOT_FOUND, b"Not found")
            return
        mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if target.name == "index.html":
            page = target.read_text(encoding="utf-8").replace('data-theme="coral"', f'data-theme="{get_theme()}"', 1)
            page = page.replace('data-text-size="normal"', f'data-text-size="{config.get_ui()["text_size"]}"', 1)
            self._send(HTTPStatus.OK, page.encode("utf-8"), "text/html; charset=utf-8")
            return
        self._send(HTTPStatus.OK, target.read_bytes(), f"{mime}; charset=utf-8" if mime.startswith("text/") or mime == "application/javascript" else mime)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if not self._require_token():
            return
        try:
            data = self._read_json()
            if parsed.path == "/api/source/pick":
                selected = choose_source_db()
                if selected:
                    EXTRACT_CACHE["path"] = ""
                self._json(HTTPStatus.OK, {"path": str(selected) if selected else ""})
                return
            if parsed.path == "/api/source/set":
                selected = set_source_db(data.get("path", ""))
                EXTRACT_CACHE["path"] = ""
                self._json(HTTPStatus.OK, {"path": str(selected)})
                return
            if parsed.path == "/api/theme":
                self._json(HTTPStatus.OK, {"theme": set_theme(data.get("theme", ""))})
                return
            if parsed.path == "/api/google/calendar":
                self._json(HTTPStatus.OK, {"calendarId": set_calendar_id(data.get("calendar_id"))})
                return
            if parsed.path == "/api/quit":
                self._json(HTTPStatus.OK, {"ok": True})
                threading.Timer(0.3, self.server.shutdown).start()
                return
            if parsed.path == "/api/source/auto":
                candidates = discover_source_dbs(refresh=True)
                if not candidates:
                    raise ValueError("자동으로 찾은 UDB 파일이 없습니다.")
                selected = set_source_db(candidates[0])
                EXTRACT_CACHE["path"] = ""
                self._json(HTTPStatus.OK, {"path": str(selected)})
                return
            if parsed.path == "/api/google/credentials":
                value = data.get("credentials")
                if not isinstance(value, dict) or not (value.get("installed") or value.get("web") or value.get("client_id")):
                    raise ValueError("Google OAuth 클라이언트 JSON 파일을 선택해 주세요.")
                save_client_config(value)
                self._json(HTTPStatus.OK, {"ok": True})
                return
            if parsed.path == "/api/google/disconnect":
                sync.turn_all_off()
                remove_google_connection()
                self._json(HTTPStatus.OK, {"ok": True})
                return
            if parsed.path == "/api/tasks/mark":
                mark_task(data["source_key"], data.get("status"))
                sync.kick()  # 켜 둔 기능이 있을 때만 움직인다.
                self._json(HTTPStatus.OK, {"ok": True, "undo": undo_count()})
                return
            if parsed.path == "/api/tasks/mark-many":
                changed = mark_many_done(data["source_keys"])
                sync.kick()
                self._json(HTTPStatus.OK, {"changed": changed})
                return
            if parsed.path == "/api/tasks/undo-many":
                restored = undo_many()
                sync.kick()
                self._json(HTTPStatus.OK, {"restored": restored})
                return
            if parsed.path == "/api/autostart":
                if "from" in data:
                    config.set_autostart_from(data["from"])
                if "on" in data:
                    autostart.set_on(data["on"] is True)
                self._json(HTTPStatus.OK, autostart.status())
                return
            if parsed.path == "/api/sync/alert-options":
                sync.set_alert_options(data)
                self._json(HTTPStatus.OK, sync.status())
                return
            if parsed.path == "/api/sync/start-dates":
                sync.set_start_dates(data)
                self._json(HTTPStatus.OK, sync.status())
                return
            if parsed.path == "/api/ui":
                self._json(HTTPStatus.OK, config.set_ui(data))
                return
            if parsed.path == "/api/google/tasks/draft":
                tasks = sync.local_tasks(int(data.get("days", 60)))
                self._json(HTTPStatus.OK, {"items": [task_sync.make_draft(tasks[key]) for key in data["source_keys"] if key in tasks]})
                return
            if parsed.path == "/api/google/tasks/send":
                if not granted(TASKS_SCOPE):
                    raise ValueError("먼저 Google 계정을 연결하고 할 일 권한을 승인해 주세요.")
                self._json(HTTPStatus.OK, {"sent": task_sync.send_tasks(data["items"])})
                sync.kick()
                return
            if parsed.path == "/api/sync/enable":
                sync.enable(data.get("feature"), data.get("on") is True, data.get("preview_id", ""))
                self._json(HTTPStatus.OK, sync.status())
                return
            if parsed.path == "/api/sync/run":
                sync.kick()
                self._json(HTTPStatus.OK, {"ok": True})
                return
            if parsed.path == "/api/sync/folder":
                if data.get("path"):
                    sync.set_folder(data["kind"], data["path"])
                else:
                    choose_folder(data["kind"])
                self._json(HTTPStatus.OK, sync.status())
                return
            if parsed.path == "/api/sync/reset-folder":
                # 새로 올라갈 양을 다시 확인하고 켜도록 저장 기능을 끈다.
                sync.enable("notes", False)
                sync.enable("files", False)
                drive_sync.reset()
                self._json(HTTPStatus.OK, sync.status())
                return
            if parsed.path == "/api/dismiss":
                dismiss(data.get("ids", []))
                EXTRACT_CACHE["mtime"] = 0
                self._json(HTTPStatus.OK, {"ok": True})
                return
            if parsed.path == "/api/export-ics":
                events = data.get("events", [])
                body = build_ics(events).encode("utf-8")
                self._send(
                    HTTPStatus.OK,
                    body,
                    "text/calendar; charset=utf-8",
                    {"Content-Disposition": 'attachment; filename="coolmemo-calendar.ics"'},
                )
                return
            if parsed.path == "/api/calendar/events":
                results = []
                calendar_id = data.get("calendar_id") or get_calendar_id()
                for event in data.get("events", []):
                    link = linked_event(event["source_table"], event["source_key"], event["occurrence_key"])
                    payload_hash = event_hash(event)
                    if link:
                        if link["calendar_id"] != calendar_id:
                            move_event(link["event_id"], link["calendar_id"], calendar_id)
                        result = update_event(link["event_id"], event, calendar_id)
                    else:
                        result = create_event(event, calendar_id)
                    save_link(
                        event["source_table"], event["source_key"], event["occurrence_key"], result["id"], payload_hash,
                        calendar_id,
                    )
                    results.append({"id": result["id"], "htmlLink": result.get("htmlLink", ""), "updated": bool(link)})
                EXTRACT_CACHE["mtime"] = 0
                self._json(HTTPStatus.OK, {"results": results})
                return
            self._json(HTTPStatus.NOT_FOUND, {"error": "지원하지 않는 요청입니다."})
        except Exception as error:
            logging.exception("POST %s failed", parsed.path)
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})


class AppServer(ThreadingHTTPServer):
    # Windows에서는 SO_REUSEADDR가 같은 포트 중복 바인딩을 허용하므로 끈다.
    allow_reuse_address = False
    daemon_threads = True


def open_browser(url=None):
    webbrowser.open(url or config.BASE_URL)


def _is_our_instance(port):
    try:
        with urllib.request.urlopen(f"http://{HOST}:{port}/api/ping", timeout=1.5) as response:
            return json.loads(response.read().decode()).get("app") == APP_ID
    except Exception:
        return False


def _bind_server():
    """(server, existing_url) 중 하나를 반환한다. 이미 실행 중이면 그 주소를 돌려준다."""
    for port in range(BASE_PORT, BASE_PORT + PORT_TRIES):
        try:
            server = AppServer((HOST, port), Handler)
        except OSError:
            if _is_our_instance(port):
                return None, f"http://{HOST}:{port}"
            continue
        config.set_port(port)
        return server, None
    raise RuntimeError("사용 가능한 로컬 포트를 찾지 못했습니다.")


def run(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    background = "--background" in argv
    # 자동 실행 바로가기만 --background를 쓴다. 바탕화면에서 직접 여는 것은 막지 않는다.
    if background and autostart.is_early():
        return
    setup_logging()
    ensure_directories()
    server, existing = _bind_server()
    if existing:
        if not background:
            open_browser(existing)
        return
    threading.Thread(target=discover_source_dbs, daemon=True).start()
    threading.Thread(target=sync.loop, daemon=True).start()
    if not background:
        threading.Timer(0.7, open_browser).start()
    logging.info("CoolMemo Calendar started at %s", config.BASE_URL)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
