"""Google 요청의 공통 통로. 테스트는 send()만 가짜로 바꾸면 네트워크를 쓰지 않는다."""

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import google_calendar

DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
TASKS_SCOPE = "https://www.googleapis.com/auth/tasks"
TRIES = 4
_TOKEN_LOCK = threading.Lock()


class GoogleError(RuntimeError):
    """fatal이면 이번 동기화를 멈춘다. 아니면 그 항목만 다음에 다시 한다."""

    def __init__(self, message, status=0, fatal=False):
        super().__init__(message)
        self.status = status
        self.fatal = fatal


class NeedLogin(GoogleError):
    def __init__(self, message="Google 연결이 풀렸습니다. 환경 설정에서 다시 연결해 주세요."):
        super().__init__(message, 401, True)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # 이어 올리기의 308은 이동이 아니고, 토큰을 다른 주소로 넘기지도 않아야 한다.
    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def send(method, url, body=None, headers=None, timeout=60):
    """(상태, 소문자 헤더, 본문). 연결 자체가 실패하면 OSError가 난다."""
    request = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return response.status, {k.lower(): v for k, v in response.headers.items()}, response.read()
    except urllib.error.HTTPError as error:
        with error:
            return error.code, {k.lower(): v for k, v in error.headers.items()}, error.read()


def bearer():
    with _TOKEN_LOCK:
        try:
            return {"Authorization": f"Bearer {google_calendar.access_token()}"}
        except ValueError as error:
            raise NeedLogin(str(error)) from error
        except RuntimeError as error:
            if "invalid_grant" in str(error):
                raise NeedLogin() from error
            raise GoogleError("Google 로그인 확인에 실패했습니다.", fatal=True) from error


def _reason(body):
    try:
        error = json.loads(body.decode("utf-8", "replace"))["error"]
        reasons = [item.get("reason", "") for item in error.get("errors", []) + error.get("details", [])]
        return " ".join([*reasons, str(error.get("status", ""))])
    except (ValueError, KeyError, TypeError, AttributeError):
        return ""


def _throttled(status, reason):
    return status == 429 or (status == 403 and "rateLimitExceeded" in reason.replace("userRate", "rate"))


def failure(status, body):
    reason = _reason(body)
    if status == 401:
        return NeedLogin()
    if "storageQuotaExceeded" in reason:
        return GoogleError("Google 저장 공간이 부족합니다.", status, True)
    if "accessNotConfigured" in reason or "SERVICE_DISABLED" in reason:
        return GoogleError("Google Cloud에서 필요한 API를 아직 켜지 않았습니다.", status, True)
    if "insufficientPermissions" in reason or "ACCESS_TOKEN_SCOPE_INSUFFICIENT" in reason:
        return GoogleError("Google 권한이 빠져 있습니다. 환경 설정에서 권한을 다시 승인해 주세요.", status, True)
    if _throttled(status, reason):
        return GoogleError("Google 요청이 많아 잠시 멈췄습니다. 다음에 이어서 합니다.", status, True)
    return GoogleError(f"Google 요청 실패 ({status})", status, status >= 500)


def request(method, url, body=None, headers=None):
    """성공 응답만 돌려준다.

    만들기(POST)는 결과를 모르는 실패(시간 초과, 5xx)에서 되풀이하지 않는다. 같은 것이 두 개 생길 수 있어서다.
    """
    for attempt in range(TRIES):
        last = attempt == TRIES - 1
        try:
            status, reply_headers, reply = send(method, url, body, {**bearer(), **(headers or {})})
        except OSError as error:
            if last or method == "POST":
                raise GoogleError("Google에 연결하지 못했습니다.", fatal=True) from error
        else:
            if 200 <= status < 300:
                return reply_headers, reply
            again = _throttled(status, _reason(reply)) or (status >= 500 and method != "POST")
            if last or not again:
                raise failure(status, reply)
        time.sleep(2 ** attempt)


def call(method, url, payload=None, params=None):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    _, reply = request(method, url, body, {"Content-Type": "application/json; charset=utf-8"})
    return json.loads(reply.decode("utf-8")) if reply.strip() else {}
