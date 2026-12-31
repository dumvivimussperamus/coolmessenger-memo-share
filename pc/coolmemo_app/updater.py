"""버전 표시. 이 프로그램은 스스로 업데이트를 확인하거나 설치하지 않는다."""

from .version import __version__


def current_version():
    return __version__
