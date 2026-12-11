"""Раздел «Мои ролики»: охват каждого видео и что было дальше, до гайда и заявки.

Данные готовит контент-завод (Kontent-zavod-traffic-machine/autopost/videos.py)
в той же Google-таблице, лист РОЛИКИ: строка = ролик на одной площадке
(YouTube, Instagram, Threads), таймер kontent-videos каждый день в 06:00 МСК.
Заявки — лист ЗАЯВКИ (бот-магнит пишет туда, кто забрал гайд и дошёл дальше).

Axiom читает листы. Единственное действие — «Обновить Reels»: запуск
videos.py --ig (Apify, ≈ $0.03) по кнопке.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import gspread

from integrations import content_sheet

SHEET = "РОЛИКИ"
NUMS = ("просмотры", "лайки", "комменты", "со словом", "в директ", "в бота", "подписались", "гайд")
OWN = {"neiro_0001"}   # тестовый аккаунт Василия: не лид
GUIDE = re.compile(r"гайд\s+([A-ZА-ЯЁ0-9]+)")


def _num(raw) -> int:
    m = re.search(r"\d+", str(raw or "").replace(" ", "").replace(" ", ""))
    return int(m.group()) if m else 0


def _date(raw: str) -> str:
    """«2026-12-05 2:27» (так Google переписывает время) → «2026-12-05 02:27»."""
    m = re.match(r"(\d{4}-\d\d-\d\d)(?:\s+(\d{1,2}):(\d\d))?", str(raw or "").strip())
    if not m:
        return str(raw or "")
    return m.group(1) + (f" {int(m.group(2)):02d}:{m.group(3)}" if m.group(2) else "")


def summary() -> dict:
    try:
        rows = content_sheet._rows(SHEET)
    except gspread.exceptions.WorksheetNotFound:
        rows = []
    header = rows[0] if rows else []
    videos, updated = [], ""
    for r in rows[1:]:
        if not any(r):
            continue
        d = dict(zip(header, r + [""] * (len(header) - len(r))))
        v = {"date": _date(d.get("дата", "")), "platform": d.get("площадка", ""), "title": d.get("ролик", ""),
             "word": d.get("слово", ""), "link": d.get("ссылка", ""),
             "funnel": d.get("в бота", "") != ""}
        v.update({k: _num(d.get(k)) for k in NUMS})
        videos.append(v)
        updated = max(updated, d.get("обновлено", ""))
    leads = []
    try:
        for r in content_sheet._rows("ЗАЯВКИ")[1:]:
            r = r + [""] * 10
            if r[2].lstrip("@").lower() in OWN or not any(r[:6]):
                continue
            m = GUIDE.search(r[4])
            leads.append({"date": r[0], "name": r[1], "nick": r[2], "source": r[3], "word": m.group(1) if m else "",
                          "step": r[4], "status": r[5], "sum": r[8]})
    except gspread.exceptions.WorksheetNotFound:
        pass
    return {"videos": videos, "leads": leads, "updated": updated}


def refresh_instagram() -> str:
    """videos.py --ig в фоне: Reels через Apify. Таблица обновится через минуту-две."""
    base = Path(os.getenv("CONTENT_FACTORY_DIR", ""))
    python, script = base / ".venv" / "bin" / "python", base / "autopost" / "videos.py"
    if not (python.exists() and script.exists()):
        raise RuntimeError("Завода на этой машине нет: обновить Reels можно только на сервере")
    env = dict(os.environ, PYTHONUTF8="1")
    envfile = base / ".env"
    if envfile.exists():
        for line in envfile.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"')   # ключи завода, а не Axiom
    subprocess.Popen([str(python), str(script), "--ig"], cwd=str(base / "autopost"), env=env,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    content_sheet._forget(SHEET)
    return "Запустил: Reels обновятся через 1–2 минуты"
