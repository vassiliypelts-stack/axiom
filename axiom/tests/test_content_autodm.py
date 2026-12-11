"""Offline: the Instagram auto-reply section reads rules, journal and leads from sheet rows."""
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import gspread

from integrations import content_autodm as ad

RULES = [ad.HEADER,
         ["ДЖАРВИС", "да", "Держите гайд", "https://t.me/iiproryvbot?start=jarvis_ig", "Отправил 📩", "", "2026-12-07"],
         ["Завод", "нет", "Выключено", "", "", "", ""]]
LOG = [["дата", "слово", "кто", "комментарий", "ролик", "итог"],
       ["2026-12-07 15:00", "ДЖАРВИС", "@anna", "джарвис", "u", "директ"],
       ["2026-12-07 15:02", "ДЖАРВИС", "@bob", "джарвис", "u", "ошибка директа: no permission"],
       ["2026-12-07 15:04", "ДЖАРВИС", "Олег", "джарвис", "u", "ответ под комментарием", "youtube"]]
LEADS = [["Дата", "Имя", "Ник", "Источник (пост)", "Ниша", "Статус"],
         ["2026-12-07", "Анна", "@anna", "ig", "получил гайд ДЖАРВИС", "гайд"],
         ["2026-12-07", "Пётр", "@p", "bio", "получил гайд ДЖАРВИС", "гайд"],
         ["2026-12-07", "Иван", "@i", "yt", "", "новая"]]


def sheets(**tables):
    def rows(name):
        if name not in tables:
            raise gspread.exceptions.WorksheetNotFound(name)
        return tables[name]
    return patch.object(ad.content_sheet, "_rows", side_effect=rows)


class AutodmTests(unittest.TestCase):
    def test_summary_counts_per_word_and_leads(self):
        with tempfile.TemporaryDirectory() as base, sheets(АВТООТВЕТЫ=RULES, ДИРЕКТ=LOG, ЗАЯВКИ=LEADS), \
                patch.dict(os.environ, {"CONTENT_FACTORY_DIR": base}):
            os.makedirs(os.path.join(base, "autopost"))
            with open(os.path.join(base, "autopost", "ig_autodm_state.json"), "w", encoding="utf-8") as f:
                json.dump({"last_run": "2026-12-07T15:02:00+03:00", "last_error": "", "done": {"1": {}},
                           "watched": [{"url": "u", "word": "ДЖАРВИС", "comments": 6}]}, f)
            s = ad.summary()
        jarvis, zavod = s["rules"]
        self.assertEqual((jarvis["word"], jarvis["on"], jarvis["sent"], jarvis["errors"]), ("ДЖАРВИС", True, 2, 1))
        self.assertFalse(zavod["on"])
        self.assertEqual(s["leads"], {"ig": 1, "yt": 1, "th": 0, "bio": 1})
        self.assertEqual(s["journal"][0]["кто"], "Олег")
        self.assertEqual(s["state"]["watched"][0]["comments"], 6)

    def test_missing_sheets_and_engine(self):
        with sheets(), patch.dict(os.environ, {"CONTENT_FACTORY_DIR": ""}):
            s = ad.summary()
        self.assertEqual(s["rules"], [])
        self.assertIn("не запускался", s["state"]["last_error"])

    def test_save_updates_existing_word(self):
        ws = MagicMock()
        ws.get_all_values.return_value = RULES
        with patch.object(ad, "_ws", return_value=ws), patch.object(ad, "_forget"):
            ad.save("джарвис", "Новый текст", "https://t.me/x")
            ws.update.assert_called_once()
            self.assertEqual(ws.update.call_args.kwargs["range_name"], "C2:F2")
            ad.save("КП", "Держите шаблон")
            ws.append_row.assert_called_once()
            with self.assertRaises(ValueError):
                ad.save("a", "x")
            with self.assertRaises(ValueError):
                ad.save("ГОЛОС", "x", "t.me/no-scheme")

    def test_toggle(self):
        ws = MagicMock()
        ws.get_all_values.return_value = RULES
        with patch.object(ad, "_ws", return_value=ws), patch.object(ad, "_forget"):
            ad.toggle("завод", True)
        ws.update.assert_called_once_with(range_name="B3", values=[["да"]])


if __name__ == "__main__":
    unittest.main()
