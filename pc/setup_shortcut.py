"""바탕화면 바로가기를 만들고 프로그램을 연다. setup.cmd가 부른다."""

import subprocess
import sys
from pathlib import Path

from coolmemo_app import autostart

try:
    link = autostart.make_desktop_shortcut()
    print(f"바탕화면에 바로가기를 만들었습니다: {link.name}")
except (OSError, ValueError) as error:
    print(f"바로가기를 만들지 못했습니다. {error}")
subprocess.Popen([str(Path(sys.executable).with_name("pythonw.exe")), "-B", str(autostart.APP_ROOT / "app.py")], cwd=autostart.APP_ROOT)
print("잠시 뒤 브라우저에 메모 일정함이 열립니다. 이 창은 닫으셔도 됩니다.")
