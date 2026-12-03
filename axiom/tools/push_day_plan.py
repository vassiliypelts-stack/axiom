"""План недели (БМП) и планы дня → «Задачи на сегодня» в Аксиоме. Запускается на компьютере Василия.

ЗАЧЕМ. По выходным Василий собирает БМП недели с разбивкой по дням, иногда вечером —
«План на <число>». Файлы лежат на Google Диске (G:), серверу их не видно. Скрипт
читает свежие docx, раскладывает пункты по датам и отправляет на сервер
(tools/game_import_plan.py). Там они становятся задачами дня; свои задачи
Василий добавляет на рабочем столе сам.

Откуда берём (папка стратегии, текущий и прошлый месяц):
  БМП-НЕДЕЛЯ-*.docx — ячейки «ЧТ 3.12», «ПТ 4.12»… и пункты «• …» под ними;
  План на <D> <месяца>.docx — строки «☐ …» в блоке «ДЕЛА»; если есть, заменяет день из БМП.
Прошедшие дни не шлём. Отправляем, только если план изменился (хэш в ~/.axiom_day_plan.json).

Запуск: python tools/push_day_plan.py [--dry-run] [--force] [--quiet]
Каждые 10 минут его вызывает Obsidian/vault_sync.py (задача JarvisVaultSync).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

STRATEGY_ROOT = Path(r"G:\Мой диск\1.СТРАТЕГИЯ 2024-2026 +ЦУ")
SSH_KEY = Path.home() / ".ssh" / "axiom_claude"
SERVER = "vassiliy_pelts@34.12.128.70"
REMOTE = "cd ~/axiom-repo/axiom && .venv/bin/python tools/game_import_plan.py"
STATE = Path.home() / ".axiom_day_plan.json"
TZ = timezone(timedelta(hours=5))

DAY_RE = re.compile(r"^(ПН|ВТ|СР|ЧТ|ПТ|СБ|ВС)\s+(\d{1,2})\.(\d{1,2})(?!\s*[–-])")
MONTHS = {"января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6, "июля": 7,
          "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12}


def clean(t: str) -> str:
    """Убрать эмодзи, флажки и маркеры; схлопнуть пробелы."""
    t = "".join(ch for ch in t if unicodedata.category(ch) not in ("So", "Sk", "Cs")
                and ch not in "\ufe0f\u200d☐•")
    return re.sub(r"\s+", " ", t).strip(" ·")


def _cells(tables):
    """Все ячейки, включая вложенные таблицы: список абзацев каждой ячейки."""
    for t in tables:
        for row in t.rows:
            for cell in row.cells:
                yield cell
                yield from _cells(cell.tables)


def _paras(cell) -> list[str]:
    return [p.text.strip() for p in cell.paragraphs if p.text.strip()]


def _section(text: str) -> str | None:
    head = text.split(":", 1)[0] if ":" in text else ""
    return head if head and len(head.split()) <= 3 else None


def parse_week(path: Path, year: int) -> dict:
    from docx import Document
    out: dict = {}
    seen = set()
    for cell in _cells(Document(str(path)).tables):
        ps = _paras(cell)
        if not ps or cell._tc in seen:
            continue
        seen.add(cell._tc)
        m = DAY_RE.match(ps[0])
        if not m:
            continue
        d = date(year, int(m.group(3)), int(m.group(2))).isoformat()
        for line in ps[1:]:
            if line.startswith("•"):
                t = clean(line)
                if t:
                    out.setdefault(d, []).append({"text": t, "section": _section(t)})
    return out


def parse_day(path: Path, year: int) -> tuple[str, list] | None:
    from docx import Document
    m = re.search(r"План на (\d{1,2}) (\w+)", path.stem)
    if not m or m.group(2).lower() not in MONTHS:
        return None
    d = date(year, MONTHS[m.group(2).lower()], int(m.group(1))).isoformat()
    items, seen = [], set()
    # только внутри блока «ДЕЛА НА …»; «НУЖНО», «ДОЛЖНЫ», «ИТОГ» — это деньги, не задачи
    roots = [c for c in _cells(Document(str(path)).tables)
             if c.tables and _paras(c) and "ДЕЛА" in _paras(c)[0].upper()]
    for cell in (x for r in roots for x in _cells(r.tables)):
        ps = _paras(cell)
        if not ps or cell._tc in seen or cell.tables:
            continue          # берём только «листовые» ячейки-разделы
        seen.add(cell._tc)
        head = clean(ps[0])
        if re.search(r"ИТОГ|НУЖНО|ДОЛЖНЫ", head, re.I):
            continue
        for line in ps[1:]:
            if line.lstrip().startswith("☐"):
                t = clean(line)
                if t:
                    items.append({"text": t, "section": head})
    return d, items


def collect() -> tuple[dict, list[str]]:
    today = datetime.now(TZ).date()
    folders = []
    for back in (1, 0):
        y, mo = (today.year, today.month - back) if today.month - back >= 1 else (today.year - 1, 12)
        folders.append((y, STRATEGY_ROOT / str(y) / f"{mo:02d}"))
    weeks, days_files = [], []
    for y, f in folders:
        if f.exists():
            weeks += [(p.stat().st_mtime, y, p) for p in f.glob("БМП-НЕДЕЛЯ-*.docx") if not p.name.startswith("~$")]
            days_files += [(y, p) for p in f.glob("План на *.docx") if not p.name.startswith("~$")]
    days, used = {}, []
    if weeks:
        _, y, p = max(weeks)
        days.update(parse_week(p, y))
        used.append(p.name)
    for y, p in sorted(days_files, key=lambda x: x[1].stat().st_mtime):
        r = parse_day(p, y)
        if r and r[1]:
            days[r[0]] = r[1]
            used.append(p.name)
    days = {d: v for d, v in days.items() if d >= today.isoformat()}
    return days, used


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()
    days, used = collect()
    payload = {"days": days, "source": ", ".join(used)}
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    if a.dry_run:
        sys.stdout.buffer.write((json.dumps(payload, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))
        return 0
    digest = hashlib.sha1(body.encode("utf-8")).hexdigest()
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    if not days or (state.get("hash") == digest and not a.force):
        if not a.quiet:
            print("план не изменился" if days else "нет дней плана с сегодняшнего")
        return 0
    r = subprocess.run(["ssh", "-i", str(SSH_KEY), "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", SERVER, REMOTE],
                       input=body.encode("utf-8"), capture_output=True, timeout=90,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0:
        print("план дня: ошибка отправки:", r.stderr.decode("utf-8", "replace")[-300:])
        return 1
    STATE.write_text(json.dumps({"hash": digest, "at": datetime.now(TZ).isoformat()}), encoding="utf-8")
    print(f"план дня → Аксиом: {', '.join(used)} · {r.stdout.decode('utf-8', 'replace').strip()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
