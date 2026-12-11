"""Раздел «Автоответы на комментарии»: кодовое слово → директ (Instagram) или ответ под
комментарием (YouTube, Threads) → бот → гайд.

Своя замена ChatPlace. Работу делает контент-завод (Kontent-zavod-traffic-machine/
autopost/ig_autodm.py, таймер kontent-igdm каждые 2 минуты): читает комментарии под
Reels, где в подписи есть «Напиши в комментариях СЛОВО», и отвечает в директ.

Здесь, в той же Google-таблице:
  лист АВТООТВЕТЫ — правила (слово, вкл, текст в директ, ссылка, ответ под комментарием,
                    заметка, добавлен); Axiom их показывает и правит по действию человека;
  лист ДИРЕКТ     — журнал: кому и что ушло, ошибки Meta; Axiom только читает;
  лист ЗАЯВКИ     — кто дошёл до бота и получил гайд (источник ig / bio);
  ig_autodm_state.json в CONTENT_FACTORY_DIR/autopost — итог последнего прохода.
"""
from __future__ import annotations

import json
import os
from datetime import datetime

import gspread

from integrations import content_sheet
from integrations.content_sheet import _book, _forget

RULES = "АВТООТВЕТЫ"
LOG = "ДИРЕКТ"
LEADS = "ЗАЯВКИ"
HEADER = ["слово", "вкл", "текст в директ", "ссылка", "ответ под комментарием", "заметка", "добавлен"]
OFF = ("нет", "выкл", "0", "false")
SENT = ("директ", "ответ под комментарием")


def _norm_word(word: str) -> str:
    return "".join(ch for ch in (word or "").strip().upper().replace("Ё", "Е") if ch.isalnum())


def _rows(name: str) -> list[list[str]]:
    try:
        return content_sheet._rows(name)
    except gspread.exceptions.WorksheetNotFound:
        return []


def _dicts(rows: list[list[str]], header: list[str] | None = None) -> list[tuple[int, dict]]:
    header = rows[0] if rows else (header or [])
    return [(i, dict(zip(header, r + [""] * (len(header) - len(r)))))
            for i, r in enumerate(rows[1:], start=2) if any(r)]


def _ws():
    book = _book()
    try:
        return book.worksheet(RULES)
    except gspread.exceptions.WorksheetNotFound:
        ws = book.add_worksheet(title=RULES, rows=200, cols=len(HEADER))
        ws.append_row(HEADER)
        return ws


def _state() -> dict:
    base = os.getenv("CONTENT_FACTORY_DIR", "")
    path = os.path.join(base, "autopost", "ig_autodm_state.json") if base else ""
    if not path or not os.path.exists(path):
        return {"last_run": "", "last_error": "Движок автоответа ещё не запускался на этом сервере.",
                "watched": [], "platforms": {}}
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    return {"last_run": d.get("last_run", ""), "last_error": d.get("last_error", ""),
            "watched": d.get("watched", []), "answered": len(d.get("done", {})),
            "platforms": d.get("platforms", {})}


def summary() -> dict:
    rules = []
    for row, d in _dicts(_rows(RULES), HEADER):
        word = _norm_word(d.get("слово"))
        if word:
            rules.append({"row": row, "word": word, "on": d.get("вкл", "").strip().lower() not in OFF,
                          "dm": d.get("текст в директ", ""), "link": d.get("ссылка", ""),
                          "public": d.get("ответ под комментарием", ""), "note": d.get("заметка", ""),
                          "added": d.get("добавлен", "")})
    journal = [d for _, d in _dicts(_rows(LOG))]
    stats: dict[str, dict] = {}
    for d in journal:
        s = stats.setdefault(_norm_word(d.get("слово")), {"sent": 0, "errors": 0})
        s["sent" if d.get("итог") in SENT else "errors"] += 1
    # Кто дошёл до бота: ig (директ), yt и th (ответ под комментарием), bio (шапка Instagram).
    leads = {"ig": 0, "yt": 0, "th": 0, "bio": 0}
    for _, d in _dicts(_rows(LEADS)):
        src = (d.get("Источник (пост)") or "").strip().lower()
        if src in leads:
            leads[src] += 1
    for r in rules:
        r.update(stats.get(r["word"], {"sent": 0, "errors": 0}))
    return {"rules": rules, "journal": list(reversed(journal))[:100], "leads": leads, "state": _state()}


def save(word: str, dm: str, link: str = "", public: str = "", note: str = "") -> None:
    """Добавить правило или обновить существующее с тем же словом."""
    word = _norm_word(word)
    if len(word) < 2:
        raise ValueError("Кодовое слово — от 2 букв, одним словом, например ДЖАРВИС.")
    dm, link = dm.strip(), link.strip()
    if not dm and not link:
        raise ValueError("Нужен текст в директ или ссылка.")
    if link and not link.startswith(("http://", "https://")):
        raise ValueError("Ссылка должна начинаться с https://")
    ws = _ws()
    found = next((row for row, d in _dicts(ws.get_all_values(), HEADER)
                  if _norm_word(d.get("слово")) == word), None)
    if found:
        ws.update(range_name=f"C{found}:F{found}", values=[[dm, link, public.strip(), note.strip()]])
    else:
        ws.append_row([word, "да", dm, link, public.strip(), note.strip(),
                       datetime.now().strftime("%Y-%m-%d")], value_input_option="RAW")
    _forget(RULES)


def toggle(word: str, on: bool) -> None:
    ws = _ws()
    word = _norm_word(word)
    for row, d in _dicts(ws.get_all_values(), HEADER):
        if _norm_word(d.get("слово")) == word:
            ws.update(range_name=f"B{row}", values=[["да" if on else "нет"]])
            _forget(RULES)
            return
    raise ValueError(f"Нет правила {word}")
