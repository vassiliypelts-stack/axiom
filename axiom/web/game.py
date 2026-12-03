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


def _day_board(actions, auto, manual, day) -> dict:
    items, pts, norm, delivery_ok = [], 0, 0, True
    for a in actions:
        stages = [s.strip() for s in (a["crm_stages"] or "").split(",") if s.strip()]
        au = sum(auto.get((day, s), 0) for s in stages)
        ma = manual.get((day, a["key"]), 0)
        total = max(0, au + ma)
        pts += total * a["points"]
        norm += a["daily_target"] * a["points"]
        if a["block"] == "delivery" and total < a["daily_target"]:
            delivery_ok = False
        items.append({**a, "auto": au, "manual": ma, "total": total})
    closed = delivery_ok and pts >= norm and norm > 0
    return {"items": items, "points": pts, "norm": norm,
            "delivery_ok": delivery_ok, "closed": closed}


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
    today_b = _day_board(actions, auto, manual, day)

    streak, d = 0, datetime.strptime(day, "%Y-%m-%d")
    if not today_b["closed"]:
        d -= timedelta(days=1)            # сегодня ещё не вечер — серию не рвём
    while d.strftime("%Y-%m-%d") >= hist_from:
        ds = d.strftime("%Y-%m-%d")
        if d.weekday() == 6:              # воскресенье — выходной, серию не рвёт
            d -= timedelta(days=1)
            continue
        if not _day_board(actions, auto, manual, ds)["closed"]:
            break
        streak += 1
        d -= timedelta(days=1)

    month_pts, closed_days, cal = 0, 0, []
    dd = datetime.strptime(m_from, "%Y-%m-%d")
    while dd.strftime("%Y-%m-%d") <= m_to:
        ds = dd.strftime("%Y-%m-%d")
        b = _day_board(actions, auto, manual, ds)
        month_pts += b["points"]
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
        "level": _level(month_pts), "calendar": cal,
        "plan": {"money_goal": money_goal, "goals": goals,
                 "note": mrow["note"] if mrow else "", "set": bool(mrow)},
        "money": {"in": money_in, "pace": pace, "gap": pace - money_in,
                  "per_day_needed": max(0, round((money_goal - money_in) / left_days))},
        "reflection": refl.get(day), "prev_reflection": dict(prev) if prev else None,
        "pipelines": [dict(r) for r in conn.execute("SELECT id, name FROM pipelines ORDER BY id")],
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


@router.get("/api/game/board")
def api_board(day: str | None = None) -> JSONResponse:
    try:
        sync_crm()
        with database.get_conn() as conn:
            return JSONResponse(board(conn, day))
    except Exception as e:  # noqa: BLE001
        return _err(e, 500)


@router.post("/api/game/tick")
def api_tick(data: dict = Body(...)) -> JSONResponse:
    """Ручная отметка действия: delta = +1 / −1."""
    key, delta = data.get("key"), int(data.get("delta") or 0)
    with database.get_conn() as conn:
        day = data.get("day") or _today(conn)
        conn.execute("INSERT INTO game_log (day,key,manual) VALUES (?,?,?) "
                     "ON CONFLICT(day,key) DO UPDATE SET manual=manual+excluded.manual",
                     (day, key, delta))
        return JSONResponse(board(conn, day))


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


def morning_text(b: dict) -> str:
    link = f"{(config.PUBLIC_URL or '').rstrip('/')}/#game"
    lines = [f"☀️ Игра дня · {b['day']}",
             f"Серия: {b['streak']} 🔥 · уровень {b['level']['num']} «{b['level']['name']}» · "
             f"{b['month_points']} очков за месяц"]
    p = b.get("prev_reflection")
    if p:
        if p.get("better"):
            lines.append(f"\n📌 Вчера понял: {p['better']}")
        if p.get("tomorrow"):
            lines.append(f"🎯 Решил на сегодня: {p['tomorrow']}")
    m = b["money"]
    if b["plan"]["money_goal"]:
        lines.append(f"\n💰 Месяц: {_fmt(m['in'])} из {_fmt(b['plan']['money_goal'])} ₽ "
                     f"(по графику {_fmt(m['pace'])}). Нужно в день: {_fmt(m['per_day_needed'])} ₽")
    for g in b["plan"]["goals"]:
        lines.append(f"  {'✅' if g['got'] >= (g.get('count') or 1) else '⬜'} {g.get('title')} — "
                     f"{g['got']}/{g.get('count') or 1}")
    lines.append(f"\nНорма дня ({b['norm']} очков):")
    for a in b["actions"]:
        if a["daily_target"]:
            lines.append(f"  • {a['title']} — {a['daily_target']}")
    lines.append(f"\n{link}")
    return "\n".join(lines)


def evening_text(b: dict) -> str:
    link = f"{(config.PUBLIC_URL or '').rstrip('/')}/#game"
    done = "✅ день закрыт" if b["closed"] else "⏳ норма не добрана"
    lines = [f"🌙 Итог дня · {b['points']}/{b['norm']} очков · {done}"]
    for a in b["actions"]:
        if a["daily_target"] or a["total"]:
            lines.append(f"  {'✅' if a['total'] >= a['daily_target'] else '▫️'} {a['title']}: "
                         f"{a['total']}/{a['daily_target']}")
    lines += ["", "Заполни рефлексию (2 минуты):",
              "1. Сколько денег положил в карман?",
              "2. Что сделал для роста дохода?",
              "3. Что мог сделать лучше?", link]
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
            if not b["reflection"]:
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
