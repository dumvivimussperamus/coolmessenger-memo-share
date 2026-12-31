import base64
import unittest
import zlib
from datetime import datetime

from coolmemo_app.extractor import Message, build_ics, extract_candidates, extract_undated, message_text, strip_quoted_history


class ExtractorTests(unittest.TestCase):
    def message(self, body, title="연수 안내"):
        return Message("tbl_recv", 10, "받은 메모", "2026/10/14 09:20:00 (수)", title, "유향기", body)

    def test_extracts_korean_date_time_and_place(self):
        items = extract_candidates(self.message("10월 23일(금) 16:30 국어과 협의회\n장소: 회의실"))
        self.assertEqual(1, len(items))
        self.assertEqual("2026-10-23", items[0]["date"])
        self.assertEqual("16:30", items[0]["time"])
        self.assertEqual("회의실", items[0]["location"])

    def test_extracts_deadline_as_all_day(self):
        items = extract_candidates(self.message("11/2까지 보고서를 제출해 주세요."))
        self.assertEqual("2026-11-02", items[0]["date"])
        self.assertTrue(items[0]["all_day"])

    def test_quoted_history_is_not_duplicated(self):
        body = "확인했습니다.\n홍길동(123)님이 보낸글 >>2026/09/15 19:06:03 (화)\n9/20까지 신청"
        self.assertEqual([], extract_candidates(self.message(body, title="확인했습니다")))

    def test_list_number_is_not_read_as_date(self):
        body = "3. 9/23(수)까지 보고서 제출\n4. 9/24(목) 회의"
        items = extract_candidates(self.message(body))
        self.assertEqual(["2026-09-23", "2026-09-24"], [item["date"] for item in items])

    def test_class_number_is_not_read_as_date(self):
        body = "10월 26일(3-9 홍길동)과 11월 2일(3-9) 감독 변경 신청"
        items = extract_candidates(self.message(body))
        self.assertEqual(["2026-10-26", "2026-11-02"], [item["date"] for item in items])

    # 아래 문장은 모두 지어낸 것이다. 기준 시각은 2026-10-14(수) 09:20.
    QUOTE = "\n가나다(123)님이 보낸글 >>2026/09/15 19:06:03 (화)\n9/20까지 신청\n라마바(9)님이 보낸글 >>2026/09/14 10:00:00 (월)\n이전 글"

    def pairs(self, body, title="", sent="2026/10/14 09:20:00 (수)"):
        message = Message("tbl_recv", 10, "받은 메모", sent, title, "가나다", body)
        return [(item["date"], item["time"]) for item in extract_candidates(message)]

    def undated(self, body, title="", table="tbl_recv"):
        item = extract_undated(Message(table, 10, "메모", "2026/10/14 09:20:00 (수)", title, "가나다", body))
        return item and item["kind"]

    def test_reply_keeps_new_text_and_drops_quote(self):
        self.assertEqual("새 글 첫 줄\n둘째 줄", strip_quoted_history("새 글 첫 줄\n둘째 줄" + self.QUOTE))
        self.assertEqual("넵 확인", strip_quoted_history("넵 확인 " + self.QUOTE.strip()))
        self.assertEqual("", strip_quoted_history(self.QUOTE))
        self.assertEqual([("2026-10-20", "")], self.pairs("물품 목록을 10/20까지 제출해 주세요." + self.QUOTE))

    def test_truncated_quote_in_title_is_ignored(self):
        self.assertEqual([], self.pairs("넵" + self.QUOTE, title="넵 가나다(123)님이 보낸글 >>2026/10/1"))

    def test_relative_days(self):
        cases = {
            "예산 품의를 오늘 중으로 올려 주세요.": ("2026-10-14", ""),
            "오늘 오전 중으로 명단을 보내 주세요.": ("2026-10-14", "12:00"),
            "명단은 오전 중에 받을 수 있을까요?": ("2026-10-14", "12:00"),
            "금일 오후 3시까지 회신 바랍니다.": ("2026-10-14", "15:00"),
            "3시 30분까지 회신 바랍니다.": ("2026-10-14", "15:30"),
            "내일까지 서류를 제출해 주세요.": ("2026-10-15", ""),
            "모레까지 서류를 제출해 주세요.": ("2026-10-16", ""),
            "내일 10시 협의회가 있습니다.": ("2026-10-15", "10:00"),
            "퇴근 전까지 알려 주세요.": ("2026-10-14", ""),
        }
        for body, expected in cases.items():
            with self.subTest(body):
                self.assertEqual([expected], self.pairs(body))

    def test_implicit_time_already_past_moves_to_next_workday(self):
        self.assertEqual(
            [("2026-10-19", "12:00")],
            self.pairs("명단을 오전 중에 받을 수 있을까요?", sent="2026/10/16 17:40:00 (금)"),
        )

    def test_weekdays_and_period_ends(self):
        cases = {
            "금요일까지 제출해 주세요.": "2026-10-16",
            "이번 주 금요일까지 제출해 주세요.": "2026-10-16",
            "다음 주 월요일까지 제출해 주세요.": "2026-10-19",
            "월요일까지 제출해 주세요.": "2026-10-19",
            "이번 주까지 제출해 주세요.": "2026-10-16",
            "다음주 중으로 제출해 주세요.": "2026-10-23",
            "이달 말까지 제출해 주세요.": "2026-10-31",
            "12월 말까지 제출해 주세요.": "2026-12-31",
            "20일까지 제출해 주세요.": "2026-10-20",
            "5일까지 제출해 주세요.": "2026-11-05",
        }
        for body, expected in cases.items():
            with self.subTest(body):
                self.assertEqual([(expected, "")], self.pairs(body))

    def test_relative_word_without_schedule_is_ignored(self):
        for body in ("오늘도 수고 많으셨습니다.", "매주 수요일 3교시 수업입니다.", "내일 뵙겠습니다."):
            with self.subTest(body):
                self.assertEqual([], self.pairs(body))

    def test_relative_word_next_to_date_is_not_duplicated(self):
        self.assertEqual([("2026-10-15", "")], self.pairs("내일(10/15)까지 제출해 주세요."))
        self.assertEqual([("2026-10-15", "")], self.pairs("내일(목, 10/15)까지 제출해 주세요."))
        self.assertEqual([("2026-10-15", "")], self.pairs("10/15(목요일)까지 제출해 주세요."))

    def test_year_month_is_not_read_as_date(self):
        self.assertEqual([], self.pairs("2027.1월 2026.12월 수당 신청 13시간"))
        self.assertEqual([("2026-12-30", "")], self.pairs("2027.1월 2026.12.30.(수)까지 신청"))
        self.assertEqual([], self.pairs("10월 3주차 업무 보고, 10월 20명 교육"))

    def test_direct_deadline_needs_no_keyword(self):
        self.assertEqual([("2026-10-14", "")], self.pairs("꼭 금일(10/14) 중으로 실행해 주세요."))
        self.assertEqual([("2026-10-21", "")], self.pairs("다음주(21일)까지 말씀해 주세요."))

    def test_date_formats(self):
        for body in ("10.16.(금)까지 제출", "10. 16.(금)까지 제출", "'26.10.16.까지 제출", "26. 10. 16.까지 제출", "2026. 10. 16.(금)까지 제출"):
            with self.subTest(body):
                self.assertEqual([("2026-10-16", "")], self.pairs(body))

    def test_deadline_time(self):
        cases = {
            "10/16(금) 16시 30분까지 제출": "16:30",
            "10/16(금) 9시 반까지 제출": "09:30",
            "10/16(금) 오전까지 제출": "12:00",
            "10/16(금) 9:00~16:30까지 제출": "16:30",
            "10/16(금) 18-20시 설명회": "18:00",
            "10/16(금) 13시간 연수": "",
            "10/16(금)까지 제출, 회의는 14시": "",
            "일시: 10/16(금)\n시간: 15:00 협의회": "15:00",
        }
        for body, expected in cases.items():
            with self.subTest(body):
                self.assertEqual([("2026-10-16", expected)], self.pairs(body))

    def test_today_deadline_after_dated_notice(self):
        body = "오늘(10월 14일 수요일)부터 평가를 시작합니다.\n오늘 11시 30분까지 보고서를 제출해 주세요."
        self.assertEqual([("2026-10-14", "11:30")], self.pairs(body))

    def test_condition_dates_are_excluded(self):
        for body in (
            "수당 산출 기준일: 2026.10.20.(화) 보고",
            "10/20(화) 기준으로 교육 시간 집계",
            "10월 20일 마감 이후 등록 가능",
            "10/20(화)부터 신청 가능",
            "2026.10.1. ~ 2026.10.31.까지 근무일수 산출 평가",
            "가나과-1234(2026. 10. 20.) 관련 교육",
            "지난 10/2 회의 자료입니다.",
            "10/2에 물품을 샀고 작성했습니다.",
            "교원 2/3 이상이 신청",
            "쟁점 3. 1번 문항 평가",
            "10/31까지의 근무 상황 입력",
        ):
            with self.subTest(body):
                self.assertEqual([], self.pairs(body))

    def test_period_uses_end_date(self):
        for body in (
            "신청 기간: 10/15(목) ~ 10/20(화)", "신청 기간: 10. 15.(목)~10. 20.(화)", "10월 15일부터 10월 20일까지 신청",
            "신청 기간: 10/15~20일", "신청 기간\n2026. 10. 15.(목)\n~2026. 10. 20.(화)", "신청: 2026.10.15.(목)~20.(화)",
        ):
            with self.subTest(body):
                self.assertEqual([("2026-10-20", "")], self.pairs(body))
        item = extract_candidates(self.message("신청 기간: 10/15(목) ~ 10/20(화)"))[0]
        self.assertEqual("2026-10-15", item["period_start"])

    def test_week_header_is_ignored(self):
        self.assertEqual([("2026-10-21", "")], self.pairs("10월 4주(10/19~10/23) 행사 안내\n1. 10/21(수)\n- 교직원 연수"))

    def test_undated_request_and_question(self):
        self.assertEqual("request", self.undated("시간 되실 때 파일을 보내 주시면 감사하겠습니다."))
        self.assertEqual("question", self.undated("교실 의자를 옮겨도 될까요?"))
        self.assertEqual("question", self.undated("의자를 옮겨도 될까요?" + self.QUOTE))
        self.assertEqual("question", self.undated("수업을 바꿔도 될런지요?"))
        self.assertEqual("question", self.undated("이 점수로 괜찮을까요,,,"))

    def test_undated_ignores_courtesy_dated_and_sent(self):
        self.assertIsNone(self.undated("업무에 참고 부탁드립니다. 감사합니다."))
        self.assertIsNone(self.undated("안녕하신가요? 네 알겠습니다."))
        self.assertIsNone(self.undated("궁금한 점은 언제든지 연락 주세요."))
        self.assertIsNone(self.undated("행복한 하루 보내시기 바랍니다."))
        self.assertIsNone(self.undated("확인했습니다." + self.QUOTE))
        self.assertIsNone(self.undated("10/20까지 제출 부탁드립니다."))
        self.assertIsNone(self.undated("의자를 옮겨도 될까요?", table="tbl_send"))

    def test_existing_candidate_ids_are_kept(self):
        body = "기준일: 10/19 보고\n10/20까지 제출\n내일까지 회신"
        ids = [item["id"] for item in extract_candidates(self.message(body))]
        self.assertEqual(["tbl_recv:10:2", "tbl_recv:10:2026-10-15-all-day"], ids)

    def test_far_past_date_is_not_moved_to_next_year(self):
        sent = "2026/12/10 11:00:00 (목)"
        self.assertEqual([], self.pairs("학업성적 위원회 결정에 따라(3.25.) 보관 기간을 정함", sent=sent))
        self.assertEqual([("2027-01-28", "")], self.pairs("1월 28일까지 입력", sent=sent))
        self.assertEqual([("2027-02-05", "")], self.pairs("2/5 연수", sent=sent))
        self.assertEqual([("2027-03-25", "")], self.pairs("3/25까지 제출", sent=sent))

    def test_meeting_end_is_not_a_start_or_deadline(self):
        def times(body):
            message = Message("tbl_recv", 10, "", "2026/10/14 09:20:00 (수)", "", "", body)
            return [(item["time"], item["end_time"]) for item in extract_candidates(message)]
        self.assertEqual([("", "15:00")], times("오늘 회의는 3시까지 합니다."))
        self.assertEqual([("14:00", "16:00")], times("10/16(금) 14:00~16:00까지 연수"))
        self.assertEqual([], times("3시까지 회의합니다."))
        self.assertEqual([("15:00", "")], times("오늘 3시까지 회의 자료를 제출해 주세요."))
        self.assertEqual([("15:00", "")], times("오늘 3시 회의가 있습니다."))

    def test_compressed_body_is_readable(self):
        packed = "{COMP}" + base64.b64encode(zlib.compress("<P>첫 줄</P><B>둘째 &amp; 줄</B>".encode("utf-16-le"))).decode()
        self.assertEqual("첫 줄\n둘째 & 줄", message_text(" \r\n", packed))
        self.assertEqual("글", message_text("글", packed))
        self.assertEqual("", message_text("", "{COMP}깨짐"))
        self.assertEqual("", message_text("", "<img src='a.png'>"))

    def test_ics_contains_timezone_event(self):
        content = build_ics([{
            "uid": "test@local", "title": "협의회", "date": "2026-10-23", "time": "16:30",
            "end_time": "17:30", "all_day": False, "location": "회의실", "description": "담당자: 홍길동",
        }])
        self.assertIn("DTSTART;TZID=Asia/Seoul:20261023T163000", content)
        self.assertIn("LOCATION:회의실", content)


if __name__ == "__main__":
    unittest.main()
