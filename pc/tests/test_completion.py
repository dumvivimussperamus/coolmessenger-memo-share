import unittest

from coolmemo_app.completion import CONFIRM, DONE, OPEN, Request, assess, file_names, make_reply, member_keys, task_ids
from coolmemo_app.extractor import Message

# 모든 문장과 이름은 지어낸 것이다.
RECEIVED = "2026/10/14 09:20:00"
QUOTE = f"\n가나다(123)님이 보낸글 >>{RECEIVED} (수)\n원래 부탁"


def ask(body, files=()):
    message = Message("tbl_recv", 10, "받은 메모", f"{RECEIVED} (수)", "", "가나다", body)
    return Request(message, "1201", files)


def answer(body, file="", to="|1|1201|", when="2026/10/14 13:00:00 (수)", key=77):
    path = f"|1|10;10|C:\\폴더|{file}|50|" if file else ""
    return make_reply(key, when, to, "", body, path)


class CompletionTests(unittest.TestCase):
    LIST = "동아리 명단을 보내 주세요."

    def check(self, expected, request, *replies):
        result = assess(request, replies)
        self.assertEqual(expected, result["status"], result)
        return result

    def test_requested_file_is_done(self):
        result = self.check(DONE, ask(self.LIST), answer("명단 보내드립니다." + QUOTE, "동아리 명단.xlsx"))
        self.assertEqual((77, "requested_file_sent"), (result["sent_key"], result["reason"]))
        self.assertEqual("quoted", result["evidence"][0]["link"])

    def test_without_quote_is_never_done(self):
        result = self.check(CONFIRM, ask(self.LIST), answer("보내드립니다.", "동아리 명단.xlsx"))
        self.assertEqual("file_without_quote", result["reason"])
        self.check(CONFIRM, ask(self.LIST), answer("동아리 명단 보냈습니다."))

    def test_reply_to_later_reminder_needs_confirmation(self):
        reminder = "\n가나다(123)님이 보낸글 >>2026/10/15 08:00:00 (목)\n재촉"
        self.check(CONFIRM, ask(self.LIST), answer("보내드립니다." + reminder, "동아리 명단.xlsx", when="2026/10/15 09:00:00 (목)"))
        self.check(OPEN, ask(self.LIST), answer("네" + reminder, when="2026/10/15 09:00:00 (목)"))

    def test_reported_action_is_done(self):
        self.check(DONE, ask("협의록을 제출해 주세요."), answer("협의록 제출했습니다." + QUOTE))

    def test_answered_question_is_done(self):
        self.check(DONE, ask("의자를 옮겨도 될까요?"), answer("네 옮기셔도 됩니다." + QUOTE))

    def test_unclear_replies_need_confirmation(self):
        for body in ("네", "넵 알겠습니다~", "명단 보내겠습니다.", "내일 보내드릴게요.", "어느 명단인가요?",
                     "아직 못 했습니다.", "일부만 제출했습니다.", "자신이 없습니다.", "명단 제출 취소했습니다.", "지난번에 보내셨던 명단 말씀이시죠"):
            with self.subTest(body):
                self.check(CONFIRM, ask(self.LIST), answer(body + QUOTE))

    def test_file_with_doubt_is_not_done(self):
        for body in ("이 파일이 맞을까요?", "우선 1반만 보내드립니다.", "나머지는 내일 드리겠습니다."):
            with self.subTest(body):
                self.check(CONFIRM, ask(self.LIST), answer(body + QUOTE, "동아리 명단.xlsx"))

    def test_unrelated_file_is_not_done(self):
        self.check(CONFIRM, ask(self.LIST), answer("보내드립니다." + QUOTE, "급식 사진.png"))

    def test_other_action_is_not_done(self):
        self.check(CONFIRM, ask(self.LIST), answer("명단 확인했고 품의 올렸습니다." + QUOTE))

    def test_several_requests_are_not_done(self):
        request = ask("동아리 명단을 보내 주세요.\n활동 사진도 제출해 주세요.")
        self.check(CONFIRM, request, answer("보내드립니다." + QUOTE, "동아리 명단.xlsx"))

    def test_unrelated_messages_leave_it_open(self):
        request = ask(self.LIST)
        self.check(OPEN, request)
        self.check(OPEN, request, answer("명단 보냈습니다.", to="|1|9999|"))
        self.check(OPEN, request, answer("명단 보냈습니다.", when="2026/10/13 13:00:00 (화)"))
        self.check(OPEN, request, answer("명단 보냈습니다.", when="2026/11/20 13:00:00 (금)"))
        self.check(OPEN, request, answer("점심 맛있었어요."))
        self.check(OPEN, request, answer("명단 보냈습니다.\n가나다(123)님이 보낸글 >>2026/10/12 08:00:00 (월)\n다른 글"))

    def test_broadcast_is_not_a_reply(self):
        many = "|5|1201|1|2|3|4|"
        self.check(OPEN, ask(self.LIST), answer("동아리 명단 안내입니다.", "동아리 명단.xlsx", to=many))
        self.check(CONFIRM, ask(self.LIST), answer("보내드립니다." + QUOTE, "동아리 명단.xlsx", to=many))

    def test_negative_or_action_question_is_not_done(self):
        self.check(CONFIRM, ask("동아리 명단을 공유하지 말아 주세요."), answer("보내드립니다." + QUOTE, "동아리 명단.xlsx"))
        self.check(CONFIRM, ask("채점을 해 보시겠어요?"), answer("답안지만 있으면 됩니다." + QUOTE))

    def test_unquoted_acknowledgement(self):
        self.check(CONFIRM, ask(self.LIST), answer("네 알겠습니다."))
        self.check(OPEN, ask(self.LIST), answer("네 알겠습니다.", when="2026/10/16 13:00:00 (금)"))

    def test_message_soon_after_needs_confirmation(self):
        self.check(CONFIRM, ask(self.LIST), answer("수정했습니다!", when="2026/10/14 09:40:00 (수)"))
        self.check(OPEN, ask(self.LIST), answer("수정했습니다!", when="2026/10/14 13:40:00 (수)"))

    def test_evidence_keeps_every_related_reply(self):
        result = self.check(DONE, ask(self.LIST), answer("네" + QUOTE, key=1),
                            answer("보내드립니다." + QUOTE, "동아리 명단.xlsx", key=2))
        self.assertEqual([1, 2], [item["sent_key"] for item in result["evidence"]])
        self.assertEqual(2, result["sent_key"])

    def test_only_tasks_are_assessed(self):
        self.assertEqual(["tbl_recv:10:undated"], task_ids(ask(self.LIST).message))
        self.assertEqual([], task_ids(ask("10/20(화) 15:00 교직원 연수가 있습니다.").message))
        self.assertEqual([], task_ids(ask("네 감사합니다.").message))

    def test_field_parsing(self):
        self.assertEqual(("1201", "1305"), member_keys("|2|1201|1305|"))
        self.assertEqual(("가.hwp", "나.pdf"), file_names("|2|9;4;5|C:\\폴더|가.hwp|50|D:\\|나.pdf|51|"))
        self.assertEqual((), file_names(""))


if __name__ == "__main__":
    unittest.main()
