import json
import os
import re
import sqlite3
import string
import sys
import threading
import urllib.parse
from datetime import date
from pathlib import Path


APP_NAME = "메모 일정함"
APP_ROOT = Path(__file__).resolve().parent.parent
RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", APP_ROOT))
LOCAL_APP_DATA = Path(os.environ.get("LOCALAPPDATA", Path.home()))
DATA_DIR = Path(os.environ.get("COOLMEMO_DATA_DIR") or APP_ROOT / "data")
STATIC_DIR = RESOURCE_ROOT / "static"
STATE_DB = DATA_DIR / "calendar_app.sqlite"
CLIENT_SECRET_FILE = DATA_DIR / "google_client.bin"
TOKEN_FILE = DATA_DIR / "google_token.bin"
SETTINGS_FILE = DATA_DIR / "settings.json"
# settings.json은 통째로 다시 쓰이므로, 켜져 있던 옛 버전이 지우지 못하게 따로 둔다.
AUTOSTART_FILE = DATA_DIR / "autostart.json"
LOG_FILE = DATA_DIR / "app.log"

HOST = "127.0.0.1"
BASE_PORT = int(os.environ.get("COOLMEMO_PORT", "8896"))
PORT_TRIES = 10
PORT = BASE_PORT
BASE_URL = f"http://{HOST}:{PORT}"
TIME_ZONE = "Asia/Seoul"

MAX_DAYS = 3660  # 화면에서 되돌아볼 수 있는 가장 긴 기간(약 10년)

THEMES = ("coral", "forest", "sky", "dark")
DEFAULT_THEME = "coral"
PERIODS = ("30", "60", "90", "180", "365", "730")
OPTIONS_FILE = APP_ROOT / "options.json"


def _is_period(value):
    """화면에 보여 줄 범위. "60" 같은 날수이거나 "2025-01-01" 같은 시작 날짜."""
    if not isinstance(value, str):
        return False
    if value in PERIODS:
        return True
    try:
        return date(2000, 1, 1) <= date.fromisoformat(value) <= date.today()
    except ValueError:
        return False


def _load_options():
    """안내 페이지에서 고른 처음 값. 환경 설정에서 바꾼 값(settings.json)이 있으면 그쪽을 쓴다.

    파일이 없거나 잘못된 값이면 아래 기본값을 쓴다. list_time과 alert_time은 빈 글자이면 끈 것이다.
    """
    value = {"theme": DEFAULT_THEME, "text_size": "normal", "start_date": "2027-01-01", "files_start_date": "", "folder_name": "업무 알림",
             "list_time": "08:00", "alert_time": "12:20", "weekends": False, "period": "60"}
    try:
        chosen = json.loads(OPTIONS_FILE.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return value
    if not isinstance(chosen, dict):
        return value
    clock = r"([01]\d|2[0-3]):[0-5]\d"
    checks = {
        "theme": lambda item: item in THEMES, "text_size": lambda item: item in TEXT_SIZES,
        "start_date": lambda item: bool(date.fromisoformat(item)), "files_start_date": lambda item: item == "" or bool(date.fromisoformat(item)), "folder_name": lambda item: bool(item.strip()) and len(item) <= 60,
        "list_time": lambda item: item == "" or bool(re.fullmatch(clock, item)),
        "alert_time": lambda item: item == "" or bool(re.fullmatch(clock, item)), "weekends": lambda item: type(item) is bool,
        "period": _is_period,
    }
    for name, check in checks.items():
        try:
            if name in chosen and check(chosen[name]):
                value[name] = chosen[name].strip() if isinstance(chosen[name], str) else chosen[name]
        except (TypeError, ValueError, AttributeError):
            pass
    return value


TEXT_SIZES = ("small", "normal", "large", "xlarge")
OPTIONS = _load_options()
LEGACY_THEMES = {"warm": "coral"}


def set_port(port):
    global PORT, BASE_URL
    PORT = port
    BASE_URL = f"http://{HOST}:{PORT}"


def ensure_directories():
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def load_settings():
    if not SETTINGS_FILE.exists():
        return {}
    try:
        value = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(value):
    ensure_directories()
    _write_json(SETTINGS_FILE, value)


def _write_json(path, value):
    """쓰는 도중에 읽히거나 끊겨도 반쪽 파일이 남지 않게 다 쓴 뒤 바꾼다."""
    draft = path.with_name(f"{path.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    try:
        draft.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(draft, path)
    finally:
        draft.unlink(missing_ok=True)


def get_autostart_from():
    """자동 실행을 시작할 날짜. 정하지 않았거나 읽을 수 없으면 None이고, 그때는 바로 켜진다."""
    try:
        return date.fromisoformat(json.loads(AUTOSTART_FILE.read_text(encoding="utf-8"))["from"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def set_autostart_from(value):
    try:
        start = date.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        raise ValueError("시작 날짜를 다시 골라 주세요.") from None
    ensure_directories()
    _write_json(AUTOSTART_FILE, {"from": start.isoformat() if start else ""})
    return start


def get_theme():
    theme = load_settings().get("theme", OPTIONS["theme"])
    theme = LEGACY_THEMES.get(theme, theme)
    return theme if theme in THEMES else DEFAULT_THEME


def set_theme(theme):
    if theme not in THEMES:
        raise ValueError("지원하지 않는 색상 테마입니다.")
    settings = load_settings()
    settings["theme"] = theme
    save_settings(settings)
    return theme


def get_ui():
    """글씨 크기와 일정 등록 화면의 두 칸 배치. 잘못된 값은 기본값으로 본다."""
    saved = load_settings().get("ui", {})
    share = saved.get("list_share")
    return {
        "text_size": saved.get("text_size") if saved.get("text_size") in TEXT_SIZES else OPTIONS["text_size"],
        "list_share": share if type(share) is int and 30 <= share <= 80 else None,
        "review_first": saved.get("review_first") is True,
        "period": saved.get("period") if _is_period(saved.get("period")) else OPTIONS["period"],
    }


def set_ui(changes):
    if "text_size" in changes and changes["text_size"] not in TEXT_SIZES:
        raise ValueError("지원하지 않는 글씨 크기입니다.")
    if "period" in changes and not _is_period(changes["period"]):
        raise ValueError("시작 날짜는 오늘이나 그 이전으로 골라 주세요.")
    share = changes.get("list_share")
    if share is not None and not (type(share) is int and 30 <= share <= 80):
        raise ValueError("칸 너비 값이 올바르지 않습니다.")
    settings = load_settings()
    settings["ui"] = {**get_ui(), **{name: changes[name] for name in ("text_size", "list_share", "review_first", "period") if name in changes}}
    save_settings(settings)
    return get_ui()


def get_start_dates():
    """(쪽지, 첨부파일)을 저장하기 시작할 날짜. 첨부파일 날짜를 따로 정하지 않았으면 쪽지와 같다."""
    saved = load_settings().get("sync", {})
    try:
        notes = date.fromisoformat(saved.get("start_date", OPTIONS["start_date"]))
    except (TypeError, ValueError):
        notes = date.fromisoformat(OPTIONS["start_date"])
    try:
        return notes, date.fromisoformat(saved.get("files_start_date", OPTIONS["files_start_date"]))
    except (TypeError, ValueError):
        return notes, notes


def get_calendar_id():
    return load_settings().get("calendar_id") or "primary"


def set_calendar_id(calendar_id):
    settings = load_settings()
    settings["calendar_id"] = str(calendar_id or "primary")
    save_settings(settings)
    return settings["calendar_id"]


def _search_roots():
    """쿨메신저 UDB가 있을 만한 위치와 탐색 깊이."""
    home = Path.home()
    roots = [
        (LOCAL_APP_DATA / "CoolMessenger", 3),
        (Path(os.environ.get("APPDATA", home / "AppData" / "Roaming")) / "CoolMessenger", 3),
        (home / "Documents" / "CoolMessenger", 3),
        (home / "Documents", 1),
        (home / "Desktop", 1),
        (home / "Downloads", 1),
        (Path(sys.executable).resolve().parent, 1),
    ]
    for env in ("ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        base = os.environ.get(env)
        if base:
            roots.append((Path(base) / "CoolMessenger", 3))
    if os.name == "nt":
        import ctypes

        for letter in string.ascii_uppercase:
            drive = f"{letter}:/"
            # 고정 디스크(3)만 검사해서 끊어진 네트워크 드라이브로 멈추지 않게 한다.
            if ctypes.windll.kernel32.GetDriveTypeW(drive) == 3:
                roots.append((Path(drive) / "CoolMessenger", 3))
    if not getattr(sys, "frozen", False):
        roots.extend(((APP_ROOT.parent, 1), (Path.cwd(), 1)))
    return roots


def _walk_udb(root, depth):
    try:
        entries = list(os.scandir(root))
    except OSError:
        return
    for entry in entries:
        try:
            if entry.is_file() and entry.name.lower().endswith(".udb"):
                yield Path(entry.path)
            elif depth > 0 and entry.is_dir(follow_symlinks=False) and not entry.name.startswith((".", "_coolmemo")):
                yield from _walk_udb(entry.path, depth - 1)
        except OSError:
            continue


def open_source_db(path, timeout=5):
    """UDB를 읽기 전용으로 연다. 메신저 폴더에 -wal/-shm 파일을 새로 만들지 않는다.

    내용이 있는 -wal이 이미 있으면 메신저가 쓰는 중이므로 그것까지 읽고, 없으면 immutable로 연다.
    """
    path = Path(path)
    wal = Path(f"{path}-wal")
    live = wal.exists() and wal.stat().st_size > 0
    uri = f"file:{urllib.parse.quote(path.as_posix(), safe='/:')}?mode=ro" + ("" if live else "&immutable=1")
    return sqlite3.connect(uri, uri=True, timeout=timeout)


def is_coolmessenger_db(path):
    """쿨메신저 메시지 테이블이 들어 있는 DB인지 읽기 전용으로 확인한다."""
    try:
        con = open_source_db(path, timeout=2)
        try:
            names = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            con.close()
    except sqlite3.Error:
        return False
    return "tbl_recv" in names or "tbl_send" in names


_DISCOVERY = {"done": False, "items": []}
_DISCOVERY_LOCK = threading.Lock()


def discover_source_dbs(refresh=False):
    """자동 탐색: 수정 시각이 가장 최근인 쿨메신저 UDB 순으로 반환한다."""
    with _DISCOVERY_LOCK:
        if refresh or not _DISCOVERY["done"]:
            _DISCOVERY["items"] = _scan_source_dbs()
            _DISCOVERY["done"] = True
        return [path for path in _DISCOVERY["items"] if path.exists()]


def _scan_source_dbs():
    found = {}
    for root, depth in _search_roots():
        if not root.exists() or not root.is_dir():
            continue
        for path in _walk_udb(root, depth):
            try:
                found[str(path.resolve()).lower()] = path.resolve()
            except OSError:
                continue
    ordered = sorted(found.values(), key=lambda path: path.stat().st_mtime, reverse=True)
    return [path for path in ordered if is_coolmessenger_db(path)]


def get_source_db():
    configured = load_settings().get("source_db", "")
    if configured:
        path = Path(configured).expanduser()
        if path.exists() and path.is_file():
            return path.resolve()
    discovered = discover_source_dbs()
    return discovered[0] if discovered else None


def set_source_db(path_value):
    path = Path(path_value).expanduser().resolve()
    if not path.exists() or not path.is_file() or path.suffix.lower() != ".udb":
        raise ValueError("사용할 수 있는 쿨메신저 UDB 파일을 선택해 주세요.")
    if not is_coolmessenger_db(path):
        raise ValueError("쿨메신저 메시지 데이터가 들어 있는 UDB 파일이 아닙니다.")
    settings = load_settings()
    settings["source_db"] = str(path)
    save_settings(settings)
    return path
