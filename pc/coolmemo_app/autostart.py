"""Windows에 로그인할 때 조용히 켜기. 시작프로그램 폴더의 바로가기 하나만 만들거나 지운다."""

import ctypes
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

from .config import APP_ROOT, get_autostart_from

NAME = "메모 일정함.lnk"
ARGUMENTS = f'-B "{APP_ROOT / "app.py"}" --background'
# 한글 파일 이름을 그대로 저장하지 못하는 PC가 있어 영문 이름으로 만들고 바꾼다. 값은 명령에 끼워 넣지 않고 환경변수로 넘긴다.
_SCRIPT = """$ErrorActionPreference = 'Stop'
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($env:CM_LINK)
$link.TargetPath = $env:CM_TARGET
$link.Arguments = $env:CM_ARGUMENTS
$link.WorkingDirectory = $env:CM_FOLDER
$link.IconLocation = $env:CM_ICON
$link.Save()"""


def _windows_folder(number):
    buffer = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, number, None, 0, buffer):
        raise OSError("Windows 폴더를 찾지 못했습니다.")
    return Path(buffer.value)


def startup_folder():
    return _windows_folder(7)  # CSIDL_STARTUP


def desktop_folder():
    return _windows_folder(16)  # CSIDL_DESKTOPDIRECTORY


def make_desktop_shortcut():
    """바탕화면 바로가기를 만든다. 같은 이름의 파일이 있으면 바꾸지 않고 번호를 붙인다."""
    folder, arguments = desktop_folder(), f'-B "{APP_ROOT / "app.py"}"'
    for number in range(1, 10):
        path = folder / (NAME if number == 1 else NAME.replace(".lnk", f" ({number}).lnk"))
        if not path.exists():
            _create(path, arguments)
            return path
        if arguments.encode("utf-16-le") in path.read_bytes():
            return path
    raise ValueError("바탕화면에 같은 이름의 바로가기가 너무 많습니다.")


def _is_ours(path):
    return ARGUMENTS.encode("utf-16-le") in path.read_bytes()


def is_on():
    try:
        return _is_ours(startup_folder() / NAME)
    except OSError:
        return False


def is_early(today=None):
    """자동 실행 시작일 전이면 True. 이 PC의 날짜로 본다."""
    start = get_autostart_from()
    return bool(start and (today or date.today()) < start)


def status():
    start = get_autostart_from()
    return {"autostart": is_on(), "autostartFrom": start.isoformat() if start else ""}


def set_on(on):
    path = startup_folder() / NAME
    if path.exists() and not _is_ours(path):
        raise ValueError(f"시작프로그램 폴더에 이름이 같은 다른 파일({NAME})이 있어 바꾸지 않았습니다.")
    if not on:
        path.unlink(missing_ok=True)
    elif not path.exists():
        _create(path)
    return is_on()


def _create(path, arguments=ARGUMENTS):
    draft = path.with_name("coolmemo-draft.lnk")
    values = {"CM_LINK": draft, "CM_TARGET": Path(sys.executable).with_name("pythonw.exe"), "CM_ARGUMENTS": arguments,
              "CM_FOLDER": APP_ROOT, "CM_ICON": f"{APP_ROOT / 'packaging' / 'app.ico'},0"}
    try:
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _SCRIPT], check=True, timeout=60,
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW,
                       env={**os.environ, **{name: str(value) for name, value in values.items()}})
        draft.rename(path)
    except (OSError, subprocess.SubprocessError) as error:
        draft.unlink(missing_ok=True)
        raise ValueError("바로가기를 만들지 못했습니다.") from error
