"""Принять задачи из плана недели/дня (БМП) в «Рабочий стол» — запускается на сервере.

JSON на stdin: {"days": {"2026-12-04": [{"text": "...", "section": "ГГ Крым"}, ...]},
"source": "БМП-НЕДЕЛЯ-03-12.docx"}. Шлёт его tools/push_day_plan.py с компьютера
Василия (docx лежат на Google Диске, серверу их не видно).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ["AXIOM_GAME_WORKER"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402,F401
from db import database  # noqa: E402
from web import game  # noqa: E402

data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
with database.get_conn() as conn:
    stat = game.import_plan(conn, data.get("days") or {})
    database.set_setting(conn, "game_plan_source", data.get("source") or "")
print(json.dumps(stat, ensure_ascii=False))
