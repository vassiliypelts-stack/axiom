"""Раздел «Идеи»: очередь на производство из ссылок, которые Василий кидает в пульт.

Лист ИДЕИ Google-таблицы контент-завода пишет бот (autopost/ideas.py):
ID, добавлена, ссылка, площадка, что внутри, приписка, статус, автор.
Статусы: ждёт / в работе / сделано / пропуск. Производит идею бот по кнопке
«🏭 Произвести»; Axiom показывает очередь, пропускает и возвращает идеи и
ставит галочку «автор в доноры».

Автор идеи лежит в ДОНОРАХ со статусом «кандидат»: парсер трендов его не
берёт, пока галочка не переведёт его в active.
"""
from __future__ import annotations

import gspread

from integrations import content_sheet
from integrations import content_trends
from integrations.content_sheet import _book, _forget

SHEET = "ИДЕИ"
STATUSES = ("ждёт", "в работе", "сделано", "пропуск")
CANDIDATE = "кандидат"


def _key(url: str) -> str:
    return (url or "").strip().rstrip("/").lower()


def _donor_url(author: str) -> str:
    """Ссылка автора в том виде, в каком она лежит в ДОНОРАХ; пусто для Threads и прочих."""
    try:
        return content_trends._normalize(author)[1]
    except ValueError:
        return ""


def ideas() -> dict:
    try:
        rows = content_sheet._rows(SHEET)
    except gspread.exceptions.WorksheetNotFound:
        rows = []
    donor_status = {_key(d["url"]): d["status"] for d in content_trends.donors()["donors"]}
    out = []
    for r in rows[1:]:
        r = r + [""] * (8 - len(r))
        if not r[2].strip():
            continue
        author = r[7].strip()
        donor = _donor_url(author) if author else ""
        out.append({"id": r[0].strip(), "added": r[1].strip(), "url": r[2].strip(),
                    "platform": r[3].strip(), "inside": r[4].strip(), "note": r[5].strip(),
                    "status": r[6].strip() or "ждёт", "author": author, "donor_url": donor,
                    "donor_status": donor_status.get(_key(donor), "") if donor else ""})
    return {"ideas": out[::-1]}


def set_status(item_id: str, status: str) -> None:
    if status not in STATUSES:
        raise ValueError("статус: " + ", ".join(STATUSES))
    ws = _book().worksheet(SHEET)
    _forget(SHEET)
    for row, r in enumerate(ws.get_all_values()[1:], start=2):
        if r and r[0].strip() == str(item_id):
            ws.update_cell(row, 7, status)
            return
    raise ValueError("идея не найдена")


def toggle_donor(item_id: str) -> None:
    """Галочка «автор в доноры»: кандидат ↔ active. Автора нет в ДОНОРАХ — кладём active."""
    idea = next((i for i in ideas()["ideas"] if i["id"] == str(item_id)), None)
    if not idea:
        raise ValueError("идея не найдена")
    if not idea["donor_url"]:
        raise ValueError("у этой идеи нет автора, которого ведёт парсер трендов")
    if idea["donor_status"] == "active":
        content_trends.set_donor_status(idea["donor_url"], CANDIDATE)
    elif idea["donor_status"]:
        content_trends.set_donor_status(idea["donor_url"], "active")
    else:
        content_trends.add_donor(idea["donor_url"], note=f"из идеи №{idea['id']}")
