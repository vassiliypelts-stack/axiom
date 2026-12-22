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
