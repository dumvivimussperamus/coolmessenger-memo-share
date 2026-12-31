"""받은 할 일에 내가 보낸 쪽지로 답했는지 판정한다.

done    완료: 요청한 사람에게 보낸 답이고, 요청한 일이나 자료를 처리한 것이 분명하다.
confirm 완료 확인 필요: 관련 답은 있지만 처리했는지 분명하지 않다.
open    미완료: 관련 답이 없다.

잘못된 "완료"가 가장 해로우므로 애매하면 항상 confirm으로 둔다. 결과는 어디에도 저장하지 않는다.
메신저 밖에서 처리한 일(결재 시스템, 설문, 대면 전달)은 알 수 없어 open으로 남는다.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

from .config import MAX_DAYS, open_source_db
from .extractor import (
    BOILERPLATE_RE, COURTESY_RE, GREETING_RE, QUESTION_RE, REQUEST_RE, URL_RE,
    Message, compact, extract_candidates, extract_undated, message_text, own_text,
)

DONE, CONFIRM, OPEN = "done", "confirm", "open"
WEAK_LINK_DAYS = 14  # 인용 없이 보낸 쪽지를 관련 답 후보로 보는 기간
MAX_RECEIVERS = 3  # 이보다 많은 사람에게 보낸 쪽지는 답이 아니라 안내로 본다.

QUOTE_HEAD_RE = re.compile(
    r"님(?:이 보낸글|의 보낸 메시지 전달)\s*>>\s*(20\d{2}[/-]\d{2}[/-]\d{2} \d{2}:\d{2}:\d{2})"
)

# 요청한 일과 답에서 했다는 일이 같은 종류인지 본다.
ACTIONS = {
    "send": r"보내|보냈|보냅|제출|송부|회신|전달|공유|취합|발송",
    "approve": r"상신|품의|결재|기안|올려|올렸",
    "write": r"입력|작성|등록|수정|기재|기록",
    "survey": r"설문|응답|참여|신청",
    "check": r"확인|검토|점검",
    "return": r"반납|수거|정리|옮[겨기]",
}
MATERIAL_RE = re.compile(
    r"보내|제출|송부|전송|회신|전달|공유|받을 수|(?:파일|자료|명단|사진|양식|서류)[^\n]{0,10}(?:주세요|주시|부탁)"
)
NEGATIVE_RE = re.compile(r"말아|마시고|마시기|않도록|삼가")
# 묻는 꼴이지만 답이 아니라 행동을 바라는 말
ASKS_ACTION_RE = re.compile(r"보시겠|주시겠|주실|받을 수|해[ \t]*주|부탁")
PAST_DONE_RE = re.compile(
    r"(?:제출|입력|완료|작성|수정|상신|등록|발송|전달|송부|처리|신청|결재|응답|참여|회신|반납|품의|기안|공유|정리|검토|점검|확인)"
    r"[ \t]*(?:을|를|은|는)?[ \t]*(?:다[ \t]*)?(?:했(?!으면|다면|는데도)|하였|해[ \t]*(?:두었|뒀|놓았|놨|드렸)|드렸|완료|됐|되었|마쳤)"
    r"|보냈(?!으면|다면)|보내[ \t]*드렸|올렸(?!으면)|올려[ \t]*(?:두었|뒀|놓았|놨|드렸)|제출[ \t]*완료|옮겼"
)
SENDING_NOW_RE = re.compile(
    r"보내[ \t]*드립니다|보냅니다|보내드려요|송부(?:합니다|드립니다)|제출합니다|제출드립니다|첨부(?:합니다|드립니다|했|하였)|"
    r"전달드립니다|회신드립니다|파일[ \t]*드립니다|여기[ \t]*있습니다"
)
# 하나라도 있으면 완료로 치지 않는다.
UNSURE_RE = re.compile(
    r"겠습니다|겠어요|겠슴|[할릴갈올낼]게요|[할릴]께요|[할릴]께|예정|나중|이따|잠시|조금만|아직|못[ \t]*[했하보찾]|안[ \t]*[했됐되]|않[았습]|"
    r"일부|나머지|우선|일단|먼저|다시[ \t]*(?:보내|드리)|잘못|오류|혹시|주세요|주시면|주십시오|부탁|바랍니다|려고|중입니다|중이에요|"
    r"어렵|죄송|확인해[ \t]*보|알아[ \t]*보|모르|취소|천천히|자신이?[ \t]*없|알고[ \t]*있|[?？]|같습니다|같아요|듯"
)
ANSWER_RE = re.compile(
    r"(?:셔도|해도|여도|어도|아도|으면|하면|시면)[ \t]*(?:됩니다|돼요|되세요|좋습니다|괜찮)|가능합니다|가능해요|불가능|"
    r"없습니다|없어요|있습니다|있어요|맞습니다|맞아요|아닙니다|아니에요|필요[ \t]*(?:없|합니다)|괜찮습니다|괜찮아요|"
    r"(?:\d|[가-힣])(?:입니다|이에요|예요)"
)
ACK_RE = re.compile(
    r"(?:네|넵|넹|예|옙|알겠습니다|알겠어요|확인했습니다|확인하였습니다|감사합니다|감사해요|고맙습니다|고생\S*|수고\S*|"
    r"부장님|선생님|쌤|안녕하세요|안녕하십니까|[ㅎㅋㅠㅜ^~!.,♡♥\s])+"
)

STOP_WORDS = {
    "선생님", "부장님", "교감선생님", "교장선생님", "안녕하세요", "안녕하십니까", "감사합니다", "부탁드립니다", "바랍니다",
    "안내", "안내드립니다", "관련", "관련하여", "첨부", "첨부파일", "파일", "자료", "내용", "확인", "참고", "오늘", "내일",
    "학년도", "학년", "학기", "학교", "고등학교", "까지", "제출", "작성", "부탁", "경우", "메시지", "혹시", "보내", "보내드립니다",
    "수정", "최종", "양식", "서식", "붙임", "사본", "계획", "결과", "운영", "담당", "업무", "교사", "학생",
    "위해", "있는", "없는", "합니다", "입니다", "드립니다", "주세요", "아래", "이번", "해당", "그리고",
}
_PARTICLE_RE = re.compile(r"(?:으로|에서|에게|까지|부터|이나|을|를|은|는|이|가|의|에|로|와|과|도|만)$")


@dataclass(frozen=True)
class Request:
    message: Message
    sender_key: str
    files: tuple = ()


@dataclass(frozen=True)
class Reply:
    key: int
    date: str
    receiver_keys: tuple
    title: str
    body: str
    files: tuple = ()
    quoted_at: str = field(default="")


def member_keys(value):
    """"|2|1201|1305|" -> ("1201", "1305"). 첫 칸은 인원수다."""
    return tuple(part for part in str(value or "").split("|")[2:] if part)


def file_names(value):
    """FilePath "|개수|전체;크기…|폴더|이름|번호|…"에서 이름만 꺼낸다."""
    parts = str(value or "").split("|")
    try:
        count = int(parts[1])
    except (IndexError, ValueError):
        return ()
    return tuple(name.strip("\\") for name in parts[4::3][:count] if name.strip("\\"))


def quoted_at(body):
    """답장이 바로 위에 인용한 쪽지의 시각. 더 오래된 인용은 보지 않는다."""
    match = QUOTE_HEAD_RE.search(compact(body))
    return match.group(1).replace("-", "/") if match else ""


def make_reply(key, sent_date, receiver_key, title, body, file_path=""):
    return Reply(int(key), compact(sent_date), member_keys(receiver_key), compact(title), compact(body),
                 file_names(file_path), quoted_at(body))


@lru_cache(maxsize=50_000)
def _moment(value):
    try:
        return datetime.strptime(value[:19], "%Y/%m/%d %H:%M:%S")
    except ValueError:
        return None


def _words(text):
    words = set()
    for token in re.findall(r"[가-힣]{2,}|[A-Za-z]{3,}", text):
        stem = _PARTICLE_RE.sub("", token) if len(token) > 2 else token
        if len(stem) >= 2 and token not in STOP_WORDS and stem not in STOP_WORDS:
            words.add(stem.lower())
    return words


def _overlap(left, right):
    return {a for a in left for b in right if a == b or (min(len(a), len(b)) >= 3 and (a in b or b in a))}


@lru_cache(maxsize=50_000)
def request_lines(message):
    """부탁·마감·질문이 들어 있는 줄. 인사와 상투적인 문구는 뺀다."""
    text = COURTESY_RE.sub(" ", URL_RE.sub(" ", own_text(message)))
    title = compact(message.title)
    lines, seen = [], set()
    for line in text.splitlines():
        line = line.strip()
        if not line or BOILERPLATE_RE.search(line) or (line == title and title in text.replace(title, "", 1)):
            continue
        asks = REQUEST_RE.search(line) or re.search(r"까지", line)
        question = QUESTION_RE.search(line) and not GREETING_RE.search(line)
        if (asks or question) and line not in seen:
            seen.add(line)
            lines.append((line, "request" if asks else "question"))
    return lines


def _actions(text):
    return {name for name, pattern in ACTIONS.items() if re.search(pattern, text)}


def _judge(request, lines, reply, link):
    """(판정, 이유). link는 다음 중 하나다.

    quoted: 내 답이 이 쪽지를 인용했다. 완료는 이때만 나온다.
    later:  인용 없이 뒤에 보냈다.
    other:  같은 사람이 그 뒤에 보낸 다른 쪽지(재촉 등)를 인용했다.
    """
    text = own_text(Message("tbl_send", reply.key, "", reply.date, reply.title, "", reply.body))
    asked = "\n".join(line for line, _ in lines)
    kinds = {kind for _, kind in lines}
    request_words = _words(own_text(request.message)) | _words(" ".join(request.files))
    file_overlap = _overlap(_words(" ".join(reply.files)), request_words)
    text_overlap = _overlap(_words(text), request_words)
    if link != "quoted":
        if len(reply.receiver_keys) > MAX_RECEIVERS:
            return None, ""
        if not file_overlap and len(text_overlap) < 2:
            # 같은 날 그 사람에게만 보낸 "네"는 인용이 없어도 관련 답일 수 있다.
            same_day = reply.date[:10] == request.message.message_date[:10]
            if link == "later" and same_day and len(reply.receiver_keys) == 1 and text and ACK_RE.fullmatch(text):
                return CONFIRM, "acknowledged_only"
            # 받은 지 한 시간 안에 그 사람에게만 보낸 쪽지도 답일 수 있다.
            received, sent = _moment(request.message.message_date), _moment(reply.date)
            if link == "later" and len(reply.receiver_keys) == 1 and sent - received <= timedelta(hours=1):
                return CONFIRM, "sent_soon_after"
            return None, ""
    elif len(reply.receiver_keys) > MAX_RECEIVERS:
        return CONFIRM, "sent_to_many"

    unsure = bool(UNSURE_RE.search(text))
    several = len(lines) > 1
    if reply.files:
        if unsure:
            return CONFIRM, "file_but_unsure"
        if several:
            return CONFIRM, "file_but_several_requests"
        if not MATERIAL_RE.search(asked) or NEGATIVE_RE.search(asked) or kinds == {"question"}:
            return CONFIRM, "file_not_requested"
        if link != "quoted":
            return CONFIRM, "file_without_quote"
        if file_overlap:
            return DONE, "requested_file_sent"
        return CONFIRM, "file_name_unrelated"
    if not text or ACK_RE.fullmatch(text):
        return CONFIRM, "acknowledged_only"
    if unsure:
        return CONFIRM, "promise_or_question"
    past = PAST_DONE_RE.search(text)
    if past and "셨" not in text:
        if several:
            return CONFIRM, "reported_but_several_requests"
        if link == "quoted" and _actions(past.group(0)) & _actions(asked) and not NEGATIVE_RE.search(asked):
            return DONE, "reported_done"
        return CONFIRM, "reported_other_action"
    if kinds == {"question"} and link == "quoted" and not several and not ASKS_ACTION_RE.search(asked) and ANSWER_RE.search(text):
        return DONE, "question_answered"
    return CONFIRM, "unclear_reply"


def assess(request, replies):
    """한 받은 쪽지의 판정과 근거."""
    received = _moment(request.message.message_date)
    lines = request_lines(request.message)
    evidence = []
    for reply in replies:
        sent = _moment(reply.date)
        if request.sender_key not in reply.receiver_keys or not received or not sent or sent <= received:
            continue
        if reply.quoted_at:
            if reply.quoted_at != request.message.message_date[:19]:
                quoted = _moment(reply.quoted_at)
                if not quoted or quoted < received or sent - received > timedelta(days=WEAK_LINK_DAYS):
                    continue  # 이 부탁보다 먼저 온 쪽지에 대한 답이다.
                link = "other"
            else:
                link = "quoted"
        elif sent - received <= timedelta(days=WEAK_LINK_DAYS):
            link = "later"
        else:
            continue
        status, reason = _judge(request, lines, reply, link)
        if status:
            evidence.append({"sent_key": reply.key, "sent_date": reply.date, "link": link, "status": status, "reason": reason})
    status = OPEN
    if evidence:
        status = DONE if any(item["status"] == DONE for item in evidence) else CONFIRM
    best = next((item for item in evidence if item["status"] == status), None)
    return {
        "status": status,
        "reason": best["reason"] if best else "no_related_reply",
        "sent_key": best["sent_key"] if best else None,
        "evidence": evidence,
    }


@lru_cache(maxsize=50_000)
def _dated(message):
    """읽기만 하는 extract_candidates. 같은 쪽지를 다시 풀지 않는다."""
    return extract_candidates(message)


@lru_cache(maxsize=50_000)
def task_ids(message):
    """이 쪽지가 할 일이면 후보 id 목록, 단순 일정 안내나 잡담이면 빈 목록."""
    if message.source_table != "tbl_recv":
        return []
    dated = _dated(message)
    if dated:
        return [item["id"] for item in dated] if request_lines(message) else []
    undated = extract_undated(message)
    return [undated["id"]] if undated else []


def read_exchange(source_db: Path, days=60):
    """(받은 쪽지, 보낸 쪽지). DB는 읽기 전용으로만 연다."""
    cutoff = (datetime.now() - timedelta(days=max(1, min(days, MAX_DAYS)))).strftime("%Y/%m/%d")
    con = open_source_db(source_db)
    alive = "(DeletedDate IS NULL OR DeletedDate = '')"
    requests = [
        Request(
            Message("tbl_recv", int(key), "받은 메모", compact(when), compact(title), compact(person),
                    message_text(text, body)),
            (member_keys(sender_key) or ("",))[0], file_names(path),
        )
        for key, when, title, person, text, body, sender_key, path in con.execute(
            "SELECT MessageKey, ReceiveDate, Title, Sender, MessageText, MessageBody, SenderKey, FilePath FROM tbl_recv "
            f"WHERE ReceiveDate >= ? AND {alive} ORDER BY ReceiveDate", (cutoff,))
    ]
    replies = [
        make_reply(key, when, receiver, title, message_text(text, body), path)
        for key, when, title, text, body, receiver, path in con.execute(
            "SELECT MessageKey, SendDate, Title, MessageText, MessageBody, ReceiverKey, FilePath FROM tbl_send "
            f"WHERE SendDate >= ? AND {alive} ORDER BY SendDate", (cutoff,))
    ]
    con.close()
    return requests, replies


def build_tasks(source_db: Path, days=60):
    """화면에 보여 줄 할 일 목록. 근거가 된 내 답을 함께 담는다."""
    requests, replies = read_exchange(source_db, days)
    by_receiver, by_key = {}, {}
    for reply in replies:
        by_key[reply.key] = reply
        for key in reply.receiver_keys:
            by_receiver.setdefault(key, []).append(reply)
    tasks = []
    for request in requests:
        message = request.message
        ids = task_ids(message)
        if not ids:
            continue
        result = assess(request, by_receiver.get(request.sender_key, []))
        dated = _dated(message)
        reply = by_key.get(result["sent_key"])
        lines = [line for line, _ in request_lines(message)]
        tasks.append({
            "source_key": message.source_key,
            "candidate_ids": ids,
            "message_date": message.message_date,
            "person": message.person,
            "title": lines[0][:140] if lines else (dated or [{"title": compact(message.title)}])[0]["title"],
            "key_lines": [line[:200] for line in lines[:3]],
            "text": own_text(message)[:6000],
            "files": list(request.files),
            "dates": [{"date": item["date"], "time": item["time"]} for item in dated],
            "auto_status": result["status"],
            "reason": result["reason"],
            "evidence": result["evidence"],
            "reply": {
                "sent_key": reply.key,
                "date": reply.date,
                "text": own_text(Message("tbl_send", reply.key, "", reply.date, "", "", reply.body))[:2000],
                "files": list(reply.files),
            } if reply else None,
        })
    return tasks


def assess_from_database(source_db: Path, days=60):
    return [
        {"source_key": task["source_key"], "candidate_ids": task["candidate_ids"], "status": task["auto_status"],
         "reason": task["reason"], "evidence": task["evidence"]}
        for task in build_tasks(source_db, days)
    ]
