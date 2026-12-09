"""Offline: the @SpamBot appeal picks the right button, language and stops on a web form."""
import asyncio
import unittest
from unittest.mock import patch

from channels import appeal as ap


class Btn:
    def __init__(self, text, owner, url=None, kind="KeyboardButtonCallback"):
        self.text, self.url, self._owner = text, url, owner
        self.button = type(kind, (), {})()

    async def click(self):
        self._owner.clicked.append(self.text)
        self._owner.advance()


class Msg:
    def __init__(self, mid, text, buttons=None, out=False):
        self.id, self.message, self.out = mid, text, out
        self.buttons = buttons


class FakeBot:
    """Сценарий: список (текст, [кнопки]) — бот отвечает по шагу на каждое наше действие."""
    def __init__(self, script):
        self.script, self.step, self.msgs, self.sent, self.clicked = script, -1, [], [], []

    def advance(self):
        self.step += 1
        if self.step < len(self.script):
            text, labels = self.script[self.step]
            btns = [[Btn(l, self) if isinstance(l, str) else Btn(l[0], self, l[1], l[2])]
                    for l in labels] or None
            self.msgs.insert(0, Msg(100 + self.step, text, btns))

    async def send_message(self, _peer, text):
        self.sent.append(text)
        self.advance()

    async def get_messages(self, _peer, limit=4):
        return self.msgs[:limit]

    def action(self, *_a):
        class _Ctx:
            async def __aenter__(s): return s
            async def __aexit__(s, *e): return False
        return _Ctx()


def run(bot, answers=None):
    async def fast(*_a, **_k):
        return None
    with patch.object(ap, "_pause", fast), patch.object(ap.asyncio, "sleep", fast):
        return asyncio.run(ap.run_appeal(bot, lambda: "Здравствуйте, это ошибка", answers))


# Живой диалог @SpamBot 07.12.2026 (из appeal_log на сервере).
REAL = [
    ("Your account was blocked for violations of the Telegram Terms of Service based on user "
     "reports confirmed by our moderators.",
     ["Understood", "I won't do it again", "My account was hacked", "This is a mistake"]),
    ("If you think your account was blocked by mistake, you can submit a complaint. All complaints "
     "will be reviewed by the team's supervisor. Would you like to submit a complaint?", ["No", "Yes"]),
    ("Please write us more details about your case. Why do you think your account was blocked, "
     "what went wrong?", []),
    ("Please enter your full legal name.", []),
]


class AppealTest(unittest.TestCase):
    def test_pick_button_prefers_mistake_over_no(self):
        self.assertEqual(ap.pick_button(["No, never mind", "This is a mistake"]), 1)
        self.assertEqual(ap.pick_button(["Нет", "Да"]), 1)
        self.assertIsNone(ap.pick_button(["Cool, thanks"]))

    def test_language_follows_chat_then_country(self):
        self.assertEqual(ap.detect_lang(["Здравствуйте, мы проект из Крыма, удобно созвониться?"], "us"), "ru")
        self.assertEqual(ap.detect_lang(["Hello there, are you free for a call tomorrow?"], "co"), "en")
        self.assertEqual(ap.detect_lang([], "co"), "es")
        self.assertEqual(ap.detect_lang([], "us"), "en")

    def test_full_dialog_sends_text(self):
        bot = FakeBot([
            ("Your account is frozen.", ["This is a mistake", "Never mind"]),
            ("Please describe what happened in detail.", []),
            ("Thank you! Your appeal was submitted to moderators.", []),
        ])
        r = run(bot)
        self.assertEqual(r["status"], "sent")
        self.assertEqual(bot.clicked, ["This is a mistake"])
        self.assertEqual(bot.sent, ["/start", "Здравствуйте, это ошибка"])

    def test_real_dialog_stops_on_legal_name_without_answer(self):
        bot = FakeBot(REAL)
        r = run(bot)
        self.assertEqual(r["status"], "needs_human")
        self.assertIn("legal name", r["question"])
        self.assertEqual(bot.clicked, ["This is a mistake", "Yes"])

    def test_real_dialog_answers_name_and_waits_for_confirmation(self):
        bot = FakeBot(REAL + [("Thank you! Your complaint has been submitted.", [])])
        r = run(bot, {"name": "Ivan Petrov"})
        self.assertEqual(r["status"], "sent")
        self.assertEqual(bot.sent, ["/start", "Здравствуйте, это ошибка", "Ivan Petrov"])

    def test_texts_do_not_apologize(self):
        bad = ("извин", "прост", "sorry", "apolog", "disculp", "perdon", "desculp", "uzr",
               "больше не", "won't happen", "no se repite")
        for lang, pool in ap._FALLBACK.items():
            for t in pool:
                self.assertFalse(any(b in t.lower() for b in bad), t)

    def test_web_form_stops_for_human(self):
        bot = FakeBot([("Your account is frozen. Submit an appeal:",
                        [("Submit appeal", "https://telegram.org/appeal?x=1", "KeyboardButtonUrl")])])
        r = run(bot)
        self.assertEqual(r["status"], "needs_human")
        self.assertIn("telegram.org/appeal", r["link"])
        self.assertEqual(bot.sent, ["/start"])

    def test_no_limits(self):
        r = run(FakeBot([("Good news, no limits are currently applied to your account.", [])]))
        self.assertEqual(r["status"], "already_ok")

    def test_humanize_keeps_meaning_and_varies(self):
        import random
        base = ap._FALLBACK["ru"][1]
        outs = {ap._humanize(base, random.Random(i)) for i in range(30)}
        self.assertGreater(len(outs), 5)
        for o in outs:
            self.assertGreater(len(o), len(base) * 0.85)

    def test_female_forms(self):
        self.assertTrue(ap._is_female({"label": "Полина633"}))
        self.assertFalse(ap._is_female({"label": "Никита634"}))
        self.assertFalse(ap._is_female({"label": "Василий"}))
        self.assertIn("уверена ", ap._gender_ru("уверен что это ошибка", {"label": "Елена641"}))

    def test_every_main_language_has_ten(self):
        for lang in ("ru", "en", "es"):
            self.assertEqual(len(ap._FALLBACK[lang]), 10)

    def test_account_name_follows_language(self):
        self.assertEqual(ap.account_name({"tg_name": "Василий", "label": "x1"}, "ru"),
                         "Василий")
        self.assertEqual(ap.account_name({"label": "Василий5493"}, "es"), "Vasiliy")
        self.assertEqual(ap.account_name({"tg_name": "Kenji Beard"}, "ru"), "Kenji Beard")

    def test_account_email_unique_per_number(self):
        a = {"label": "\u0412\u0430\u0441\u0438\u043b\u0438\u04395493", "phone": "+19797585493"}
        b = {"tg_name": "Kenji Beard", "phone": "+15842005649"}
        self.assertEqual(ap.account_email(a, "example.ru"), "vasiliy.5493@example.ru")
        self.assertEqual(ap.account_email(b, "@Example.ru"), "kenji.beard.5649@example.ru")

    def test_real_dialog_through_email(self):
        bot = FakeBot(REAL + [("Please enter your contact email.", []),
                              ("Thank you! Your complaint has been submitted.", [])])
        r = run(bot, {"name": "Vasiliy", "email": "vasiliy.5493@example.ru"})
        self.assertEqual(r["status"], "sent")
        self.assertEqual(bot.sent[-2:], ["Vasiliy", "vasiliy.5493@example.ru"])

    def test_year_from_id(self):
        self.assertEqual(ap.year_from_id(500_000_000), 2019)
        self.assertEqual(ap.year_from_id(7_100_000_000), 2024)
        self.assertEqual(ap.year_from_id(8_300_000_000), 2026)

    def test_real_dialog_answers_year(self):
        bot = FakeBot(REAL + [("Please enter your contact email.", []),
                              ("Approximately, what year did you sign up for Telegram with this account?", []),
                              ("Thank you! Your complaint has been submitted.", [])])

        async def me():
            return type("Me", (), {"id": 7_100_000_000})()
        bot.get_me = me
        r = run(bot, {"name": "Vasiliy", "email": "v.1@example.ru", "_lang": "en"})
        self.assertEqual(r["status"], "sent")
        self.assertEqual(bot.sent[-1], "2024")

    def test_real_dialog_answers_how_discovered(self):
        bot = FakeBot(REAL + [("Please enter your contact email.", []),
                              ("Please provide a brief general description outlining how you discovered "
                               "Telegram and, if applicable, who invited you to join.", []),
                              ("Thank you! Your complaint has been submitted.", [])])
        r = run(bot, {"name": "Vasiliy", "email": "v.1@example.ru", "_lang": "en"})
        self.assertEqual(r["status"], "sent")
        self.assertIn("work", bot.sent[-1].lower())

    def test_open_question_answered_from_facts(self):
        bot = FakeBot(REAL + [("Please briefly describe your average daily use of Telegram.", []),
                              ("Thank you! Your complaint has been submitted.", [])])

        async def fast(*_a, **_k):
            return None
        with patch.object(ap, "_pause", fast), patch.object(ap.asyncio, "sleep", fast):
            r = asyncio.run(ap.run_appeal(bot, lambda: "text", {"name": "V"},
                                          lambda q: "I read work channels and chat with clients"))
        self.assertEqual(r["status"], "sent")
        self.assertEqual(bot.sent[-1], "I read work channels and chat with clients")

    def test_document_request_stops_for_human(self):
        self.assertIsNone(ap.open_answer("Please upload a photo of your ID document", "x", "en"))


if __name__ == "__main__":
    unittest.main()


class CaptchaTest(unittest.TestCase):
    # Живой диалог 09.12.2026: после анкеты — согласие [Confirm], затем «verify you are a human».
    TAIL = [
        ("By submitting this appeal, you hereby acknowledge and agree that all the information you "
         "provided is accurate and truthful. In the event of providing false information or other "
         "abuses of the appeals system, Telegram may suspend the review of appeals submitted by you.",
         ["Confirm"]),
        ("Please verify you are a human.", []),
    ]

    def test_confirm_then_captcha_stops_for_operator(self):
        bot = FakeBot(REAL + self.TAIL)
        r = run(bot, {"name": "Ivan Petrov"})
        self.assertEqual(r["status"], "captcha")
        self.assertEqual(bot.clicked, ["This is a mistake", "Yes", "Confirm"])

    def test_captcha_link_from_text_url_entity(self):
        ent = type("MessageEntityTextUrl", (), {"url": "https://telegram.org/captcha?scope=sbot_frozen&actor=x"})()
        m = Msg(1, "Please verify you are a human.")
        m.entities = [ent]
        self.assertIn("telegram.org/captcha", ap.captcha_link(m))
        self.assertIsNone(ap.captcha_link(Msg(2, "Please enter your full legal name.")))


class AfterCaptchaTest(unittest.TestCase):
    def test_done_button_pressed_then_confirmation_read(self):
        bot = FakeBot([("Please verify you are a human.", ["Done"]),
                       ("Thank you! Your appeal has been submitted to our moderators.", [])])
        bot.advance()

        async def fast(*_a, **_k):
            return None
        with patch.object(ap, "_pause", fast), patch.object(ap.asyncio, "sleep", fast):
            self.assertEqual(asyncio.run(ap.read_result(bot))["status"], "captcha")
            r = asyncio.run(ap.read_result(bot, press_done=True))
        self.assertEqual(bot.clicked, ["Done"])
        self.assertEqual(r["status"], "sent")


class FreshLinkTest(unittest.TestCase):
    def test_done_before_check_returns_new_captcha_link(self):
        ent = type("MessageEntityTextUrl", (), {"url": "https://telegram.org/captcha?scope=sbot_frozen&actor=new"})()
        bot = FakeBot([("Please verify you are a human.", ["Done"]),
                       ("Please verify you are a human.", ["Done"])])
        bot.advance()
        orig = bot.advance

        def adv():
            orig()
            bot.msgs[0].entities = [ent]
        bot.advance = adv

        async def fast(*_a, **_k):
            return None
        with patch.object(ap, "_pause", fast), patch.object(ap.asyncio, "sleep", fast):
            r = asyncio.run(ap.read_result(bot, press_done=True))
        self.assertEqual(r["status"], "captcha")
        self.assertTrue(r["fresh"])
        self.assertIn("actor=new", r["link"])
