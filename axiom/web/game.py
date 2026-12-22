"""Раздел «Игра»: план месяца → ключевые действия дня → вечерняя рефлексия.

ЗАЧЕМ. Каждый месяц Василий составляет «Лучший месяц» (цели в деньгах и сделках), но
дальше план живёт в Word, а работа — в CRM, и связи между ними нет. Здесь план месяца
превращается в норму на день (как в агентстве: «каждый день — 3 новые заявки,
1 презентация онлайн, 1 довести до ипотеки»), за действия начисляются очки, растёт
серия закрытых дней. Вечером — короткая форма: сколько денег положил в карман, что
сделал для роста дохода, что мог сделать лучше. Утром эти ответы выходят первыми на
табло и в Telegram: вчерашний урок становится сегодняшним фокусом.

СВЯЗЬ С CRM. В таблице deals есть только ТЕКУЩИЙ этап сделки, истории нет. Чтобы не
лезть в каждую ручку, двигающую сделку, модуль сам раз в несколько минут сверяет
этапы со своим снимком (game_deal_track) и пишет каждый переход в game_stage_moves с
временем. Из переходов считаются «авто»-очки: лид в диалоге, встреча назначена,
встреча/диагностика прошла, КП, сделка. Первый прогон только запоминает снимок —
старые сделки не превращаются в очки «сегодня».

Сутки — по местному времени Василия (настройка game_tz_hours, по умолчанию +5).
"""
from __future__ import annotations

import calendar
import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import config
from db import database

router = APIRouter()

SCHEMA = """
CREATE TABLE IF NOT EXISTS game_actions (
    key          TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    block        TEXT DEFAULT 'sales',     -- delivery | leadgen | sales
    daily_target INTEGER DEFAULT 1,
    points       INTEGER DEFAULT 1,
    crm_stages   TEXT,                     -- через запятую: этапы сделки, переход в которые засчитывается сам
    sort_order   INTEGER DEFAULT 0,
    active       INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS game_log (
    day    TEXT NOT NULL,                  -- YYYY-MM-DD, местное
    key    TEXT NOT NULL,
    manual INTEGER DEFAULT 0,              -- ручные отметки (+/−) сверх авто из CRM
    PRIMARY KEY (day, key)
);
CREATE TABLE IF NOT EXISTS game_month (
    month      TEXT PRIMARY KEY,           -- YYYY-MM
    money_goal INTEGER DEFAULT 0,
    goals      TEXT,                       -- JSON [{title, amount, count, pipeline_id, done}]
    note       TEXT,
    updated_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS game_reflection (
    day       TEXT PRIMARY KEY,
    money_in  INTEGER DEFAULT 0,           -- сколько денег положил в карман
    income    TEXT,                        -- что сделал для роста дохода
    better    TEXT,                        -- что мог сделать лучше
    tomorrow  TEXT,                        -- главное на завтра
    ts        TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS game_deal_track (
    deal_id INTEGER PRIMARY KEY,
    stage   TEXT
);
CREATE TABLE IF NOT EXISTS game_stage_moves (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    deal_id     INTEGER,
    pipeline_id INTEGER,
    from_stage  TEXT,
    to_stage    TEXT,
    amount      INTEGER,
    ts          TEXT DEFAULT (datetime('now'))   -- UTC
);
CREATE INDEX IF NOT EXISTS idx_game_moves_ts ON game_stage_moves(ts);
-- С КЕМ сделано действие: человек из CRM (contact_id) или из Google Контактов
-- (имя + телефон; карточку в CRM не заводим, чтобы личные контакты не попали
-- в аудитории кампаний — это решит отдельная синхронизация).
CREATE TABLE IF NOT EXISTS game_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    day        TEXT NOT NULL,
    key        TEXT NOT NULL,
    contact_id INTEGER,
    name       TEXT,
    phone      TEXT,
    ts         TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_game_events_day ON game_events(day);
-- Задачи дня с конкретным человеком: «договориться о встрече с @Ивановым».
-- Отметка «сделано» создаёт game_events (баллы действию key); невыполненные
-- задачи переносятся на следующие дни, пока их не закроют или не удалят.
CREATE TABLE IF NOT EXISTS game_tasks (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    day        TEXT NOT NULL,             -- на какой день поставлена
    key        TEXT,                      -- действие нормы (meet_set, present…)
    text       TEXT NOT NULL,
    contact_id INTEGER,
    name       TEXT,
    phone      TEXT,
    done_day   TEXT,                      -- когда выполнена (NULL — не выполнена)
    event_id   INTEGER,
    ts         TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_game_tasks_day ON game_tasks(day);
-- Финансовый баланс месяца: потребности, обязательства, мои долги, мне должны.
CREATE TABLE IF NOT EXISTS game_finance (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    month   TEXT NOT NULL,
    kind    TEXT NOT NULL,               -- need | oblig | debt | owed
    title   TEXT NOT NULL,
    amount  INTEGER DEFAULT 0,
    top     INTEGER DEFAULT 0,           -- топ-приоритет
    paid    INTEGER DEFAULT 0,           -- закрыто (оплачено / получено)
    sort    INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_game_finance_month ON game_finance(month);
"""

# Норма дня по умолчанию — правится на экране. Блок «внедрение» обязателен: день
# не засчитан, пока не сделана работа по проектам клиентов (это и есть деньги
# уже проданных сделок).
DEFAULT_ACTIONS = [
    ("impl", "Внедрение: задача по проекту клиента", "delivery", 2, 5, None),
    ("lead", "Новая заявка (лид в диалоге)", "leadgen", 3, 2, "in_dialog"),
    ("meet_set", "Встреча назначена", "sales", 1, 3, "meeting_set"),
    ("present", "Презентация / диагностика онлайн проведена", "sales", 1, 10, "met,diag,diagnostic"),
    ("push", "Дожим: КП, счёт, дата оплаты", "sales", 1, 8, "proposal,kp,invoice"),
    ("won", "Оплата / сделка закрыта", "sales", 0, 50, "won"),
]

LEVELS = [(0, "Разгон"), (300, "Охотник"), (700, "Закрывающий"),
          (1200, "Мастер сделок"), (2000, "Легенда месяца")]

_SYNC_EVERY = 300          # сверка этапов CRM, секунд
_last_sync = 0.0
_lock = threading.Lock()


# ── время ────────────────────────────────────────────────────────────────────

def _tz_hours(conn) -> int:
    try:
        return int(database.get_setting(conn, "game_tz_hours", "5") or 5)
    except ValueError:
        return 5


def _now_local(conn) -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=_tz_hours(conn))


def _today(conn) -> str:
    return _now_local(conn).strftime("%Y-%m-%d")


def _utc_range(conn, day_from: str, day_to: str) -> tuple[str, str]:
    """Местные сутки [day_from, day_to] → границы UTC в формате SQLite datetime."""
    h = _tz_hours(conn)
    a = datetime.strptime(day_from, "%Y-%m-%d") - timedelta(hours=h)
    b = datetime.strptime(day_to, "%Y-%m-%d") + timedelta(days=1) - timedelta(hours=h)
    return a.strftime("%Y-%m-%d %H:%M:%S"), b.strftime("%Y-%m-%d %H:%M:%S")


def _local_day_sql(conn) -> str:
    return f"date(ts, '+{_tz_hours(conn)} hours')"


# ── схема и CRM-синхронизация ────────────────────────────────────────────────

def ensure_schema() -> None:
    with database.get_conn() as conn:
        conn.executescript(SCHEMA)
        if not conn.execute("SELECT 1 FROM game_actions LIMIT 1").fetchone():
            for i, (k, t, b, tg, p, st) in enumerate(DEFAULT_ACTIONS):
                conn.execute(
                    "INSERT INTO game_actions (key,title,block,daily_target,points,crm_stages,sort_order) "
                    "VALUES (?,?,?,?,?,?,?)", (k, t, b, tg, p, st, i))
        # задачи из плана недели (БМП): откуда пришли и из какого раздела
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(game_tasks)")}
        for col in ("src", "section", "result_text"):
            if col not in cols:
                conn.execute(f"ALTER TABLE game_tasks ADD COLUMN {col} TEXT")
        # «▶ Старт» у задачи: мессенджер, номер, комментарий, когда запущена (web/desk_tasks)
        from web import desk_tasks
        desk_tasks.ensure_schema(conn)


def sync_crm(force: bool = False) -> int:
    """Сверяет текущие этапы сделок со снимком, пишет переходы. Возвращает их число."""
    global _last_sync
    if not force and time.time() - _last_sync < _SYNC_EVERY:
        return 0
    with _lock:
        _last_sync = time.time()
        moved = 0
        with database.get_conn() as conn:
            seeded = database.get_setting(conn, "game_crm_seeded", "") == "1"
            track = {r["deal_id"]: r["stage"] for r in
                     conn.execute("SELECT deal_id, stage FROM game_deal_track")}
            rows = conn.execute(
                "SELECT id, stage, pipeline_id, amount FROM deals "
                "WHERE COALESCE(archived,0)=0").fetchall()
            for d in rows:
                prev = track.get(d["id"], "∅")
                if prev == d["stage"]:
                    continue
                conn.execute("INSERT OR REPLACE INTO game_deal_track (deal_id, stage) VALUES (?,?)",
                             (d["id"], d["stage"]))
                if seeded:
                    conn.execute(
                        "INSERT INTO game_stage_moves (deal_id,pipeline_id,from_stage,to_stage,amount) "
                        "VALUES (?,?,?,?,?)",
                        (d["id"], d["pipeline_id"], None if prev == "∅" else prev,
                         d["stage"], d["amount"]))
                    moved += 1
            if not seeded:
                database.set_setting(conn, "game_crm_seeded", "1")
        return moved


# ── расчёты ──────────────────────────────────────────────────────────────────

def _actions(conn) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM game_actions WHERE active=1 ORDER BY sort_order, key")]


def _auto_counts(conn, day_from: str, day_to: str) -> dict:
    """{(day, stage): число разных сделок, перешедших в этап в этот день}."""
    a, b = _utc_range(conn, day_from, day_to)
    out: dict = {}
    for r in conn.execute(
            f"SELECT {_local_day_sql(conn)} d, to_stage, COUNT(DISTINCT deal_id) n "
            "FROM game_stage_moves WHERE ts>=? AND ts<? GROUP BY 1,2", (a, b)):
        out[(r["d"], r["to_stage"])] = r["n"]
    return out


def _manual(conn, day_from: str, day_to: str) -> dict:
    return {(r["day"], r["key"]): r["manual"] for r in conn.execute(
        "SELECT day, key, manual FROM game_log WHERE day>=? AND day<=?", (day_from, day_to))}


def _events(conn, day_from: str, day_to: str) -> dict:
    out: dict = {}
    for r in conn.execute("SELECT day, key, COUNT(*) n FROM game_events "
                          "WHERE day>=? AND day<=? GROUP BY 1,2", (day_from, day_to)):
        out[(r["day"], r["key"])] = r["n"]
    return out


def _day_board(actions, auto, manual, day, events=None) -> dict:
    items, pts, norm, delivery_ok = [], 0, 0, True
    events = events or {}
    for a in actions:
        stages = [s.strip() for s in (a["crm_stages"] or "").split(",") if s.strip()]
        au = sum(auto.get((day, s), 0) for s in stages)
        ma = manual.get((day, a["key"]), 0) + events.get((day, a["key"]), 0)
        total = max(0, au + ma)
        pts += total * a["points"]
        norm += a["daily_target"] * a["points"]
        if a["block"] == "delivery" and total < a["daily_target"]:
            delivery_ok = False
        items.append({**a, "auto": au, "manual": ma, "total": total})
    closed = delivery_ok and pts >= norm and norm > 0
    return {"items": items, "points": pts, "norm": norm,
            "delivery_ok": delivery_ok, "closed": closed}


def _attach_people(conn, items: list, day: str) -> None:
    """К каждому действию — список людей: отмеченные вручную + сделки из CRM."""
    by_key: dict = {}
    for r in conn.execute(
            "SELECT e.id, e.key, e.contact_id, COALESCE(c.name, e.name) name, e.phone "
            "FROM game_events e LEFT JOIN contacts c ON c.id=e.contact_id "
            "WHERE e.day=? ORDER BY e.id", (day,)):
        by_key.setdefault(r["key"], []).append(
            {"event_id": r["id"], "contact_id": r["contact_id"], "name": r["name"] or "без имени",
             "phone": r["phone"], "src": "manual"})
    a, b = _utc_range(conn, day, day)
    moves = conn.execute(
        "SELECT DISTINCT m.to_stage, d.contact_id, COALESCE(c.name, d.title, 'сделка #'||d.id) name "
        "FROM game_stage_moves m JOIN deals d ON d.id=m.deal_id "
        "LEFT JOIN contacts c ON c.id=d.contact_id WHERE m.ts>=? AND m.ts<?", (a, b)).fetchall()
    for it in items:
        stages = {s.strip() for s in (it["crm_stages"] or "").split(",") if s.strip()}
        crm = [{"contact_id": m["contact_id"], "name": m["name"], "src": "crm"}
               for m in moves if m["to_stage"] in stages]
        it["people"] = crm + by_key.get(it["key"], [])


def _month_bounds(month: str) -> tuple[str, str, int]:
    y, m = map(int, month.split("-"))
    days = calendar.monthrange(y, m)[1]
    return f"{month}-01", f"{month}-{days:02d}", days


def _level(points: int) -> dict:
    cur, nxt = LEVELS[0], None
    for i, lv in enumerate(LEVELS):
        if points >= lv[0]:
            cur, nxt = lv, (LEVELS[i + 1] if i + 1 < len(LEVELS) else None)
    return {"name": cur[1], "num": LEVELS.index(cur) + 1, "from": cur[0],
            "next": nxt[0] if nxt else None, "next_name": nxt[1] if nxt else None}


def board(conn, day: str | None = None) -> dict:
    today = _today(conn)
    day = day or today
    month = day[:7]
    m_from, m_to, m_days = _month_bounds(month)
    actions = _actions(conn)

    # серия и очки месяца — по последним 90 дням
    hist_from = (datetime.strptime(day, "%Y-%m-%d") - timedelta(days=90)).strftime("%Y-%m-%d")
    lo = min(hist_from, m_from)
    auto = _auto_counts(conn, lo, max(day, m_to))
    manual = _manual(conn, lo, max(day, m_to))
    ev = _events(conn, lo, max(day, m_to))
    today_b = _day_board(actions, auto, manual, day, ev)
    _attach_people(conn, today_b["items"], day)

    streak, d = 0, datetime.strptime(day, "%Y-%m-%d")
    if not today_b["closed"]:
        d -= timedelta(days=1)            # сегодня ещё не вечер — серию не рвём
    while d.strftime("%Y-%m-%d") >= hist_from:
        ds = d.strftime("%Y-%m-%d")
        if d.weekday() == 6:              # воскресенье — выходной, серию не рвёт
            d -= timedelta(days=1)
            continue
        if not _day_board(actions, auto, manual, ds, ev)["closed"]:
            break
        streak += 1
        d -= timedelta(days=1)

    month_pts, closed_days, cal, month_totals, work_days = 0, 0, [], {}, 0
    dd = datetime.strptime(m_from, "%Y-%m-%d")
    while dd.strftime("%Y-%m-%d") <= m_to:
        ds = dd.strftime("%Y-%m-%d")
        b = _day_board(actions, auto, manual, ds, ev)
        month_pts += b["points"]
        for it in b["items"]:
            month_totals[it["key"]] = month_totals.get(it["key"], 0) + it["total"]
        if ds <= today and dd.weekday() != 6:
            work_days += 1
        closed_days += 1 if b["closed"] else 0
        cal.append({"day": ds, "points": b["points"], "closed": b["closed"],
                    "sunday": dd.weekday() == 6, "future": ds > today})
        dd += timedelta(days=1)

    # план месяца
    mrow = conn.execute("SELECT * FROM game_month WHERE month=?", (month,)).fetchone()
    goals = json.loads(mrow["goals"] or "[]") if mrow else []
    money_goal = (mrow["money_goal"] if mrow else 0) or sum(
        (g.get("amount") or 0) * (g.get("count") or 1) for g in goals)
    a, b = _utc_range(conn, m_from, m_to)
    won_by_pipe = {}
    for r in conn.execute(
            "SELECT pipeline_id, COUNT(DISTINCT deal_id) n, SUM(COALESCE(amount,0)) s "
            "FROM game_stage_moves WHERE to_stage='won' AND ts>=? AND ts<? GROUP BY 1", (a, b)):
        won_by_pipe[r["pipeline_id"]] = {"n": r["n"], "sum": r["s"] or 0}
    for g in goals:
        crm = won_by_pipe.get(g.get("pipeline_id")) if g.get("pipeline_id") else None
        g["crm_won"] = crm["n"] if crm else 0
        g["got"] = min(g.get("count") or 1, (g.get("done") or 0) + g["crm_won"])

    refl = {r["day"]: dict(r) for r in conn.execute(
        "SELECT * FROM game_reflection WHERE day>=? AND day<=?", (m_from, m_to))}
    money_in = sum((r["money_in"] or 0) for r in refl.values())
    day_n = int(day[8:10])
    pace = round(money_goal * day_n / m_days) if money_goal else 0
    left_days = max(1, m_days - day_n + 1)
    prev = conn.execute(
        "SELECT * FROM game_reflection WHERE day<? ORDER BY day DESC LIMIT 1", (day,)).fetchone()

    return {
        "day": day, "today": today, "month": month, "month_days": m_days,
        "actions": today_b["items"], "points": today_b["points"], "norm": today_b["norm"],
        "delivery_ok": today_b["delivery_ok"], "closed": today_b["closed"],
        "streak": streak, "month_points": month_pts, "closed_days": closed_days,
        "month_totals": month_totals, "work_days": work_days,
        "level": _level(month_pts), "calendar": cal,
        "plan": {"money_goal": money_goal, "goals": goals,
                 "note": mrow["note"] if mrow else "", "set": bool(mrow)},
        "money": {"in": money_in, "pace": pace, "gap": pace - money_in,
                  "per_day_needed": max(0, round((money_goal - money_in) / left_days))},
        "reflection": refl.get(day), "prev_reflection": dict(prev) if prev else None,
        "pipelines": [dict(r) for r in conn.execute(f"SELECT id, name FROM pipelines ORDER BY {database.PIPELINE_ORDER}")],
        "tasks": _tasks(conn, day, today),
        "plan_source": database.get_setting(conn, "game_plan_source", "") or "",
        "finance": _finance(conn, month, today[:7]),
        # журнал итогов дня: свежие сверху, пустые записи не показываем
        "reflection_log": [dict(r) for r in conn.execute(
            "SELECT day, money_in, income, better, tomorrow FROM game_reflection "
            "WHERE money_in>0 OR COALESCE(income,'')<>'' OR COALESCE(better,'')<>'' "
            "OR COALESCE(tomorrow,'')<>'' ORDER BY day DESC LIMIT 60")],
    }


# ── API ──────────────────────────────────────────────────────────────────────

@router.get("/assets/game.js")
def asset_js():
    from pathlib import Path
    from fastapi.responses import FileResponse
    return FileResponse(Path(__file__).with_name("game.js"), media_type="application/javascript",
                        headers={"Cache-Control": "no-cache"})


def _err(e: Exception, code: int = 400) -> JSONResponse:
    return JSONResponse({"error": str(e)}, status_code=code)


# ЗАДАЧА КАК РЕЗУЛЬТАТ (правило Василия 07.12.2026): в списке задача читается как уже
# сделанное — «Договорился о повторной встрече с Гришкевичем», «Подготовил КП Яхно».
# Исходный текст не трогаем: по нему план недели (import_plan) сверяет свои строки,
# переписанный текст план вернул бы обратно. Формулировка лежит в result_text и
# дописывается фоном: доска не ждёт модель, следующее обновление её уже покажет.
_PHRASING = threading.Lock()
RESULT_PROMPT = """Переформулируй задачи предпринимателя Василия в ЗАВЕРШЁННУЮ форму — как уже достигнутый результат, от первого лица, прошедшее время, мужской род.
Примеры:
«2-е встречи: Гришкевич, Кондратьев» → «Договорился о повторных встречах с Гришкевичем и Кондратьевым»
«Яхно: встреча была → договор + счёт на 70 000 · не было → назначить» → «Отправил Яхно договор и счёт на 70 000 (или назначил встречу, если её не было)»
«Олег Григорьев — назначить созвон» → «Договорился о созвоне с Олегом Григорьевым»
«Подготовить оффер» → «Подготовил оффер (КП)»
Сохраняй имена, суммы, даты и все условия. Коротко, без лишних слов. Если задача уже в завершённой форме — верни как есть."""


class _Phrased(BaseModel):
    items: list[str]


def _phrase_missing() -> None:
    """Дописать result_text невыполненным задачам, у которых его нет (фоном, по одному)."""
    if not _PHRASING.acquire(blocking=False):
        return
    try:
        import config
        from agent import llm
        with database.get_conn() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT id, text FROM game_tasks WHERE result_text IS NULL AND done_day IS NULL "
                "AND COALESCE(src,'')<>'plan-deleted' ORDER BY id DESC LIMIT 40")]
        if not rows:
            return
        listing = "\n".join(f"{i + 1}. {r['text']}" for i, r in enumerate(rows))
        out = llm.structured(config.agent_model(None), system=RESULT_PROMPT,
                             messages=[{"role": "user", "content": f"Задачи ({len(rows)}), верни столько же "
                                        f"формулировок в том же порядке:\n{listing}"}],
                             output_format=_Phrased, max_tokens=3000, timeout=120)
        if len(out.items) != len(rows):
            print(f"[game] формулировки задач: модель вернула {len(out.items)} из {len(rows)}")
            return
        with database.get_conn() as conn:
            for r, t in zip(rows, out.items):
                t = (t or "").strip().strip('"«»')
                conn.execute("UPDATE game_tasks SET result_text=? WHERE id=?", (t or r["text"], r["id"]))
    except Exception as e:  # noqa: BLE001 — формулировка не должна ронять доску
        print(f"[game] формулировки задач не вышли: {e}")
    finally:
        _PHRASING.release()


@router.get("/api/game/board")
def api_board(day: str | None = None) -> JSONResponse:
    try:
        sync_crm()
        with database.get_conn() as conn:
            if conn.execute("SELECT 1 FROM game_tasks WHERE result_text IS NULL AND done_day IS NULL "
                            "AND COALESCE(src,'')<>'plan-deleted' LIMIT 1").fetchone():
                threading.Thread(target=_phrase_missing, daemon=True).start()
            return JSONResponse(board(conn, day))
    except Exception as e:  # noqa: BLE001
        return _err(e, 500)


@router.post("/api/game/tick")
def api_tick(data: dict = Body(...)) -> JSONResponse:
    """Отметка действия. delta=+1 с человеком (contact_id или name/phone из Google) —
    запись в game_events; без человека — счётчик game_log. delta=−1 снимает
    event_id, если он передан, иначе последнюю запись дня по этому действию."""
    key, delta = data.get("key"), int(data.get("delta") or 0)
    with database.get_conn() as conn:
        day = data.get("day") or _today(conn)
        cid, name, phone = data.get("contact_id"), data.get("name"), data.get("phone")
        if delta > 0 and (cid or name or phone):
            if not cid and phone:   # человек из Google уже есть в CRM — связываем
                cid = _crm_by_phone(conn, phone)
            conn.execute("INSERT INTO game_events (day,key,contact_id,name,phone) VALUES (?,?,?,?,?)",
                         (day, key, cid, name, phone))
        elif delta < 0 and data.get("event_id"):
            conn.execute("DELETE FROM game_events WHERE id=?", (int(data["event_id"]),))
        elif delta < 0 and (row := conn.execute(
                "SELECT id FROM game_events WHERE day=? AND key=? ORDER BY id DESC LIMIT 1",
                (day, key)).fetchone()) and not conn.execute(
                "SELECT 1 FROM game_log WHERE day=? AND key=? AND manual>0", (day, key)).fetchone():
            conn.execute("DELETE FROM game_events WHERE id=?", (row["id"],))
        else:
            conn.execute("INSERT INTO game_log (day,key,manual) VALUES (?,?,?) "
                         "ON CONFLICT(day,key) DO UPDATE SET manual=manual+excluded.manual",
                         (day, key, delta))
        return JSONResponse(board(conn, day))


def _crm_by_phone(conn, phone: str):
    from integrations.google_contacts import phone_key
    pk = phone_key(phone or "")
    if len(pk) < 6:
        return None
    for r in conn.execute("SELECT id, phone FROM contacts WHERE phone IS NOT NULL "
                          "AND deleted_at IS NULL AND phone LIKE ?", (f"%{pk[-10:]}",)):
        if phone_key(r["phone"]) == pk:
            return r["id"]
    return None


def _tasks(conn, day: str, today: str) -> list:
    """Задачи дня. Сегодня — плюс все невыполненные с прошлых дней (перенос)."""
    rows = conn.execute(
        "SELECT t.*, COALESCE(c.name, c.person_name, t.name) pname FROM game_tasks t "
        "LEFT JOIN contacts c ON c.id=t.contact_id "
        "WHERE COALESCE(t.src,'')<>'plan-deleted' AND "
        "(t.day=? OR t.done_day=? OR (?=? AND t.day<? AND t.done_day IS NULL)) "
        "ORDER BY (t.done_day IS NOT NULL), t.day, t.id",
        (day, day, day, today, day)).fetchall()
    from web import desk_tasks
    return [{"id": r["id"], "day": r["day"], "key": r["key"], "text": r["text"],
             "result_text": r["result_text"] if "result_text" in r.keys() else None,
             "src": r["src"], "section": r["section"],
             "contact_id": r["contact_id"], "name": r["pname"], "phone": r["phone"],
             "done": bool(r["done_day"]), "carried": r["day"] < day and not r["done_day"],
             "progress": desk_tasks.progress(conn, dict(r))}
            for r in rows]


# Действие нормы по словам задачи (как подсказка в интерфейсе).
_GUESS = [(r"заявк|\bлид|познаком|прозвон", "lead"),
          (r"встреч|созвон|зум|zoom", "meet_set"), (r"презент|диагност|разбор|демо|показ", "present"),
          (r"\bкп\b|коммерческ|сч[её]т|оплат|дожим|договор|оффер|бронь", "push"),
          (r"внедр|сдать|этап|доделат|настро", "impl")]


def guess_key(conn, text: str) -> str | None:
    import re
    keys = {r["key"] for r in conn.execute("SELECT key FROM game_actions WHERE active=1")}
    for rx, k in _GUESS:
        if k in keys and re.search(rx, text, re.I):
            return k
    return None


def _guess_contact(conn, text: str):
    """«Сергей Кондратьев — оффер…» → контакт CRM, если по имени он один."""
    import re
    head = re.split(r"\s+[—–-]\s+|:", text, maxsplit=1)[0].strip()
    words = [w for w in head.split() if w[:1].isupper() and w.isalpha()]
    if not 1 <= len(words) <= 3 or len(words) != len(head.split()):
        return None, None
    sql = " AND ".join("(COALESCE(name,'')||' '||COALESCE(person_name,'')) LIKE ?" for _ in words)
    rows = conn.execute(f"SELECT id, COALESCE(name, person_name) n FROM contacts WHERE deleted_at IS NULL AND {sql} LIMIT 2",
                        [f"%{w}%" for w in words]).fetchall()
    return (rows[0]["id"], head) if len(rows) == 1 and len(words) >= 2 else (None, None)


def import_plan(conn, days: dict) -> dict:
    """План недели/дня → задачи. На каждый присланный день: новые строки
    добавляются, пропавшие из плана и ещё не сделанные удаляются, сделанные и
    добавленные руками не трогаются."""
    stat = {"added": 0, "removed": 0, "kept": 0}
    for day, items in days.items():
        have = {r["text"]: r for r in conn.execute(
            "SELECT id, text, done_day, src FROM game_tasks WHERE day=? AND src IN ('plan','plan-deleted')",
            (day,))}
        want = []
        for it in items:
            t = (it.get("text") or "").strip()
            if t and t not in want:
                want.append(t)
        sections = {(it.get("text") or "").strip(): it.get("section") for it in items}
        for t, r in have.items():
            if t not in want and not r["done_day"] and r["src"] == "plan":
                conn.execute("DELETE FROM game_tasks WHERE id=?", (r["id"],))
                stat["removed"] += 1
        for t in want:
            if t in have:
                stat["kept"] += 1
                continue
            cid, name = _guess_contact(conn, t)
            conn.execute("INSERT INTO game_tasks (day,key,text,contact_id,name,src,section) "
                         "VALUES (?,?,?,?,?,'plan',?)", (day, guess_key(conn, t), t, cid, name, sections.get(t)))
            stat["added"] += 1
    return stat


FIN_KINDS = ("need", "oblig", "debt", "owed")


def _finance(conn, month: str, cur_month: str) -> dict:
    """Баланс месяца. Новый месяц без записей — переносим незакрытое из прошлого."""
    rows = conn.execute("SELECT * FROM game_finance WHERE month=? ORDER BY kind, top DESC, sort, id",
                        (month,)).fetchall()
    if not rows and month == cur_month:
        prev = conn.execute("SELECT MAX(month) m FROM game_finance WHERE month<?", (month,)).fetchone()["m"]
        if prev:
            conn.execute("INSERT INTO game_finance (month,kind,title,amount,top,paid,sort) "
                         "SELECT ?,kind,title,amount,top,0,sort FROM game_finance WHERE month=? AND paid=0",
                         (month, prev))
            rows = conn.execute("SELECT * FROM game_finance WHERE month=? ORDER BY kind, top DESC, sort, id",
                                (month,)).fetchall()
    items = [dict(r) for r in rows]
    tot = {k: {"all": 0, "left": 0} for k in FIN_KINDS}
    for it in items:
        t = tot.get(it["kind"])
        if t is not None:
            t["all"] += it["amount"] or 0
            t["left"] += 0 if it["paid"] else (it["amount"] or 0)
    return {"items": items, "totals": tot}


@router.post("/api/game/finance")
def api_finance(data: dict = Body(...)) -> JSONResponse:
    """Добавить (без id) / изменить поля (id + title|amount|top|paid|kind) / удалить (id + delete)."""
    with database.get_conn() as conn:
        day = data.get("day") or _today(conn)
        fid = data.get("id")
        if not fid:
            title = (data.get("title") or "").strip()
            if not title or data.get("kind") not in FIN_KINDS:
                return _err(ValueError("нужно название и раздел"))
            conn.execute("INSERT INTO game_finance (month,kind,title,amount,top) VALUES (?,?,?,?,?)",
                         (data.get("month") or day[:7], data["kind"], title,
                          int(data.get("amount") or 0), 1 if data.get("top") else 0))
        elif data.get("delete"):
            conn.execute("DELETE FROM game_finance WHERE id=?", (int(fid),))
        elif data.get("order"):   # перетащили: новый раздел + порядок строк в нём
            if data.get("kind") in FIN_KINDS:
                conn.execute("UPDATE game_finance SET kind=? WHERE id=?", (data["kind"], int(fid)))
            for i, x in enumerate(data["order"]):
                conn.execute("UPDATE game_finance SET sort=? WHERE id=?", (i, int(x)))
        else:
            for col in ("title", "amount", "top", "paid", "kind"):
                if col in data:
                    val = data[col]
                    if col in ("amount", "top", "paid"):
                        val = int(val or 0)
                    elif col == "kind" and val not in FIN_KINDS:
                        continue
                    conn.execute(f"UPDATE game_finance SET {col}=? WHERE id=?", (val, int(fid)))
        return JSONResponse(board(conn, day))


@router.post("/api/game/task")
def api_task(data: dict = Body(...)) -> JSONResponse:
    """Добавить (без id), выполнить/вернуть (id + done), изменить действие (id + key)
    или удалить (id + delete) задачу. Выполнение = отметка действия с этим человеком."""
    with database.get_conn() as conn:
        day = data.get("day") or _today(conn)
        tid = data.get("id")
        if not tid:
            text = (data.get("text") or "").strip()
            if not text:
                return _err(ValueError("пустая задача"))
            cid, phone = data.get("contact_id"), data.get("phone")
            if not cid and phone:
                cid = _crm_by_phone(conn, phone)
            conn.execute("INSERT INTO game_tasks (day,key,text,contact_id,name,phone) VALUES (?,?,?,?,?,?)",
                         (day, data.get("key") or None, text, cid, data.get("name"), phone))
            return JSONResponse(board(conn, day))
        t = conn.execute("SELECT * FROM game_tasks WHERE id=?", (int(tid),)).fetchone()
        if not t:
            return _err(ValueError("задача не найдена"), 404)
        if data.get("delete"):
            if t["event_id"]:
                conn.execute("DELETE FROM game_events WHERE id=?", (t["event_id"],))
            if t["src"] == "plan":   # задачу из БМП прячем, чтобы следующая загрузка её не вернула
                conn.execute("UPDATE game_tasks SET src='plan-deleted', event_id=NULL WHERE id=?", (t["id"],))
            else:
                conn.execute("DELETE FROM game_tasks WHERE id=?", (t["id"],))
        elif "key" in data and "done" not in data:
            conn.execute("UPDATE game_tasks SET key=? WHERE id=?", (data.get("key") or None, t["id"]))
            if t["event_id"]:
                conn.execute("UPDATE game_events SET key=? WHERE id=?", (data.get("key"), t["event_id"]))
        elif data.get("done") and not t["done_day"]:
            ev = None
            if t["key"]:
                ev = conn.execute("INSERT INTO game_events (day,key,contact_id,name,phone) VALUES (?,?,?,?,?)",
                                  (day, t["key"], t["contact_id"], t["name"], t["phone"])).lastrowid
            conn.execute("UPDATE game_tasks SET done_day=?, event_id=? WHERE id=?", (day, ev, t["id"]))
        elif not data.get("done") and t["done_day"]:
            if t["event_id"]:
                conn.execute("DELETE FROM game_events WHERE id=?", (t["event_id"],))
            conn.execute("UPDATE game_tasks SET done_day=NULL, event_id=NULL WHERE id=?", (t["id"],))
        return JSONResponse(board(conn, day))


_gbook = {"at": 0.0, "rows": None, "err": None}


def _google_book() -> list:
    """Адресная книга Google (тот же токен, что у импорта). Держим 30 минут."""
    if _gbook["rows"] is not None and time.time() - _gbook["at"] < 1800:
        return _gbook["rows"]
    from integrations import google_contacts as gc
    try:
        rows = gc.read_contacts()
        _gbook.update(at=time.time(), rows=rows, err=None)
    except Exception as e:  # noqa: BLE001 — не подключено / протух токен
        _gbook.update(at=time.time(), rows=[], err=str(e)[:200])
    return _gbook["rows"]


@router.get("/api/game/people")
def api_people(q: str = "") -> JSONResponse:
    """Поиск человека для отметки: CRM + Google Контакты. Пусто — последние диалоги."""
    from integrations.google_contacts import compact, phone_key
    q = (q or "").strip()
    out = []
    with database.get_conn() as conn:
        if q:
            like = f"%{q}%"
            digits = "".join(ch for ch in q if ch.isdigit())
            rows = conn.execute(
                "SELECT id, name, person_name, phone, username, city, status FROM contacts "
                "WHERE deleted_at IS NULL AND (name LIKE ? OR person_name LIKE ? OR username LIKE ? "
                "OR tg_name LIKE ?" + (" OR phone LIKE ?" if len(digits) >= 4 else "") + ") "
                "ORDER BY updated_at DESC LIMIT 12",
                (like, like, like, like) + ((f"%{digits}%",) if len(digits) >= 4 else ())).fetchall()
        else:
            rows = conn.execute(
                "SELECT c.id, c.name, c.person_name, c.phone, c.username, c.city, c.status "
                "FROM contacts c JOIN (SELECT contact_id, MAX(id) mid FROM messages "
                "GROUP BY contact_id ORDER BY mid DESC LIMIT 12) m ON m.contact_id=c.id "
                "WHERE c.deleted_at IS NULL ORDER BY m.mid DESC").fetchall()
        crm_phones = set()
        for r in rows:
            crm_phones.add(phone_key(r["phone"] or ""))
            out.append({"src": "crm", "contact_id": r["id"],
                        "name": r["name"] or r["person_name"] or r["username"] or f"#{r['id']}",
                        "sub": " · ".join(x for x in [r["phone"], r["username"] and "@" + r["username"].lstrip("@"),
                                                     r["city"], r["status"]] if x)})
    gerr = None
    if q and len(q) >= 2:
        book = _google_book()
        gerr = _gbook["err"]
        cq = compact(q)
        dq = "".join(ch for ch in q if ch.isdigit())
        n = 0
        for p in book:
            hay = compact(" ".join([p.get("name") or ""] + (p.get("aliases") or [])))
            if cq in hay or (len(dq) >= 4 and any(dq in ph for ph in p.get("phones") or [])):
                ph = (p.get("phones") or [""])[0]
                if ph and ph in crm_phones:
                    continue
                out.append({"src": "google", "name": p.get("name") or ph, "phone": ph,
                            "sub": " · ".join(x for x in [ph, ", ".join(p.get("groups") or [])] if x)})
                n += 1
                if n >= 12:
                    break
    return JSONResponse({"items": out, "google_error": gerr})


@router.post("/api/game/reflection")
def api_reflection(data: dict = Body(...)) -> JSONResponse:
    with database.get_conn() as conn:
        day = data.get("day") or _today(conn)
        try:
            money = int(str(data.get("money_in") or 0).replace(" ", "").replace(" ", "") or 0)
        except ValueError:
            return _err(ValueError("Деньги — числом, например 49000"))
        conn.execute(
            "INSERT INTO game_reflection (day,money_in,income,better,tomorrow,ts) "
            "VALUES (?,?,?,?,?,datetime('now')) ON CONFLICT(day) DO UPDATE SET "
            "money_in=excluded.money_in, income=excluded.income, better=excluded.better, "
            "tomorrow=excluded.tomorrow, ts=excluded.ts",
            (day, money, data.get("income") or "", data.get("better") or "",
             data.get("tomorrow") or ""))
        return JSONResponse(board(conn, day))


# ── Джарвис: итоги дня из Telegram (вход по ключу, см. /jarvis/ в app.py) ─────

@router.get("/jarvis/game/today")
def jarvis_today() -> JSONResponse:
    """Коротко для Джарвиса: какой сейчас игровой день, заполнены ли итоги, когда напоминать."""
    with database.get_conn() as conn:
        # Джарвис спрашивает каждые 5 минут: пока он на связи, вечернее напоминание шлёт он (с кнопкой)
        database.set_setting(conn, "jarvis_seen", str(int(time.time())))
        now = _now_local(conn)
        day = now.strftime("%Y-%m-%d")
        b = board(conn, day)
        return JSONResponse({
            "day": day, "now": now.strftime("%H:%M"),
            "evening": database.get_setting(conn, "game_tg_evening", "20:30") or "20:30",
            "reflection": b["reflection"], "points": b["points"], "norm": b["norm"],
            "closed": b["closed"], "streak": b["streak"],
            "actions": [{"title": a["title"], "total": a["total"], "target": a["daily_target"]}
                        for a in b["actions"] if a["daily_target"] or a["total"]],
            "money": b["money"], "money_goal": b["plan"]["money_goal"],
        })


@router.post("/jarvis/game/reflection")
def jarvis_reflection(data: dict = Body(...)) -> JSONResponse:
    r = api_reflection(data)
    if r.status_code != 200:
        return r
    return jarvis_today() if not data.get("day") else JSONResponse({"ok": True, "day": data["day"]})


@router.post("/jarvis/notify_dm")
async def jarvis_notify_dm(data: dict = Body(...)) -> JSONResponse:
    """Напоминание Джарвиса — в личку Василию от служебного аккаунта (22.12.2026).

    Василий почти не заходит в чат бота Джарвиса, а личку видит всегда, поэтому события
    календаря и напоминания дублируются туда. Получатель ТОЛЬКО он: тот же один номер
    (988, notify_critical_target), что и у тревог сторожей, никаких третьих лиц.
    Отправитель — служебный аккаунт из notify_sender_account_id. Без паузы по ключу:
    каждое напоминание должно дойти."""
    from channels import notify
    text = str(data.get("text") or "").strip()
    if not text:
        return JSONResponse({"error": "пустой текст"}, status_code=400)
    with database.get_conn() as conn:
        sender_id, _ = notify._owner_route(conn, None)
        target = (database.get_setting(conn, notify.CRITICAL_TARGET_SETTING, "") or "").strip() \
            or notify.CRITICAL_TARGET_DEFAULT
    if not sender_id:
        return JSONResponse({"error": "не настроен служебный аккаунт (notify_sender_account_id)"},
                            status_code=503)
    try:
        await notify._send_to_owner(sender_id, target, text[:3500], "Джарвис: напоминание", 0)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e)[:200]}, status_code=500)
    # WhatsApp: тот же текст на личный номер владельца (913) с живого собственного
    # номера (по умолчанию 988). Через очередь моста, без записи в CRM (contact_id=0).
    wa_queued = False
    try:
        with database.get_conn() as conn:
            wa_to = database.get_setting(conn, "jarvis_dm_wa_target", "") or "+79137876067"
            wa_from = int(database.get_setting(conn, "jarvis_dm_wa_sender_id", "") or 5)
            digits = "".join(ch for ch in wa_to if ch.isdigit())
            acc = conn.execute("SELECT wa_state FROM accounts WHERE id=?", (wa_from,)).fetchone()
            if acc and acc["wa_state"] == "open" and len(digits) >= 10:
                conn.execute(
                    "INSERT INTO wa_outbox (campaign_id, contact_id, account_id, phone, parts, is_test) "
                    "VALUES (NULL,0,?,?,?,1)",
                    (wa_from, digits, json.dumps([text[:3500]], ensure_ascii=False)))
                wa_queued = True
    except Exception:  # noqa: BLE001
        pass
    return JSONResponse({"ok": True, "wa_queued": wa_queued})


@router.post("/api/game/month")
def api_month(data: dict = Body(...)) -> JSONResponse:
    month = data.get("month")
    if not month or len(month) != 7:
        return _err(ValueError("month = YYYY-MM"))
    goals = data.get("goals") or []
    for g in goals:
        g.pop("crm_won", None)
        g.pop("got", None)
    with database.get_conn() as conn:
        conn.execute(
            "INSERT INTO game_month (month,money_goal,goals,note,updated_at) "
            "VALUES (?,?,?,?,datetime('now')) ON CONFLICT(month) DO UPDATE SET "
            "money_goal=excluded.money_goal, goals=excluded.goals, note=excluded.note, "
            "updated_at=excluded.updated_at",
            (month, int(data.get("money_goal") or 0), json.dumps(goals, ensure_ascii=False),
             data.get("note") or ""))
        return JSONResponse(board(conn, data.get("day")))


@router.post("/api/game/actions")
def api_actions(data: dict = Body(...)) -> JSONResponse:
    """Правка нормы дня: [{key,title,block,daily_target,points,crm_stages,active}]."""
    with database.get_conn() as conn:
        for i, a in enumerate(data.get("actions") or []):
            key = (a.get("key") or "").strip() or f"a{int(time.time()*1000)}{i}"
            conn.execute(
                "INSERT INTO game_actions (key,title,block,daily_target,points,crm_stages,sort_order,active) "
                "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET title=excluded.title, "
                "block=excluded.block, daily_target=excluded.daily_target, points=excluded.points, "
                "crm_stages=excluded.crm_stages, sort_order=excluded.sort_order, active=excluded.active",
                (key, a.get("title") or "Действие", a.get("block") or "sales",
                 int(a.get("daily_target") or 0), int(a.get("points") or 0),
                 a.get("crm_stages") or None, i, 1 if a.get("active", 1) else 0))
        return JSONResponse(board(conn, data.get("day")))


# ── Telegram: утро и вечер ───────────────────────────────────────────────────

def _send_owner(conn, text: str) -> bool:
    token = (os.environ.get("TG_BOT_TOKEN") or "").strip()
    chat = (os.environ.get("OWNER_CHAT_ID") or "").strip() or \
        (database.get_setting(conn, "owner_bot_chat_id", "") or "").strip()
    if not token or not chat:
        return False
    body = json.dumps({"chat_id": chat, "text": text[:4000],
                       "disable_web_page_preview": True}).encode()
    req = Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body,
                  headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=20) as r:
        return bool(json.loads(r.read()).get("ok"))


def _fmt(n) -> str:
    return f"{int(n or 0):,}".replace(",", " ")


def _pts(x) -> str:
    return f"{x:g}".replace(".", ",")


def morning_text(b: dict) -> str:
    link = f"{(config.PUBLIC_URL or '').rstrip('/')}/#game"
    m, plan = b["money"], b["plan"]
    lines = [f"Рабочий стол · {b['day']}"]
    p = b.get("prev_reflection")
    if p and p.get("tomorrow"):
        lines.append(f"\nРешение на сегодня: {p['tomorrow']}")
    if p and p.get("better"):
        lines.append(f"Что улучшить: {p['better']}")
    if plan["money_goal"]:
        gap = f"отставание {_fmt(m['gap'])} ₽" if m["gap"] > 0 else "по графику"
        lines.append(f"\nДеньги месяца: {_fmt(m['in'])} из {_fmt(plan['money_goal'])} ₽ ({gap}). "
                     f"Нужно в день: {_fmt(m['per_day_needed'])} ₽")
    for g in plan["goals"]:
        lines.append(f"  {g.get('title')}: {g['got']} из {g.get('count') or 1}")
    lines.append(f"Дисциплина: {b['closed_days']} из {b['work_days']} дн., серия {b['streak']}")
    open_tasks = [t for t in b.get("tasks") or [] if not t["done"]]
    if open_tasks:
        lines.append("\nЗадачи на сегодня:")
        for t in open_tasks:
            lines.append(f"  {t['text']}" + (" (перенос)" if t["carried"] else ""))
    lines.append(f"\nПлан дня ({_pts(b['norm'])} баллов):")
    for a in b["actions"]:
        if a["daily_target"]:
            lines.append(f"  {a['title']} — {a['daily_target']}")
    lines.append(f"\n{link}")
    return "\n".join(lines)


def evening_text(b: dict) -> str:
    link = f"{(config.PUBLIC_URL or '').rstrip('/')}/#game"
    done = "день закрыт" if b["closed"] else "норма не выполнена"
    lines = [f"Итоги дня · {_pts(b['points'])} из {_pts(b['norm'])} баллов · {done}"]
    for a in b["actions"]:
        if a["daily_target"] or a["total"]:
            lines.append(f"  {a['title']}: {a['total']} из {a['daily_target']}")
    lines += ["", "Заполните итоги дня (2 минуты): деньги на руки, что сделано для роста дохода, "
              "что улучшить, главное на завтра.", link]
    return "\n".join(lines)


def _tick_telegram() -> None:
    with database.get_conn() as conn:
        if (database.get_setting(conn, "game_tg_on", "1") or "1") != "1":
            return
        now = _now_local(conn)
        day = now.strftime("%Y-%m-%d")
        hm = now.strftime("%H:%M")
        morning = database.get_setting(conn, "game_tg_morning", "08:30") or "08:30"
        evening = database.get_setting(conn, "game_tg_evening", "20:30") or "20:30"
        # окно утра — до полудня: после рестарта сервера вечером «доброе утро» не нужно
        if morning <= hm < "12:00" and database.get_setting(conn, "game_sent_morning", "") != day:
            database.set_setting(conn, "game_sent_morning", day)
            _send_owner(conn, morning_text(board(conn, day)))
        if hm >= evening and database.get_setting(conn, "game_sent_evening", "") != day:
            database.set_setting(conn, "game_sent_evening", day)
            b = board(conn, day)
            try:
                jarvis_alive = time.time() - int(database.get_setting(conn, "jarvis_seen", "0") or 0) < 20 * 60
            except ValueError:
                jarvis_alive = False
            # Джарвис сам пришлёт итоги с кнопкой «Заполнить» — без дубля в тот же чат
            if not b["reflection"] and not jarvis_alive:
                _send_owner(conn, evening_text(b))


def _worker() -> None:
    while True:
        try:
            sync_crm()
            if sys.platform.startswith("linux"):   # шлёт только боевой сервер, не локальная копия
                _tick_telegram()
        except Exception as e:  # noqa: BLE001
            print(f"[game] {e}")
        time.sleep(60)


try:
    ensure_schema()
except Exception as e:  # noqa: BLE001 — нет базы (тесты/импорт без данных)
    print(f"[game] schema: {e}")

if os.environ.get("AXIOM_GAME_WORKER", "1") == "1":
    threading.Thread(target=_worker, daemon=True, name="game-worker").start()
