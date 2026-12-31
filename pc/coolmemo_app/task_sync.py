"""고른 할 일만 Google 할 일로 보내고, 완료 여부를 양쪽에서 맞추고, 할 일 목록과 미완료 알림을 미리 만든다."""

import hashlib
import json
import re
import secrets
import urllib.parse
from datetime import date, datetime, time, timedelta

from . import google_api, storage
from .config import OPTIONS
from .drive_sync import KST, note_ref
from .google_api import GoogleError

TASKS_URL = "https://tasks.googleapis.com/tasks/v1"
CALENDAR_URL = "https://www.googleapis.com/calendar/v3/calendars"
LIST_NAME = OPTIONS["folder_name"]
# 둘 다 환경 설정에서 바꾸고, 빈 글자이면 만들지 않는다.
DEFAULT_LIST = OPTIONS["list_time"]  # 할 일 목록. 울리지 않는다.
DEFAULT_NOON = OPTIONS["alert_time"]  # 미완료 알림. 울린다.
NOON = " noon"
# 캘린더를 읽는 다른 프로그램이 구별할 수 있게 제목의 앞부분은 바꾸지 않는다.
LIST_TITLE, ALARM_TITLE = "[업무 목록] 오늘 할 일", "[업무 알림] 오늘 마감 미완료"
ALERT_DAYS = 30  # PC가 꺼져 있어도 울리도록 미리 만들어 두는 기간
LATE_DAYS = 7  # 기한이 지난 일을 계속 알리는 기간

# ---- 가리기 ----
# 문맥으로 짐작하는 것이라 빠질 수 있다. 그래서 보내기 전에 사용자가 최종 글을 보고 고친다.

_SURNAME = "김이박최정강조윤장임한오서신권황안송류유전홍고문양손배백허남심노하곽성차주우구민진지엄채원천방공현함변염여추도소석선설마길연위표명기반왕금옥육인맹제모탁국어은편용"
_NOT_NAME = (
    r"(?!(?:신청|안내|조사|동의|계획|보고|명단|명렬|서류|양식|자료|전체|전교|이번|이수|지원|지도|지난|지각|조퇴|결석|신입|전입|전출|재학|졸업|고등|중학|"
    r"학급|학년|학생|학부|담임|선생|교사|교감|교장|부장|주의|유의|성적|성취|수업|수행|제출|기말|기타|기간|현재|우리|모든|모두|여학|남학|"
    r"선정|선발|추천|우수|장학|정기|정규|방과|방학|공결|공문|표창|문의|문항|시험|원서|진로|진학|주소|하위|상위|최종|최대|오전|오후|오늘|"
    r"내일|금일|명일|명은|명이|명을|명의|원을|원이|인원|이상|이하|이내|이후|이전|미제|미참|미응|참여|참가|희망|해당|특수|다문|도움|소속|소외|연락|전화|전달|안전|방송|금요|도우|위반|마스|손소|한국|정보|기록|조회|조별|이동|한글|강당|강사|공지|현장|변경|배부|배정|원본|하는|이렇|주시|위원|이시|공모|원하|도서|서식|구글|오류|노트|문서|표시|추가)"
    r")")
_NAME = rf"{_NOT_NAME}[{_SURNAME}][가-힣OＯ○*]{{2}}(?![된할는를을의])"
_NAME_LOOSE = rf"{_NOT_NAME}[{_SURNAME}][가-힣OＯ○*]{{1,2}}"
_CLASS = r"(?:[1-6]\s*학년\s*)?\d{1,2}\s*반(?:\s*\d{1,2}\s*번)?|[1-3]\s*-\s*\d{1,2}(?:\s*-\s*\d{1,2})?"
_HIDDEN_PHONE, _HIDDEN_NAME = "(전화번호 가림)", "(이름 가림)"
MASKS = (
    (re.compile(r"(?<!\d)\d{6}\s*-\s*[1-8]\d{6}(?!\d)"), "(번호 가림)"),
    (re.compile(r"(?<![\d/=])(?:\+82[-. ]?\(?0?\)?|0)\d{1,2}[-. )]{0,2}\d{3,4}[-. ]?\d{4}(?!\d)"), _HIDDEN_PHONE),
    (re.compile(r"(?<![\d-])(?!20\d\d-)\d{3,4}-\d{4}(?![\d-])"), _HIDDEN_PHONE),
    (re.compile(rf"(?<!\d)[1-3]\d{{4}}(?!\d)\s*(?:번\s*)?[(\[]?\s*{_NAME_LOOSE}[)\]]?"), _HIDDEN_NAME),
    (re.compile(rf"(?<![가-힣]){_NAME_LOOSE}\s*[(\[]\s*(?:[1-3]\d{{4}}|{_CLASS})\s*[)\]]"), _HIDDEN_NAME),
    (re.compile(rf"(?<!\d)({_CLASS})(\s*[(\[]?\s*){_NAME}"), rf"\1\2{_HIDDEN_NAME}"),
    (re.compile(rf"(?<![가-힣]){_NAME}(?=\s*(?:학생|학부모|어머니|아버지|어머님|아버님|보호자|군(?![가-힣])|양(?![가-힣])))"), _HIDDEN_NAME),
    (re.compile(rf"((?:학생|성명|이름)\s*[:(]?\s*)(?<![가-힣]){_NAME}"), rf"\1{_HIDDEN_NAME}"),
    (re.compile(rf"(?<![가-힣]){_NAME}(?:(?:\s*[,·ㆍ、]\s*|/){_NAME})+"), _HIDDEN_NAME),
)


def mask(text):
    for pattern, replacement in MASKS:
        text = pattern.sub(replacement, text)
    return text


# ---- Google 할 일 ----

def make_draft(task, today=None):
    """보내기 전에 보여 줄 내용. 제목과 핵심 문장은 가린 뒤에 보여 준다."""
    today = (today or datetime.now(KST).date()).isoformat()
    dates = sorted((item["date"], item["time"]) for item in task["dates"])
    due, clock = next((item for item in dates if item[0] >= today), dates[-1] if dates else ("", ""))
    ref = note_ref("tbl_recv", task["source_key"], task["message_date"])
    saved = storage.drive_item(f"note-{ref}")
    notes = [f"보낸 사람: {task['person']}", f"받은 때: {task['message_date'][:16]}"]
    if due and clock:
        notes.append(f"마감: {due} {clock}")
    notes.append("핵심: " + mask(" / ".join(task["key_lines"][:3]) or task["title"])[:600])
    if saved and saved["link"]:
        notes.append(f"쪽지 원문: {saved['link']}")
    return {"source_key": task["source_key"], "ref": ref, "title": mask(task["title"])[:200], "due": due, "notes": "\n".join(notes)}


def _marker(ref):
    return f"[업무알림 {ref}]"


def _pages(url, params):
    token = None
    while True:
        data = google_api.call("GET", url, params={**params, "maxResults": 100, **({"pageToken": token} if token else {})})
        yield from data.get("items", [])
        token = data.get("nextPageToken")
        if not token:
            return


def _list_url(list_id):
    return f"{TASKS_URL}/lists/{urllib.parse.quote(list_id, safe='')}/tasks"


def _task_list():
    """다른 할 일과 섞이지 않게 전용 목록을 쓴다."""
    saved = storage.get_value("task_list")
    lists = list(_pages(f"{TASKS_URL}/users/@me/lists", {}))
    found = next((item for item in lists if item["id"] == saved), None) or next(
        (item for item in lists if item.get("title") == LIST_NAME), None)
    found = found or google_api.call("POST", f"{TASKS_URL}/users/@me/lists", {"title": LIST_NAME})
    storage.set_value("task_list", found["id"])
    return found["id"]


def _all_tasks(list_id):
    # Google 앱에서 완료한 일은 showHidden이 있어야 보인다.
    return _pages(_list_url(list_id), {"showCompleted": "true", "showHidden": "true", "showDeleted": "true"})


def clean_item(item):
    title = " ".join(str(item.get("title", "")).split())
    if not title:
        raise ValueError("할 일 제목이 비어 있습니다.")
    due = str(item.get("due") or "")
    if due:
        due = date.fromisoformat(due).isoformat()
    return {"source_key": int(item["source_key"]), "ref": str(item["ref"]), "title": title[:1000], "due": due,
            "notes": str(item.get("notes", "")).strip()[:7900]}


def send_tasks(items):
    """사용자가 화면에서 확인한 항목만 보낸다. 이미 보낸 것은 다시 만들지 않는다."""
    items = [clean_item(item) for item in items]
    links = storage.google_tasks()
    items = [item for item in items if links.get(item["source_key"], {}).get("state") != "active"]
    if not items:
        return 0
    list_id = _task_list()
    existing = None
    for item in items:
        key, marker, found = item["source_key"], _marker(item["ref"]), None
        if links.get(key, {}).get("state") == "pending":  # 지난번에 결과를 모른 채 끝났다.
            existing = existing if existing is not None else list(_all_tasks(list_id))
            found = next((task for task in existing if marker in task.get("notes", "") and not task.get("deleted")), None)
        storage.save_google_task(key, item["ref"], list_id, "", item["title"], item["due"], False, "pending")
        if not found:
            payload = {"title": item["title"], "notes": f"{item['notes']}\n{marker}"}
            if item["due"]:
                payload["due"] = f"{item['due']}T00:00:00.000Z"
            found = google_api.call("POST", _list_url(list_id), payload)
        storage.save_google_task(key, item["ref"], list_id, found["id"], item["title"], item["due"],
                                 found.get("status") == "completed", "active")
    return len(items)


def sync_status(local_done):
    """마지막으로 맞춘 상태와 비교해 바뀐 쪽을 반대쪽에 반영한다. local_done은 {source_key: 완료 여부}."""
    result = {"pushed": 0, "pulled": 0, "gone": 0}
    links = {key: row for key, row in storage.google_tasks().items() if row["state"] == "active"}
    for list_id in {row["list_id"] for row in links.values()}:
        try:
            remote = {task["id"]: task for task in _all_tasks(list_id)}
        except GoogleError as error:
            if error.status != 404:
                raise
            remote = {}
        for key, row in links.items():
            if row["list_id"] != list_id:
                continue
            task = remote.get(row["task_id"])
            if not task or task.get("deleted"):
                # Google에서 지웠다. 끝낸 일로 보지 않고 연결만 끊는다.
                storage.save_google_task(key, row["ref"], list_id, row["task_id"], row["title"], row["due"], row["done"], "gone")
                result["gone"] += 1
                continue
            there, here, done = task.get("status") == "completed", local_done.get(key, row["done"]), row["done"]
            if there != done:
                done = there
                if here != there:
                    storage.mark_task(key, "done" if there else "open")
                    result["pulled"] += 1
            elif here != done:
                google_api.call("PATCH", f"{_list_url(list_id)}/{urllib.parse.quote(row['task_id'], safe='')}",
                                {"status": "completed"} if here else {"status": "needsAction", "completed": None})
                done = here
                result["pushed"] += 1
            storage.save_google_task(key, row["ref"], list_id, row["task_id"], task.get("title") or row["title"],
                                     task.get("due", "")[:10], done, "active")
    return result


# ---- 할 일 목록과 미완료 알림 ----

def _alert_day(day, weekends=False):
    """주말에 알리지 않으면 주말 마감은 앞 금요일에 알린다."""
    return day if weekends else day - timedelta(days=max(0, day.weekday() - 4))


def _starts(key, noon, listing):
    """일정이 시작하는 때. 키는 목록이 '2027-01-05', 알림이 '2027-01-05 noon'이다. 끈 것은 그날 끝으로 보아 지울 수 있게 한다."""
    clock = time.fromisoformat((noon if key.endswith(NOON) else listing) or "23:59")
    return datetime.combine(date.fromisoformat(key[:10]), clock, KST)


def _line(row, day):
    when = date.fromisoformat(row["due"])
    day_text = f"{when.month}/{when.day} " if when != day else ""
    clock = row.get("time") or ""
    return f"- {row['title']}" + (f" ({day_text}{clock + ' ' if clock else ''}마감)" if day_text or clock else "")


def plan_alerts(rows, unsent_dates, now=None, noon=DEFAULT_NOON, listing=DEFAULT_LIST, weekends=False):
    """{키: 일정 내용}. rows는 보낸 할 일, unsent_dates는 아직 고르지 않은 쪽지의 날짜 목록이다."""
    now = now or datetime.now(KST)
    open_rows = sorted((row for row in rows if row["due"] and not row["done"]), key=lambda row: (row["due"], row.get("time") or "99"))
    plan = {}
    for offset in range(ALERT_DAYS):
        day = now.date() + timedelta(days=offset)
        if day.weekday() > 4 and not weekends:
            continue
        due, late = [], []
        for row in open_rows:
            when = date.fromisoformat(row["due"])
            if when == day or (when > day and _alert_day(when, weekends) == day):
                due.append(_line(row, day))
            elif when < day and (day - when).days <= LATE_DAYS:
                late.append(_line(row, day))
        unsent = sum(1 for value in unsent_dates if _alert_day(date.fromisoformat(value), weekends) == day)
        late_text = f" · 지난 일 {len(late)}건" if late else ""
        lines = ["오늘 마감", *(due or ["- 없음"])] + (["", "기한이 지난 미완료", *late] if late else [])
        morning, alarm = day.isoformat(), day.isoformat() + NOON
        if listing and (due or late or unsent) and _starts(morning, noon, listing) > now:
            more = ["", f"아직 고르지 않은 쪽지 {unsent}건도 이날 날짜가 있습니다. 메모 일정함에서 확인해 주세요."] if unsent else []
            plan[morning] = {"summary": f"{LIST_TITLE} {len(due)}건{late_text}" + (f" · 확인할 쪽지 {unsent}건" if unsent else ""),
                             "description": "\n".join(lines + more)}
        if noon and (due or late) and _starts(alarm, noon, listing) > now:
            plan[alarm] = {"summary": f"{ALARM_TITLE} {len(due)}건{late_text}", "description": "\n".join(lines)}
    return plan


def alert_payload(key, content, now, noon=DEFAULT_NOON, listing=DEFAULT_LIST):
    start = _starts(key, noon, listing)
    checked = f"{now.month}/{now.day} {now:%H:%M}에 마지막으로 맞춘 내용입니다. 그 뒤에 끝낸 일은 아직 남아 있을 수 있습니다."
    return {
        "summary": content["summary"], "description": f"{content['description'][:7800]}\n\n{checked}",
        "status": "confirmed", "visibility": "private", "transparency": "transparent",
        "start": {"dateTime": start.isoformat(), "timeZone": "Asia/Seoul"},
        "end": {"dateTime": (start + timedelta(minutes=10)).isoformat(), "timeZone": "Asia/Seoul"},
        # 목록은 넣기만 하고 울리지 않는다.
        "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 0}] if key.endswith(NOON) else []},
    }


def _events_url(calendar_id):
    return f"{CALENDAR_URL}/{urllib.parse.quote(calendar_id, safe='')}/events"


def _remove_event(row):
    try:
        google_api.call("DELETE", f"{_events_url(row['calendar_id'])}/{row['event_id']}")
    except GoogleError as error:
        if error.status not in (404, 410):
            raise


def sync_alerts(plan, calendar_id="primary", now=None, noon=DEFAULT_NOON, listing=DEFAULT_LIST):
    now = now or datetime.now(KST)
    result = {"written": 0, "removed": 0}
    rows = storage.alert_events()
    for key, row in list(rows.items()):
        if _starts(key, noon, listing) > now and (key not in plan or row["calendar_id"] != calendar_id):
            _remove_event(row)
            storage.delete_alert_event(key)
            del rows[key]
            result["removed"] += 1
    for key, content in plan.items():
        # 맞춘 시각 때문에 5분마다 모두 고치지 않도록, 하루 안의 일정은 한 시간에 한 번, 나머지는 하루에 한 번만 새로 적는다.
        start = _starts(key, noon, listing)
        checked = now.strftime("%Y-%m-%d %H" if start - now < timedelta(days=1) else "%Y-%m-%d")
        digest = hashlib.sha256(json.dumps([content, start.isoformat(), checked], sort_keys=True).encode()).hexdigest()
        row = rows.get(key)
        if row and row["hash"] == digest:
            continue
        payload = alert_payload(key, content, now, noon, listing)
        # id를 먼저 저장하므로 응답을 못 받고 다시 해도 같은 일정이 둘 생기지 않는다.
        event_id = row["event_id"] if row else f"coolmemo{key[:10].replace('-', '')}{secrets.token_hex(8)}"
        if not row:
            storage.save_alert_event(key, event_id, calendar_id, "")
        created = bool(row and row["hash"])
        try:
            if created:
                google_api.call("PATCH", f"{_events_url(calendar_id)}/{event_id}", payload)
            else:
                google_api.call("POST", _events_url(calendar_id), {"id": event_id, **payload})
        except GoogleError as error:
            if created and error.status in (404, 410):
                storage.delete_alert_event(key)  # 다음에 새로 만든다.
                continue
            if created or error.status != 409:
                raise
            google_api.call("PATCH", f"{_events_url(calendar_id)}/{event_id}", payload)
        storage.save_alert_event(key, event_id, calendar_id, digest)
        result["written"] += 1
    return result
