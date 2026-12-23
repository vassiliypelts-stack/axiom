"""План выхода роликов: кто, где и когда вышел, что в плане, что требует внимания.

Данные ведёт контент-завод (Kontent-zavod-traffic-machine/autopost/video_plan.py)
в той же Google-таблице, лист ПЛАН-РОЛИКОВ: строка = ролик на одном аккаунте.
Axiom только читает лист. Ничего не публикует и не ставит в Планировщик.

Колонки листа: ролик, аккаунт, дата, статус, ссылка, заметка.
Статус: вышло / в плане / внимание.
"""
from __future__ import annotations

import re

import gspread

from integrations import content_sheet

SHEET = "ПЛАН-РОЛИКОВ"
STATUSES = ("вышло", "в плане", "внимание")


def _date(raw: str) -> str:
    """«2026-12-23 12:00» или «2026-12-23» → «2026-12-23»."""
    m = re.match(r"(\d{4}-\d\d-\d\d)", str(raw or "").strip())
    return m.group(1) if m else ""


def _status(raw: str) -> str:
    s = str(raw or "").strip().lower()
    return s if s in STATUSES else "в плане"


def summary() -> dict:
    try:
        rows = content_sheet._rows(SHEET)
    except gspread.exceptions.WorksheetNotFound:
        rows = []
    if not rows:
        return {"items": [], "accounts": [], "counts": {s: 0 for s in STATUSES}, "ready": False}
    header = rows[0]
    items = []
    for r in rows[1:]:
        d = dict(zip(header, r + [""] * (len(header) - len(r))))
        if not str(d.get("ролик", "")).strip() or not str(d.get("аккаунт", "")).strip():
            continue
        tm = re.search(r"\d{1,2}:\d\d", str(d.get("дата", "")))
        items.append({
            "video": d.get("ролик", "").strip(),
            "account": d.get("аккаунт", "").strip(),
            "date": _date(d.get("дата", "")),
            "time": tm.group() if tm else "",
            "status": _status(d.get("статус", "")),
            "link": d.get("ссылка", "").strip(),
            "note": d.get("заметка", "").strip(),
        })
    accounts = []
    for it in items:
        if it["account"] not in accounts:
            accounts.append(it["account"])
    counts = {s: sum(1 for it in items if it["status"] == s) for s in STATUSES}
    return {"items": items, "accounts": accounts, "counts": counts, "ready": True}
