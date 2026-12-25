"""Ответ @SpamBot приходит на языке аккаунта: чистый номер не должен стать «спамблоком»."""
import unittest

from channels.health import classify


class SpamBotClassify(unittest.TestCase):
    def check(self, status, *texts):
        for t in texts:
            with self.subTest(t):
                self.assertEqual(classify(t)[0], status)

    def test_clean(self):
        self.check("ok",
                   "Good news, no limits are currently applied to your account. You’re free as a bird!",
                   "Ваш аккаунт свободен от каких-либо ограничений.",
                   "Sizga xushxabarimiz bor! Hozirda hisobingizda hech qanday cheklov yoʻq",
                   "Buenas noticias, no existen limitaciones aplicadas a tu cuenta actualmente. "
                   "¡Eres libre como un pájaro!",
                   "Kabar baik, akun Anda tidak dibatasi. Anda bebas, sebebas burung yang terbang lepas.")

    def test_limited(self):
        self.check("limited",
                   "I’m afraid some Telegram users found your messages annoying. "
                   "Your account is now limited until 5 Jan 2027, 10:00 UTC.",
                   "К сожалению, ваш аккаунт сейчас ограничен.",
                   "Tu cuenta está limitada.", "Akun Anda saat ini dibatasi.")

    def test_unfamiliar_language_is_not_a_block(self):
        self.check("unknown", "Gute Nachrichten, dein Konto ist frei.", "")


if __name__ == "__main__":
    unittest.main()
