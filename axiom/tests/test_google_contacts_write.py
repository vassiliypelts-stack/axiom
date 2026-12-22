"""Запись в Google Контакты (режим «Нетворкинг»): без сети, на заглушках сессии."""
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from integrations import google_contacts_write as gcw  # noqa: E402


def resp(code=200, js=None, text=""):
    r = MagicMock()
    r.status_code, r.text = code, text
    r.json.return_value = js or {}
    return r


class WriteTests(unittest.TestCase):
    def test_tail_unifies_formats(self):
        self.assertEqual(gcw._tail("+7 (913) 787-60-67"), gcw._tail("89137876067"))

    def test_build_person(self):
        p = gcw.build_person("Иван Петров", "+79137876067", "заметка")
        self.assertEqual(p["names"][0], {"givenName": "Иван", "familyName": "Петров"})
        self.assertEqual(p["phoneNumbers"][0]["value"], "+79137876067")
        self.assertEqual(p["biographies"][0]["value"], "заметка")
        self.assertNotIn("biographies", gcw.build_person("Иван", "+79137876067"))

    def test_skipped_without_phone_or_name(self):
        self.assertEqual(gcw.create_contact("Иван", "abc")["status"], "skipped")
        self.assertEqual(gcw.create_contact("", "+79137876067")["status"], "skipped")

    def test_needs_auth(self):
        with patch.object(gcw, "authorized", return_value=False):
            self.assertEqual(gcw.create_contact("Иван", "+79137876067")["status"], "needs_auth")

    def test_created_and_exists(self):
        s = MagicMock()
        s.get.side_effect = [resp(), resp(js={"results": []})]
        s.post.return_value = resp(js={"resourceName": "people/c1"})
        with patch.object(gcw, "authorized", return_value=True), patch.object(gcw, "_session", return_value=s):
            self.assertEqual(gcw.create_contact("Иван", "89137876067"),
                             {"status": "created", "resource": "people/c1"})
        s2 = MagicMock()
        s2.get.side_effect = [resp(), resp(js={"results": [{"person": {
            "resourceName": "people/c9", "phoneNumbers": [{"value": "8 913 787-60-67"}]}}]})]
        with patch.object(gcw, "authorized", return_value=True), patch.object(gcw, "_session", return_value=s2):
            self.assertEqual(gcw.create_contact("Иван", "+79137876067"),
                             {"status": "exists", "resource": "people/c9"})
        s2.post.assert_not_called()

    def test_api_error_never_raises(self):
        s = MagicMock()
        s.get.side_effect = [resp(), resp(js={"results": []})]
        s.post.return_value = resp(403, text="People API disabled")
        with patch.object(gcw, "authorized", return_value=True), patch.object(gcw, "_session", return_value=s):
            out = gcw.create_contact("Иван", "+79137876067")
        self.assertEqual(out["status"], "error")
        self.assertIn("403", out["error"])


if __name__ == "__main__":
    unittest.main()


class RedirectAndStateTest(unittest.TestCase):
    def test_redirect_uses_registered_uri(self):
        import json, tempfile, config
        from integrations import google_contacts_write as gcw
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"web": {"redirect_uris": ["http://x.nip.io:8000/api/gcal/callback"]}}, f)
        old = config.GOOGLE_CREDENTIALS_FILE
        config.GOOGLE_CREDENTIALS_FILE = f.name
        try:
            self.assertEqual(gcw._redirect("http://1.2.3.4:8000"), "http://x.nip.io:8000/api/gcal/callback")
        finally:
            config.GOOGLE_CREDENTIALS_FILE = old

    def test_state_signed(self):
        from integrations import google_contacts_write as gcw
        st = gcw.make_state()
        self.assertTrue(gcw.state_ok(st))
        self.assertFalse(gcw.state_ok("gcontacts"))
        self.assertFalse(gcw.state_ok(st[:-1] + ("0" if st[-1] != "0" else "1")))


class LocalFlowTest(unittest.TestCase):
    def test_start_and_finish(self):
        from integrations import google_contacts_write as gcw
        flow = MagicMock()
        flow.code_verifier = "ver"
        flow.authorization_url.return_value = ("https://accounts.google.com/x", "s")
        flow.credentials.refresh_token = "rt"
        flow.credentials.to_json.return_value = "{}"
        import tempfile
        tmp = Path(tempfile.mkdtemp()) / "t.json"
        with patch.object(gcw, "_local_flow", return_value=flow), \
             patch.object(gcw, "_local_redirect", return_value="http://localhost:8765/"), \
             patch.object(gcw, "TOKEN_FILE", tmp):
            url = gcw.local_auth_start()
            self.assertTrue(url.startswith("https://accounts.google.com"))
            state = next(iter(gcw._pending))
            gcw.local_auth_finish("http://localhost:8765/?state=%s&code=%s" % (state, "c" * 30))
            self.assertTrue(tmp.exists())
            self.assertNotIn(state, gcw._pending)
            with self.assertRaises(RuntimeError):
                gcw.local_auth_finish("http://localhost:8765/?state=zzz&code=" + "c" * 30)

    def test_no_refresh_token(self):
        from integrations import google_contacts_write as gcw
        flow = MagicMock()
        flow.code_verifier = "v"
        flow.authorization_url.return_value = ("u", "s")
        flow.credentials.refresh_token = None
        with patch.object(gcw, "_local_flow", return_value=flow), \
             patch.object(gcw, "_local_redirect", return_value="http://localhost:8765/"):
            gcw.local_auth_start()
            with self.assertRaises(RuntimeError):
                gcw.local_auth_finish("http://localhost:8765/?code=" + "c" * 30)
