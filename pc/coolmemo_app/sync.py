"""자동 동기화의 켜기·끄기, 미리보기, 실행. 네 기능 모두 기본은 꺼짐이다."""

import logging
import os
import secrets
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta

from . import config, drive_sync, google_api, storage, task_sync
from .completion import build_tasks
from .drive_sync import KST
from .google_calendar import EVENTS_SCOPE, granted
from .google_api import DRIVE_SCOPE, TASKS_SCOPE, GoogleError

FEATURES = {"notes": DRIVE_SCOPE, "files": DRIVE_SCOPE, "tasks": TASKS_SCOPE, "alerts": EVENTS_SCOPE}
INTERVAL = 300
ROUND_SECONDS = 240  # 한 번에 파일과 쪽지를 각각 이만큼만 올리고, 할 일과 알림을 맞춘 뒤 이어서 한다.
STATE = {"running": False, "last": 0, "error": "", "counts": {}}
_LOCK = threading.Lock()
_WAKE = threading.Event()
_PREVIEW = {"id": ""}
_LOCAL = {"key": None, "items": []}


def settings():
    saved = config.load_settings().get("sync", {})
    return {
        **{name: bool(saved.get(name)) for name in FEATURES},
        "received_dir": saved.get("received_dir") or drive_sync.default_received_dir(),
        "docs_dir": saved.get("docs_dir", ""),
        "list_time": saved.get("list_time", task_sync.DEFAULT_LIST),
        "alert_time": saved.get("alert_time", task_sync.DEFAULT_NOON),
        "weekends": bool(saved.get("weekends", config.OPTIONS["weekends"])),
    }


def _save(**changes):
    value = config.load_settings()
    value["sync"] = {**value.get("sync", {}), **changes}
    config.save_settings(value)


def turn_all_off():
    _save(**{name: False for name in FEATURES})


def set_alert_options(changes):
    """목록 시각, 알림 시각, 주말 포함 여부. 시각이 빈 글자이면 그 일정은 만들지 않는다."""
    now, new = settings(), {}
    for name in ("list_time", "alert_time"):
        if name not in changes:
            continue
        try:
            new[name] = datetime.strptime(changes[name], "%H:%M").strftime("%H:%M") if changes[name] != "" else ""
        except (TypeError, ValueError):
            raise ValueError("시각을 시와 분으로 골라 주세요.") from None
        if new[name] > "23:40":
            raise ValueError("시각은 밤 11시 40분보다 이르게 골라 주세요.")
    if "weekends" in changes:
        new["weekends"] = changes["weekends"] is True
    listing, alert = new.get("list_time", now["list_time"]), new.get("alert_time", now["alert_time"])
    if listing and listing == alert:
        raise ValueError("목록과 알림의 시각을 서로 다르게 골라 주세요.")
    _save(**new)
    kick()


def set_start_dates(changes):
    """저장 시작 날짜. files_start_date가 빈 글자이면 쪽지와 같은 날짜를 쓴다.

    날짜를 앞당기면 올라갈 양이 늘어나므로 그 기능을 끄고 다시 미리보고 켜게 한다. 이미 올라간 것은 그대로 둔다.
    """
    before, new = config.get_start_dates(), {}
    for name in ("start_date", "files_start_date"):
        if name not in changes:
            continue
        try:
            value = changes[name]
            new[name] = "" if name == "files_start_date" and value == "" else date.fromisoformat(value).isoformat()
        except (TypeError, ValueError):
            raise ValueError("시작 날짜를 다시 골라 주세요.") from None
        if new[name] and not "2000-01-01" <= new[name] <= "2100-01-01":
            raise ValueError("시작 날짜를 다시 골라 주세요.")
    _save(**new)
    after = config.get_start_dates()
    _save(**{name: False for name, old, now in zip(("notes", "files"), before, after) if now < old})
    _PREVIEW["id"] = ""


def set_folder(kind, path):
    path = os.path.abspath(str(path or ""))
    if kind not in drive_sync.KINDS or not path or not os.path.isdir(path):
        raise ValueError("올릴 파일이 들어 있는 폴더를 선택해 주세요.")
    current, docs = settings(), kind == "docs"
    other = current["received_dir" if docs else "docs_dir"]
    if other:
        a, b = os.path.normcase(path), os.path.normcase(os.path.abspath(other))
        if os.path.splitdrive(a)[0] == os.path.splitdrive(b)[0] and os.path.commonpath([a, b]) in (a, b):
            raise ValueError("받은 파일 폴더와 공문 폴더는 서로 겹치지 않아야 합니다.")
    if docs and os.path.normcase(path) != os.path.normcase(current["docs_dir"]):
        drive_sync.remember_existing(path)
    # 폴더가 바뀌면 올라갈 양도 바뀌므로 다시 미리보고 켜게 한다.
    _save(**{"docs_dir" if docs else "received_dir": path, "files": False})


def local_tasks(days=60):
    source = config.get_source_db()
    key = (str(source), source.stat().st_mtime, days, datetime.now().date()) if source else None
    if key != _LOCAL["key"]:
        _LOCAL.update(items=build_tasks(source, days) if source else [], key=key)
    marks = storage.task_marks()
    return {item["source_key"]: {**item, "status": marks.get(item["source_key"], item["auto_status"])} for item in _LOCAL["items"]}


def _linked_tasks():
    rows = {key: row for key, row in storage.google_tasks().items() if row["state"] == "active"}
    oldest = min((row["ref"].rsplit("-", 1)[1][:8] for row in rows.values()), default="")
    days = 60
    if oldest:
        days = max(days, min(config.MAX_DAYS, (datetime.now() - datetime.strptime(oldest, "%Y%m%d")).days + 2))
    return rows, local_tasks(days)


def _alert_plan(now=None):
    rows, tasks = _linked_tasks()
    unsent = [value for key, task in tasks.items() if key not in rows and task["status"] != "done"
              for value in {item["date"] for item in task["dates"]}]
    planned = []
    for key, row in rows.items():
        task = tasks.get(key)
        # Google 할 일에는 시각이 없으므로 쪽지에서 읽은 시각을 쓴다. 보내면서 날짜를 바꿨으면 비워 둔다.
        clock = min((item["time"] for item in task["dates"] if item["date"] == row["due"] and item["time"]), default="") if task else ""
        planned.append({**row, "time": clock, "done": task["status"] == "done" if task else row["done"]})
    options = settings()
    return task_sync.plan_alerts(planned, unsent, now, options["alert_time"], options["list_time"], options["weekends"])


def _files():
    folders = settings()
    return (drive_sync.new_files(folders["received_dir"], "received"), drive_sync.new_files(folders["docs_dir"], "docs"))


def preview():
    """지금 켜면 무엇이 얼마나 올라가는지. 이 PC 안에서만 센다(남은 공간만 연결된 때 묻는다)."""
    source = config.get_source_db()
    notes = drive_sync.pending_notes(source) if source else []
    received, docs = _files()
    rows, _ = _linked_tasks()
    free = None
    if granted(DRIVE_SCOPE):
        try:
            free = drive_sync.free_bytes()
        except (GoogleError, KeyError, ValueError):
            pass
    _PREVIEW["id"] = secrets.token_hex(8)
    return {
        "id": _PREVIEW["id"],
        "notes": {"count": len(notes), "bytes": sum(len(drive_sync.note_html(note)) for note in notes),
                  "older": drive_sync.older_count(source) if source else 0},
        "received": {"count": len(received), "bytes": sum(item["size"] for item in received)},
        "docs": {"count": len(docs), "bytes": sum(item["size"] for item in docs)},
        "tasks": {"count": len(rows)},
        "alerts": {"count": len(_alert_plan())},
        "free": free,
    }


def enable(feature, on, preview_id=""):
    if feature not in FEATURES:
        raise ValueError("알 수 없는 기능입니다.")
    if on:
        if not granted(FEATURES[feature]):
            raise ValueError("먼저 Google 계정을 연결하고 이 기능에 필요한 권한을 승인해 주세요.")
        if not preview_id or preview_id != _PREVIEW["id"]:
            raise ValueError("올라갈 건수와 용량을 먼저 확인해 주세요.")
        if feature == "files" and not (settings()["received_dir"] or settings()["docs_dir"]):
            raise ValueError("올릴 폴더를 먼저 선택해 주세요.")
    _save(**{feature: bool(on)})
    if on:
        kick()


def status():
    starts, source = config.get_start_dates(), config.get_source_db()
    try:
        oldest = drive_sync.oldest_day(source) if source else ""
    except sqlite3.Error:
        oldest = ""
    return {**settings(), "root_name": drive_sync.ROOT_NAME, "start_date": starts[0].isoformat(), "files_start_date": starts[1].isoformat(), "oldest": oldest,
            "files_start_same": not config.load_settings().get("sync", {}).get("files_start_date", config.OPTIONS["files_start_date"]), **{f"can_{name}": granted(scope) for name, scope in FEATURES.items()}, "state": dict(STATE)}


def run_once(now=None):
    """켜 둔 기능만 한 번 실행한다. 한 항목이 실패해도 나머지는 계속한다."""
    options = settings()
    if not any(options[name] for name in FEATURES) or not _LOCK.acquire(blocking=False):
        return False
    counts = {"notes": 0, "files": 0, "waiting": 0, "failed": 0}
    STATE.update(running=True, error="", counts=counts)
    folders, since = drive_sync.Folders(), drive_sync.file_start()
    notes, left, index, waiting, hold = [], [], {}, set(), set()

    def on(name):
        # 실행하는 도중에 껐으면 남은 것을 올리지 않는다.
        return options[name] and settings()[name]

    def each(name, items, action):
        end = time.monotonic() + ROUND_SECONDS
        for i, item in enumerate(items):
            if not on(name):
                return
            if i and time.monotonic() >= end:  # 오래된 것이 많을 때 할 일과 알림이 몇 시간씩 밀리지 않게 한다.
                counts["left"] = counts.get("left", 0) + len(items) - i
                return
            try:
                action(item)
            except (GoogleError, OSError) as error:
                if getattr(error, "fatal", False):
                    raise
                logging.warning("sync item failed: %s", type(error).__name__)
                counts["failed"] += 1

    def add_file(item):
        if not drive_sync.is_ready(item):
            counts["waiting"] += 1
            return
        if drive_sync.upload_file(item, notes, folders):
            counts["files"] += 1
        left.remove(item)

    def links(note):
        return drive_sync.attachments(note, index, waiting, checked=options["files"], since=since)

    def add_note(note):
        if drive_sync.must_hold(note, hold):
            return  # 첨부가 곧 올라간다. 처음부터 링크를 넣으려고 다음 차례로 미룬다.
        drive_sync.upload_note(note, folders, links(note))
        counts["notes"] += 1

    def refresh(note):
        if drive_sync.must_hold(note, hold):
            return
        result = drive_sync.refresh_note(note, links(note))
        if result == "written":
            counts["linked"] = counts.get("linked", 0) + 1
        elif result == "edited":
            logging.info("note document was edited by the user; left as it is")

    def save_to_drive():
        nonlocal notes, left, index, waiting, hold
        if not (options["notes"] or options["files"]):
            return
        if not granted(DRIVE_SCOPE):
            raise google_api.NeedLogin()
        source = config.get_source_db()
        notes = drive_sync.notes_since(source) if source else []
        # 파일을 먼저 올려야 쪽지에 링크를 넣을 수 있다.
        left = [item for group in _files() for item in group] if on("files") else []
        each("files", list(left), add_file)
        if on("notes"):
            index, (waiting, hold) = drive_sync.file_index(), drive_sync.waiting_names(left)
            done = storage.drive_keys("note")
            newest = sorted(notes, key=lambda note: note["when"], reverse=True)  # 최근 쪽지부터 볼 수 있게 한다.
            each("notes", [note for note in newest if f"note-{note['ref']}" not in done], add_note)
            done, docs = storage.drive_keys("note"), storage.note_docs()
            each("notes", [note for note in newest if f"note-{note['ref']}" in done
                           and drive_sync.needs_refresh(note, links(note), docs)], refresh)
            counts["edited"] = sum(doc["state"] == "edited" for doc in storage.note_docs().values())

    def match_tasks():
        if on("tasks"):
            _, tasks = _linked_tasks()
            counts.update(task_sync.sync_status({key: task["status"] == "done" for key, task in tasks.items()}))

    def write_alerts():
        if on("alerts"):
            counts.update(alerts=task_sync.sync_alerts(_alert_plan(now), config.get_calendar_id(), now, options["alert_time"], options["list_time"])["written"])

    try:
        # 오래 걸리는 저장은 마지막에 한다. 하나가 멈춰도 나머지는 한다.
        for part in (match_tasks, write_alerts, save_to_drive):
            try:
                part()
            except GoogleError as error:
                STATE["error"] = STATE["error"] or str(error)
            except Exception as error:
                # 쪽지 내용이 기록에 남지 않게 종류만 적는다.
                logging.error("sync failed: %s", type(error).__name__)
                STATE["error"] = STATE["error"] or f"동기화 중 문제가 생겼습니다 ({type(error).__name__})."
    finally:
        STATE.update(running=False, last=time.time())
        _LOCK.release()
    return True


def kick():
    _WAKE.set()


def loop():
    while True:
        run_once()
        # 쓰는 중이던 파일이 있으면 조용해질 때쯤 다시 본다.
        if STATE["counts"].get("left") and not STATE["error"]:
            wait = 2  # 올릴 것이 남았으니 바로 이어서 한다.
        else:
            wait = drive_sync.QUIET_SECONDS + 5 if STATE["counts"].get("waiting") else INTERVAL
        _WAKE.wait(wait)
        _WAKE.clear()
