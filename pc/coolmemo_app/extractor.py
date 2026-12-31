import base64
import html
import re
import sqlite3
import zlib
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .config import open_source_db


KEYWORDS = (
    "까지", "마감", "제출", "신청", "회신", "보고", "회의", "협의회", "연수",
    "행사", "설명회", "평가", "출장", "수업", "위원회", "점검", "교육", "공람",
    "기한", "품의", "상신", "입력", "작성", "반납", "접수", "등록", "설문", "특강",
    "지도", "임장",
)

# 예전 버전이 쓰던 정규식. 후보 id의 순번("제외" 기록의 키)을 그대로 유지하는 데만 쓴다.
LEGACY_FULL_DATE_RE = re.compile(
    r"(?P<year>20\d{2})\s*[./년-]\s*(?P<month>1[0-2]|0?\d)\s*[./월-]\s*"
    r"(?P<day>3[01]|[12]\d|0?\d)\s*(?:일)?"
)
LEGACY_SHORT_DATE_RE = re.compile(
    r"(?<![\d./-])(?P<month>1[0-2]|0?[1-9])\s*(?:[./]|월\s*)\s*"
    r"(?P<day>3[01]|[12]\d|0?[1-9])\s*(?:일)?(?![\d./-])"
)

# 숫자 뒤에 오면 날짜가 아니라 수량·차례인 말 (12월 3주차, 2.5시간, 1/2학년 …)
_NOT_DAY = r"(?![ \t]*(?:주(?!말)|명|시간|개|건|회|차|학년|학기|반|교시|월|부|원|배|%|점|번|이상|이하|정도))"
_DAY = r"(?P<day>3[01]|[12]\d|0?[1-9])(?!\d)"
FULL_DATE_RE = re.compile(
    r"(?<!\d)(?:(?:20|['‘’`])(?P<year>\d{2})|(?<![./-])(?P<year2>2[4-9]|3\d)(?=[ \t]*\.))[ \t]*[./년-][ \t]*(?P<month>1[0-2]|0?[1-9])[ \t]*[./월-][ \t]*"
    + _DAY + _NOT_DAY + r"[ \t]*(?:일(?!\s*간))?"
)
SHORT_DATE_RE = re.compile(
    r"(?<![\d./-])(?P<month>1[0-2]|0?[1-9])[ \t]*(?:[./]|월)[ \t]*"
    + _DAY + r"(?![./-]\d)" + _NOT_DAY + r"[ \t]*(?:일(?!\s*간))?"
)
_WEEKDAY_NOTE = r"(?:[ \t.]*\([^)\n]{0,12}\))?"
DAY_ONLY_RE = re.compile(
    r"(?<![\d./월-])(?<!월 )(?P<day>3[01]|[12]\d|0?[1-9])일"
    r"(?=[ \t]*(?:\([월화수목금토일](?:요일)?\)|[월화수목금토일]요일|\)?[ \t]*까지))"
)
RANGE_LINK_RE = re.compile(
    r"^[ \t.]*(?:\([^)\n]{0,12}\))?[ \t]*(?:\d{1,2}:\d{2}|\d{1,2}시)?[ \t]*\n?[ \t]*(?:~|∼|～|〜|–|-(?!-)|부터)[ \t]*"
)
BARE_END_RE = re.compile(r"(?P<day>3[01]|[12]\d|0?[1-9])(?:일|(?=[ \t.]*\([월화수목금토일]\)))")

TIME_RE = re.compile(
    r"(?:(?P<ampm>오전|오후|낮|밤)[ \t]*)?(?<![\d:/.])(?P<hour>[01]?\d|2[0-3])[ \t]*"
    r"(?::[ \t]*(?P<minute>[0-5]\d)(?!\d)|시(?!간)(?:[ \t]*(?P<minute2>[0-5]?\d)[ \t]*분|[ \t]*(?P<half>반))?)"
)
DAYPART_RE = re.compile(r"(?:오전[ \t]*(?:중|까지|내로|안으로)|정오)")

MEETING_RE = re.compile(r"회의(?!록|실)|협의회|연수|행사|수업|출장|교육|공연|리허설|자리를|부재")
DEADLINE_ACTION_RE = re.compile(
    r"제출|회신|상신|입력|작성|보내|신청|등록|응답|참여|완료|접수|반납|수합|취합|답|알려|말씀|연락|결재|부탁|주세요|주십|바랍|자료|서류|파일|명단"
)

_WEEKDAYS = "월화수목금토일"
_DUE = r"(?:까지|중(?:으로|에|으)?(?![가-힣])|내로|이내|안으로|안에|마감)"
RELATIVE_RE = re.compile(
    r"(?P<day>오늘|금일|내일모레|내일|명일|모레)"
    r"|(?<!매주 )(?<!매주)(?:(?P<week>이번[ \t]*주|금주|다음[ \t]*주|차주|내주)[ \t]*)?(?P<weekday>[월화수목금토일])요일"
    r"|(?P<weekend>이번[ \t]*주|금주|다음[ \t]*주|차주|내주)(?=[ \t]*(?:내|안|중)?[ \t]*" + _DUE + r")"
    r"|(?:(?P<endmonth>1[0-2]|0?[1-9])월|(?P<thismonth>이번[ \t]*달|이달|월))[ \t]*말(?:일)?(?=[ \t]*까지)"
)
# 상대 날짜는 뒤에 마감·시각·모임이 붙을 때만 일정으로 본다 ("오늘도 수고하셨습니다" 제외)
RELATIVE_ACTION_RE = re.compile(
    _DUE + r"|\d{1,2}[ \t]*(?:시(?!간)|교시|:\d{2})|회의(?!록)|협의회|연수|위원회|설명회|행사|출장|특강"
)
# 날짜 말이 없는 "오전 중", "3시까지"
IMPLICIT_TODAY_RE = re.compile(
    r"오전[ \t]*(?:중(?![가-힣])|중으로|중에|까지)|오후[ \t]*(?:중(?![가-힣])|중으로|중에)|퇴근[ \t]*(?:시간[ \t]*)?전(?:까지|에)"
    r"|(?<![~∼～:\d-])(?<![~∼～-] )(?:(?:오전|오후)[ \t]*)?(?<![\d:])\d{1,2}(?::\d{2}|시(?:[ \t]*(?:\d{1,2}분|반))?)[ \t]*까지"
)

# 할 일이 아닌 조건·기준 날짜
CONDITION_BEFORE_RE = re.compile(r"지난[ \t]*\(?$|(?:기준(?:일자?)?|현재)[ \t]*(?:은|는|이|가)?[ \t]*[:：]?[ \t]*\(?$|-[ \t]?\d+[ \t]*\([ \t]*$")
CONDITION_AFTER_RE = re.compile(
    r"^[ \t.]*(?:\([^)\n]{0,12}\))?[ \t]*(?:"
    r"(?:일?자)?[ \t]*(?:기준|현재)|일?자로"
    r"|(?:(?!까지)[^\n.,~\d(]){0,12}?(?:이후|부터))"
)
CALCULATION_RE = re.compile(r"^[^\n]{0,30}산출|^[ \t.]*(?:\([^)\n]{0,12}\))?[ \t]*까지(?:의|[ \t]*실시한)")
# 이미 지난 날짜는 마감·모임 표현이 바로 붙은 것만 남긴다 ("9/17에 사용했고" 제외)
PAST_KEEP_RE = re.compile(r"까지|마감|회의(?!록)|협의회")
# 날짜에 바로 붙은 마감 표현. 주변에 업무 단어가 없어도 할 일로 본다.
DIRECT_DUE_RE = re.compile(r"^[ \t.]*(?:\([^)\n]{0,12}\)|\))?[^\n\d]{0,4}?(?:까지|중으로|내로)")
WEEK_HEADER_RE = re.compile(r"\d[ \t]*주[ \t]*차?[ \t]*\([ \t]*$")

URL_RE = re.compile(r"https?://\S+")
COURTESY_RE = re.compile(
    r"(?:참고|양해|이해|유의|주의|유념|숙지|관심|협조|잘)[ \t]*(?:를|을|해|하여|하시기|하시어)?[ \t]*(?:많은[ \t]*)?"
    r"(?:주시기|주시면|주십사)?[ \t]*(?:부탁[^\s.!?~^]*|바랍니다|바라[^\s.!?~^]*|주세요|주십시오|감사[^\s.!?~^]*)"
    r"|(?:행복|건강|즐거운|따뜻한|편안한|좋은|평안)[^\n.!?]{0,25}(?:바랍니다|바라[^\s.!?]*|되세요|보내세요|주세요)"
)
REQUEST_RE = re.compile(
    r"부탁|바랍니다|바라며|주세요|주십시오|주시면|주시기|주실[ \t]*(?:수|분)|주셔야|주셨으면|주시길|요청(?:드립|합)|회신|"
    r"하셔야|해야[ \t]*(?:합니다|해요|돼요|됩니다)"
)
QUESTION_RE = re.compile(
    r"(?:까요|나요|가요|[은는인한]지요|[될할런을]지요|습니까|입니까|되죠)[ \t]*(?:[?？!~.,:^ㅠㅜㅎㅋ;\s]|$)|[가-힣][ \t]*[?？]"
)
# 늘 붙는 안내 문구. 이런 줄은 부탁으로 보지 않는다.
BOILERPLATE_RE = re.compile(r"언제든|맛있게|궁금한|문의[^\n]{0,15}(?:연락|주시|주세요|바랍)|활용[^\n]{0,8}(?:바랍|바라|주시기)")
GREETING_RE = re.compile(r"안녕|바쁘|잘[ \t]*(?:지내|보내)|건강하|식사[^\n]{0,6}하셨")
PLACE_RE = re.compile(r"(?:장소|회의실|교육장)\s*[:：]?\s*([^\n,;]{2,60})")
ASSIGNEE_RE = re.compile(r"(?:담당자?|담당)\s*[:：]?\s*([^\n,;]{2,30})")
# "이름(123)님이 보낸글 >>2026/01/02 …" 줄부터 끝까지가 이전 쪽지다. 그 앞은 새로 쓴 글이다.
QUOTE_RE = re.compile(
    r"[^\s>]{1,30}[ \t]*(?:\([^)\n]{0,20}\)+)?[ \t]*(?:님이 보낸글|님의 보낸 메시지 전달)\s*>>\s*"
    r"20\d{2}[/-]\d{2}[/-]\d{2}"
)
# 제목은 앞 30자쯤에서 잘려 인용 표시가 일부만 남는다.
TITLE_QUOTE_RE = re.compile(r"[^\s>]{1,30}[ \t]*(?:\([^)\n]{0,20}\)+)?[ \t]*님(?:이 보낸|의 보낸).*$", re.DOTALL)


@dataclass(frozen=True)
class Message:
    source_table: str
    source_key: int
    direction: str
    message_date: str
    title: str
    person: str
    body: str


def compact(value):
    value = html.unescape(str(value or "")).replace("\x00", " ")
    value = re.sub(r"[ \t]+", " ", value)
    value = re.sub(r"\s*\n\s*", "\n", value)
    return value.strip()


def message_text(text, body):
    """글자 본문. 비어 있으면 서식 본문에서 글만 꺼낸다({COMP}는 압축된 HTML)."""
    plain = compact(text)
    if plain:
        return plain
    body = str(body or "")
    if body.startswith("{COMP}"):
        try:
            body = zlib.decompress(base64.b64decode(body[6:])).decode("utf-16-le", "ignore")
        except (ValueError, zlib.error):
            return ""
    body = re.sub(r"(?is)<(style|script)\b.*?</\1>", " ", body)
    return compact(re.sub(r"<[^>]+>", "", re.sub(r"(?i)<br\s*/?>|</(?:p|div)>", "\n", body)))


def strip_quoted_history(value):
    text = compact(value)
    match = QUOTE_RE.search(text)
    return text[: match.start()].strip() if match else text


def own_text(message):
    """인용된 이전 쪽지를 뺀, 이 쪽지에서 새로 쓴 제목과 본문."""
    title = TITLE_QUOTE_RE.sub("", compact(message.title)).strip()
    return compact("\n".join(part for part in (title, strip_quoted_history(message.body)) if part))


def parse_message_date(value):
    match = re.match(r"(20\d{2})/(\d{2})/(\d{2})\s+(\d{2}):(\d{2})", value or "")
    if not match:
        return datetime.now()
    return datetime(*map(int, match.groups()))


def _safe_date(year, month, day):
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _resolve_short_date(month, day, reference, due=False):
    """연도 없는 날짜. 이듬해로 넘기는 것은 같은 학년도(1~2월)이거나 가깝거나 마감 표현이 붙은 때뿐이다."""
    this_year = _safe_date(reference.year, month, day)
    following = _safe_date(reference.year + 1, month, day)
    if this_year and following and this_year < reference.date() and not due:
        if month > 2 and (following - reference.date()).days > 60:
            return this_year
    candidates = []
    for year in (reference.year - 1, reference.year, reference.year + 1):
        parsed = _safe_date(year, month, day)
        if parsed:
            distance = abs((parsed - reference.date()).days)
            future_penalty = 0 if parsed >= reference.date() else 30
            candidates.append((distance + future_penalty, parsed))
    return min(candidates, key=lambda item: item[0])[1] if candidates else None


def _clock(match):
    hour = int(match.group("hour"))
    minute = int(match.group("minute") or match.group("minute2") or (30 if match.group("half") else 0))
    ampm = match.group("ampm")
    if ampm in ("오후", "밤") and hour < 12:
        hour += 12
    elif ampm == "오전" and hour == 12:
        hour = 0
    elif ampm in (None, "낮") and 1 <= hour <= 6:
        hour += 12  # 학교 업무 쪽지의 "3시까지"는 오후로 본다.
    return f"{hour:02d}:{minute:02d}"


def _parse_time(fragment):
    match = TIME_RE.search(fragment)
    part = DAYPART_RE.search(fragment)
    if part and (not match or part.start() < match.start()):
        return "12:00"
    if not match:
        return None
    before = re.search(r"(?<!\d)(\d{1,2})[ \t]*[-~∼～][ \t]*$", fragment[: match.start()])
    if before and match.group("minute") is None and int(before.group(1)) < 24:
        return f"{int(before.group(1)):02d}:00"  # "18-20시"
    tail = re.match(r"[ \t]*[~∼～-][ \t]*", fragment[match.end():])
    if tail:
        end = TIME_RE.match(fragment, match.end() + tail.end())
        if end and re.match(r"[ \t]*까지", fragment[end.end():]):
            return _clock(end)  # "9:00~16:30까지"의 마감
    return _clock(match)


def _is_meeting_end(line, due_end):
    """"회의는 3시까지"의 3시는 마감이 아니라 끝나는 시각이다."""
    return bool(MEETING_RE.search(line)) and not DEADLINE_ACTION_RE.search(line[due_end:])


def _time_after(text, end, limit):
    """날짜 바로 뒤에서 그 날짜에 딸린 (시작·마감 시각, 모임이 끝나는 시각)을 찾는다. limit은 다음 날짜의 위치."""
    segment = text[end: min(limit, end + 60)]
    lines = segment.split("\n")
    line = lines[0]
    due = re.search(r"까지", line)
    if due and _is_meeting_end(line, due.end()):
        times = list(TIME_RE.finditer(line[: due.end()]))
        if times:
            return (_clock(times[-2]) if len(times) > 1 else None), _clock(times[-1])
    if due:
        return _parse_time(line[: due.end()]), None
    found = _parse_time(line)
    if found or len(lines) < 2:
        return found, None
    follow = lines[1]
    only_date = not re.search(r"[가-힣]{2,}", re.sub(r"\([^)]*\)", "", line))
    if only_date or re.match(r"[\s○●•·*\-\d.)]*(?:시간|시각|일시)", follow):
        return _parse_time(follow), None
    return None, None


def _context(text, start, end, radius=90):
    return text[max(0, start - radius): min(len(text), end + radius)]


def _mask_list_prefixes(text):
    return re.sub(r"(?m)^[ \t]*(?:1?\d|2[0-3])\.[ \t]+(?!\d{1,2}[ \t]*\.[ \t]*(?:\(|[^\d\s]|$))", lambda match: " " * len(match.group(0)), text)


def _event_title(message, context):
    title = TITLE_QUOTE_RE.sub("", compact(message.title)).strip()
    if title and not title.startswith(("감사", "넵", "네", "확인")):
        return title[:100]
    lines = [compact(line) for line in context.splitlines() if compact(line)]
    useful = [line for line in lines if not FULL_DATE_RE.fullmatch(line) and not SHORT_DATE_RE.fullmatch(line)]
    return (useful[0] if useful else "쿨메신저 일정")[:100]


def _find_value(regex, context):
    match = regex.search(context)
    return compact(match.group(1)) if match else ""


def _legacy_sequences(text, reference):
    """예전 버전이 매긴 후보 순번: {날짜 시작 위치: 순번}."""
    scan = re.sub(r"(?m)^\s*\d{1,2}\.\s+", lambda match: " " * len(match.group(0)), text)
    spans = [
        match.span() for match in LEGACY_FULL_DATE_RE.finditer(scan)
        if _safe_date(int(match["year"]), int(match["month"]), int(match["day"]))
    ]
    starts = [start for start, _ in spans]
    for match in LEGACY_SHORT_DATE_RE.finditer(scan):
        if not any(start <= match.start() < end for start, end in spans) and _resolve_short_date(
            int(match["month"]), int(match["day"]), reference
        ):
            starts.append(match.start())
    return {start: number for number, start in enumerate(sorted(starts), start=1)}


def _month_end(year, month):
    following = date(year + month // 12, month % 12 + 1, 1)
    return following - timedelta(days=1)


def _day_in_month(day, today):
    """월 없이 쓴 "17일(목)": 오늘 이후 처음 오는 그 날."""
    parsed = _safe_date(today.year, today.month, day)
    if parsed and parsed >= today:
        return parsed
    return _safe_date(today.year + today.month // 12, today.month % 12 + 1, day)


def _absolute_dates(text, reference):
    """(시작, 끝, 날짜, 기간 시작일) 목록. 기간은 끝나는 날 하나로 합치고 조건 날짜는 뺀다."""
    scan = _mask_list_prefixes(text)
    hits = []
    for match in FULL_DATE_RE.finditer(scan):
        parsed = _safe_date(2000 + int(match["year"] or match["year2"]), int(match["month"]), int(match["day"]))
        if parsed:
            hits.append((match.start(), match.end(), parsed))

    def free(match):
        return not any(start < match.end() and match.start() < end for start, end, _ in hits)

    for match in SHORT_DATE_RE.finditer(scan):
        due = bool(DIRECT_DUE_RE.match(scan[match.end(): match.end() + 20]))
        parsed = _resolve_short_date(int(match["month"]), int(match["day"]), reference, due) if free(match) else None
        if parsed:
            hits.append((match.start(), match.end(), parsed))
    for match in DAY_ONLY_RE.finditer(scan):
        parsed = _day_in_month(int(match["day"]), reference.date()) if free(match) else None
        if parsed:
            hits.append((match.start(), match.end(), parsed))
    hits.sort()

    results = []
    occupied = [(start, end) for start, end, _ in hits]
    index = 0
    while index < len(hits):
        start, end, value = hits[index]
        period_start = None
        origin = start
        while True:
            link = RANGE_LINK_RE.match(scan[end:])
            if not link:
                break
            target = end + link.end()
            if index + 1 < len(hits) and hits[index + 1][0] == target and hits[index + 1][2] >= value:
                index += 1
                period_start = period_start or value
                start, end, value = hits[index]
                continue
            bare = BARE_END_RE.match(scan, target)
            closing = _safe_date(value.year, value.month, int(bare["day"])) if bare else None
            if closing and closing < value:
                closing = _day_in_month(int(bare["day"]), value)
            if closing:
                period_start = period_start or value
                start, end, value = target, bare.end(), closing
                occupied.append((start, end))
            break
        index += 1
        line_start = scan.rfind("\n", 0, origin) + 1
        before = scan[max(line_start, origin - 20): origin]
        after = scan[end: end + 45]
        if (
            (value < reference.date() and not PAST_KEEP_RE.search(after[:20]))
            or CONDITION_BEFORE_RE.search(before)
            or CONDITION_AFTER_RE.match(after)
            or CALCULATION_RE.match(after)
            or (period_start and WEEK_HEADER_RE.search(before))
        ):
            continue
        results.append((start, end, value, period_start))
    return results, occupied


def _relative_dates(text, reference, occupied):
    today = reference.date()
    monday = today - timedelta(days=today.weekday())
    results = []
    used = list(occupied)
    for match in RELATIVE_RE.finditer(text):
        # "12/9(수요일)"처럼 날짜에 딸린 요일은 건너뛴다.
        if any(start - 1 <= match.start() <= end + 3 for start, end in occupied):
            continue
        tail = re.split(r"\n|(?<=[다요])[.!?~^]", text[match.end(): match.end() + 28])[0]
        next_date_at = min((s - match.end() for s, _ in occupied if s >= match.end()), default=len(text))
        if next_date_at <= 6:  # "내일(12/9)까지"는 뒤의 날짜가 맡는다.
            used.append(match.span())
            continue
        if re.match(r"[ \t]*(?:이후|부터)", tail):
            continue
        if match["day"]:
            if not RELATIVE_ACTION_RE.search(tail[: max(next_date_at, 0)]):
                continue
            offset = {"오늘": 0, "금일": 0, "내일": 1, "명일": 1}.get(match["day"], 2)
            value = today + timedelta(days=offset)
        elif match["weekday"]:
            if not RELATIVE_ACTION_RE.search(tail[: max(next_date_at, 0)]):
                continue
            number = _WEEKDAYS.index(match["weekday"])
            week = re.sub(r"\s", "", match["week"] or "")
            if week in ("이번주", "금주"):
                value = monday + timedelta(days=number)
            elif week:
                value = monday + timedelta(days=7 + number)
            else:
                value = today + timedelta(days=(number - today.weekday()) % 7)
        elif match["weekend"]:
            week = re.sub(r"\s", "", match["weekend"])
            value = monday + timedelta(days=4 if week in ("이번주", "금주") else 11)
        else:
            month = int(match["endmonth"] or today.month)
            value = _month_end(today.year + (month < today.month), month)
        used.append(match.span())
        if value >= today:
            results.append((match.start(), match.end(), value, None))

    for match in IMPLICIT_TODAY_RE.finditer(text):
        line_start = text.rfind("\n", 0, match.start()) + 1
        if any(line_start <= start and end <= match.end() + 12 for start, end in used):
            continue  # 같은 줄의 날짜에 딸린 시각
        previous = text[max(0, line_start - 25): line_start]
        if any(line_start - len(previous) <= start < line_start for start, _ in used):
            continue
        line_end = text.find("\n", match.end())
        line = text[line_start: line_end if line_end >= 0 else len(text)]
        if TIME_RE.search(match.group(0)) and _is_meeting_end(line, match.end() - line_start):
            continue  # 모임이 끝나는 시각일 뿐이다.
        due = _parse_time(match.group(0)) or "23:59"
        value = today
        if due <= reference.strftime("%H:%M"):  # 이미 지난 시각이면 다음 근무일
            value += timedelta(days=1)
            while value.weekday() >= 5:
                value += timedelta(days=1)
        results.append((match.start(), match.start(), value, None))
    return results


def extract_candidates(message):
    """날짜가 있는 후보. 날짜를 알 수 없는 부탁·질문은 extract_undated가 맡는다."""
    reference = parse_message_date(message.message_date)
    full_text = compact("\n".join(part for part in (message.title, message.body) if part))[:30000]
    text = own_text(message)
    absolute, occupied = _absolute_dates(text, reference)
    found = [
        item for item in absolute
        if any(keyword in _context(text, item[0], item[1]) for keyword in KEYWORDS)
        or DIRECT_DUE_RE.match(text[item[1]: item[1] + 20])
    ]
    found += _relative_dates(text, reference, occupied)
    found.sort(key=lambda item: item[:2])
    legacy = _legacy_sequences(text, reference)
    boundaries = sorted({start for start, _ in occupied} | {item[0] for item in found})

    timed_dates = set()
    rows = []
    for start, end, event_date, period_start in found:
        limit = next((value for value in boundaries if value > max(start, end - 1)), len(text))
        event_time, finish = _time_after(text, end, limit)
        if event_time:
            timed_dates.add(event_date)
        rows.append((start, end, event_date, event_time, finish, period_start))

    candidates = []
    seen = set()
    for start, end, event_date, event_time, finish, period_start in rows:
        if event_time is None and event_date in timed_dates:
            continue  # 같은 날의 시각 있는 후보로 합친다.
        occurrence_key = f"{event_date.isoformat()}-{event_time or 'all-day'}"
        if occurrence_key in seen:
            continue
        seen.add(occurrence_key)
        context = _context(text, start, end)
        candidates.append(
            {
                "id": f"{message.source_table}:{message.source_key}:{legacy.get(start, occurrence_key)}",
                "source_table": message.source_table,
                "source_key": message.source_key,
                "occurrence_key": occurrence_key,
                "message_date": message.message_date,
                "direction": message.direction,
                "person": message.person,
                "title": _event_title(message, context),
                "date": event_date.isoformat(),
                "period_start": period_start.isoformat() if period_start else "",
                "time": event_time or "",
                "end_time": finish or "",
                "all_day": event_time is None,
                "location": _find_value(PLACE_RE, context),
                "assignee": _find_value(ASSIGNEE_RE, context) or compact(message.person),
                "context": compact(context)[:500],
                "full_text": full_text,
            }
        )
    return candidates


def extract_undated(message):
    """날짜를 알 수 없는 부탁·질문. 받은 쪽지만 본다. 없으면 None.

    캘린더·ICS·화면은 빈 날짜를 처리하지 못하므로 extract_candidates와 섞지 않는다.
    """
    if message.source_table != "tbl_recv" or extract_candidates(message):
        return None
    text = COURTESY_RE.sub(" ", URL_RE.sub(" ", own_text(message)))
    for kind, regex in (("request", REQUEST_RE), ("question", QUESTION_RE)):
        for line in text.splitlines():
            match = regex.search(line)
            if match and not BOILERPLATE_RE.search(line) and not (kind == "question" and GREETING_RE.search(line)):
                return {
                    "id": f"{message.source_table}:{message.source_key}:undated",
                    "source_table": message.source_table,
                    "source_key": message.source_key,
                    "message_date": message.message_date,
                    "direction": message.direction,
                    "person": message.person,
                    "title": _event_title(message, line),
                    "kind": kind,
                    "date": "",
                    "context": compact(line)[:500],
                }
    return None


def read_messages(source_db: Path, days=90):
    cutoff = (datetime.now() - timedelta(days=max(1, min(days, 365)))).strftime("%Y/%m/%d")
    con = open_source_db(source_db)
    con.row_factory = sqlite3.Row
    specs = (
        ("tbl_recv", "받은 메모", "ReceiveDate", "Sender"),
        ("tbl_send", "보낸 메모", "SendDate", "Receiver"),
    )
    messages = []
    for table, direction, date_col, person_col in specs:
        sql = f"""
            SELECT MessageKey, Title, {person_col} AS Person, {date_col} AS MessageDate,
                   MessageText, MessageBody
            FROM {table}
            WHERE {date_col} >= ? AND (DeletedDate IS NULL OR DeletedDate = '')
            ORDER BY {date_col} DESC, MessageKey DESC
        """
        for row in con.execute(sql, (cutoff,)):
            messages.append(
                Message(
                    source_table=table,
                    source_key=int(row["MessageKey"]),
                    direction=direction,
                    message_date=compact(row["MessageDate"]),
                    title=compact(row["Title"]),
                    person=compact(row["Person"]),
                    body=message_text(row["MessageText"], row["MessageBody"]),
                )
            )
    con.close()
    return messages


def extract_from_database(source_db: Path, days=90):
    candidates = []
    for message in read_messages(source_db, days=days):
        if message.source_table != "tbl_recv":
            continue  # 보낸 쪽지는 완료 판정(completion)에만 쓴다.
        candidates.extend(extract_candidates(message))
    candidates.sort(key=lambda item: (item["date"], item["time"], item["source_key"]))
    return candidates


def extract_undated_from_database(source_db: Path, days=90):
    items = [item for item in map(extract_undated, read_messages(source_db, days=days)) if item]
    items.sort(key=lambda item: item["message_date"], reverse=True)
    return items


def default_end_time(start_time):
    if not start_time:
        return ""
    hour, minute = map(int, start_time.split(":"))
    total = hour * 60 + minute + 60
    return f"{(total // 60) % 24:02d}:{total % 60:02d}"


def next_date(value):
    parsed = datetime.strptime(value, "%Y-%m-%d").date()
    return (parsed + timedelta(days=1)).isoformat()


def escape_ics(value):
    return str(value or "").replace("\\", "\\\\").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")


def build_ics(events):
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//CoolMemo Calendar//KO", "CALSCALE:GREGORIAN"]
    for event in events:
        lines.extend(["BEGIN:VEVENT", f"UID:{escape_ics(event['uid'])}", f"DTSTAMP:{now}"])
        if event.get("all_day"):
            lines.append(f"DTSTART;VALUE=DATE:{event['date'].replace('-', '')}")
            lines.append(f"DTEND;VALUE=DATE:{next_date(event['date']).replace('-', '')}")
        else:
            start = f"{event['date'].replace('-', '')}T{event['time'].replace(':', '')}00"
            end_time = event.get("end_time") or default_end_time(event["time"])
            end_date = event["date"]
            if end_time <= event["time"]:
                end_date = next_date(event["date"])
            end = f"{end_date.replace('-', '')}T{end_time.replace(':', '')}00"
            lines.append(f"DTSTART;TZID=Asia/Seoul:{start}")
            lines.append(f"DTEND;TZID=Asia/Seoul:{end}")
        lines.append(f"SUMMARY:{escape_ics(event.get('title'))}")
        if event.get("location"):
            lines.append(f"LOCATION:{escape_ics(event['location'])}")
        if event.get("description"):
            lines.append(f"DESCRIPTION:{escape_ics(event['description'])}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
