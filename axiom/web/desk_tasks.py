"""«▶ Старт» у задачи рабочего стола: агент пишет человеку из задачи и ведёт диалог.

ЗАЧЕМ. В «Задачах на сегодня» стоят живые люди: «Олег Григорьев — назначить созвон».
Раньше задача была галочкой: написать человеку Василий шёл сам. Теперь у задачи кнопка
«Старт»: комментарий (что нужно от человека), мессенджер (Telegram / WhatsApp) и номер,
агент готовит первое сообщение, Василий правит и отправляет, дальше агент ведёт диалог
сам. Под задачей видно, как идёт: написал → ответил → готов к встрече → выполнено.

КАК УСТРОЕНО. Все такие диалоги идут через одну видимую кампанию «Ежедневные встречи и
продажи» (раздел «Кампании»). Не обход правил, а их соблюдение: на «родных» номерах агент
отвечает только тем, кому написала кампания, где номер стоит в команде (listener.
_should_reply). Человек попадает в кампанию ТОЛЬКО по кнопке «Старт»: сегмент кампании
служебный (DESK_TAG), рассылка по базе из неё не уходит.

ВСТРЕЧА — ВРУЧНУЮ. Сценарий агента: человек готов встретиться — время не назначает,
говорит «сверюсь с календарём и вернусь», отмечает горячий лид (hot). Дальше штатно:
notify_hot шлёт Василию личку, hot_since ставит бота на паузу, время Василий согласует
сам в «Диалогах». Календарь и окна для встреч — следующим шагом.

Комментарий задачи кладётся в contacts.agent_context — агент читает его в персональной
части промпта как «контекст общения с этим человеком» (agent.generate_reply).
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

from db import database

router = APIRouter()

DESK_NAME = "Ежедневные встречи и продажи"
DESK_TAG = "__desk_tasks__"          # служебный сегмент: в нём никого нет, рассылка не идёт
DEFAULT_TEAM = (3, 4, 5, 6, 9352)    # родные номера 702/913/988/967 и WA-номер 989
DESK_PROMPT = """Ты пишешь от имени Василия Пельца — предпринимателя, который ведёт проекты по ИИ-внедрению, лидогенерации и недвижимости. Собеседник — ЗНАКОМЫЙ Василия: клиент, партнёр или тёплый контакт, не холодный лид. Пиши как сам Василий в личке: коротко, по-человечески, на «вы», если в переписке не было «ты».

ЦЕЛЬ РАЗГОВОРА каждый раз своя — она в «КОНТЕКСТЕ ОБЩЕНИЯ С ЭТИМ ЧЕЛОВЕКОМ» (комментарий Василия к задаче). Держись её. Опирайся на прошлую переписку: не здоровайся заново, если разговор уже шёл, не повторяй уже сказанное.

ВСТРЕЧА И СОЗВОН: время сам НЕ назначай и не предлагай конкретные слоты. Как только человек готов встретиться или созвониться — ответь коротко: «Отлично, сверюсь с календарём и вернусь с временем» и отметь hot=true. Дальше Василий подключится сам.

Не выдумывай цены, сроки, факты и договорённости, которых нет в переписке или в комментарии. Не знаешь — скажи, что уточнишь. Отказ или «не сейчас» — поблагодари и не дожимай. 1–2 короткие реплики, один вопрос максимум."""


def _now() -> str:
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")


def ensure_schema(conn) -> None:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(game_tasks)")}
    for col, typ in (("channel", "TEXT"), ("account_id", "INTEGER"), ("comment", "TEXT"),
                     ("started_at", "TEXT"), ("campaign_id", "INTEGER"), ("start_error", "TEXT")):
        if col not in cols:
            conn.execute(f"ALTER TABLE game_tasks ADD COLUMN {col} {typ}")


def desk_campaign(conn) -> dict:
    """Кампания рабочего стола; нет — создаём (запущенной, с родными номерами в команде)."""
    r = conn.execute("SELECT * FROM campaigns WHERE audience_tag=? ORDER BY id LIMIT 1", (DESK_TAG,)).fetchone()
    if r:
        return dict(r)
    cid = conn.execute(
        "INSERT INTO campaigns (name, product, audience_tag, channel, daily_limit, message_template, "
        "agent_prompt, tg_verified_only, status, work_hours_tz, work_hours_start, work_hours_end) "
        "VALUES (?,?,?,?,?,?,?,0,'running','Asia/Almaty','09:00','21:00')",
        (DESK_NAME, "Задачи рабочего стола", DESK_TAG, "telegram,whatsapp", 50,
         "{greeting}, {name}!", DESK_PROMPT)).lastrowid
    have = {x["id"] for x in conn.execute(
        f"SELECT id FROM accounts WHERE id IN ({','.join('?' * len(DEFAULT_TEAM))})", DEFAULT_TEAM)}
    for a in DEFAULT_TEAM:
        if a in have:
            conn.execute("INSERT OR IGNORE INTO campaign_accounts (campaign_id, account_id, daily_limit) "
                         "VALUES (?,?,50)", (cid, a))
    return dict(conn.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone())


def _team(conn, cid: int) -> list[dict]:
    from channels import listener
    out = []
    for a in conn.execute(
            "SELECT a.id, a.label, a.tg_name, a.phone, a.username, COALESCE(a.wa_authed,0) wa "
            "FROM campaign_accounts ca JOIN accounts a ON a.id=ca.account_id "
            "WHERE ca.campaign_id=? ORDER BY a.id", (cid,)):
        out.append({"id": a["id"], "label": a["label"] or a["tg_name"] or a["phone"],
                    "phone": a["phone"], "tg": a["id"] in listener.CLIENTS, "wa": bool(a["wa"])})
    return out


def _contact(conn, task) -> dict | None:
    """Контакт задачи. Человек из Google без карточки — заводим карточку по телефону."""
    if task["contact_id"]:
        r = conn.execute("SELECT * FROM contacts WHERE id=?", (task["contact_id"],)).fetchone()
        return dict(r) if r else None
    if not task["phone"]:
        return None
    cid = conn.execute("INSERT INTO contacts (name, phone, source, status) VALUES (?,?, 'desk', 'new')",
                       (task["name"] or task["phone"], task["phone"])).lastrowid
    conn.execute("UPDATE game_tasks SET contact_id=? WHERE id=?", (cid, task["id"]))
    return dict(conn.execute("SELECT * FROM contacts WHERE id=?", (cid,)).fetchone())


def _last_account(conn, contact_id: int, channel: str | None = None) -> int | None:
    sql = "SELECT account_id FROM messages WHERE contact_id=? AND account_id IS NOT NULL"
    params: list = [contact_id]
    if channel == "whatsapp":
        sql += " AND channel='whatsapp'"
    elif channel == "telegram":
        sql += " AND COALESCE(channel,'telegram')<>'whatsapp'"
    r = conn.execute(sql + " ORDER BY id DESC LIMIT 1", params).fetchone()
    return r["account_id"] if r else None


# ------------------------------------------------------------------ API -----
@router.get("/api/desk/start_info")
def start_info(task_id: int) -> JSONResponse:
    """Что показать в окне «Старт»: человек, где с ним уже говорили, команда номеров."""
    with database.get_conn() as conn:
        ensure_schema(conn)
        t = conn.execute("SELECT * FROM game_tasks WHERE id=?", (task_id,)).fetchone()
        if not t:
            return JSONResponse({"error": "задача не найдена"}, status_code=404)
        camp = desk_campaign(conn)
        c = _contact(conn, t)
        if not c:
            return JSONResponse({"error": "в задаче нет человека: отметьте его через @"}, status_code=400)
        last_tg, last_wa = _last_account(conn, c["id"], "telegram"), _last_account(conn, c["id"], "whatsapp")
        recent = [dict(m) for m in conn.execute(
            "SELECT direction, text, ts, channel FROM messages WHERE contact_id=? ORDER BY id DESC LIMIT 6",
            (c["id"],))][::-1]
        return JSONResponse({
            "task": {"id": t["id"], "text": t["text"], "comment": t["comment"] or ""},
            "contact": {"id": c["id"], "name": c.get("name") or c.get("person_name"), "phone": c.get("phone"),
                        "username": c.get("username"), "tg_ok": bool(c.get("username") or c.get("tg_user_id") or c.get("phone")),
                        "wa_ok": bool(c.get("phone")) and (c.get("has_wa") or "") != "no"},
            "campaign": {"id": camp["id"], "name": camp["name"]},
            "team": _team(conn, camp["id"]),
            "default": {"channel": t["channel"] or ("whatsapp" if last_wa and not last_tg else "telegram"),
                        "telegram": last_tg, "whatsapp": last_wa},
            "recent": recent,
        })


@router.post("/api/desk/draft")
def draft(data: dict = Body(...)) -> JSONResponse:
    """Черновик первого сообщения: сценарий кампании + комментарий + прошлая переписка."""
    import config
    from agent import llm
    with database.get_conn() as conn:
        ensure_schema(conn)
        t = conn.execute("SELECT * FROM game_tasks WHERE id=?", (int(data["task_id"]),)).fetchone()
        if not t:
            return JSONResponse({"error": "задача не найдена"}, status_code=404)
        camp = desk_campaign(conn)
        c = _contact(conn, t)
        if not c:
            return JSONResponse({"error": "в задаче нет человека"}, status_code=400)
        hist = [dict(m) for m in conn.execute(
            "SELECT direction, text, ts FROM messages WHERE contact_id=? ORDER BY id DESC LIMIT 20",
            (c["id"],))][::-1]
    name = c.get("person_name") or c.get("name") or ""
    lines = "\n".join(f"{'Василий' if m['direction'] == 'out' else name or 'Он'} ({(m['ts'] or '')[:10]}): {m['text']}"
                      for m in hist) or "(переписки ещё не было)"
    user = (f"Задача Василия: {t['text']}\nКомментарий Василия (цель): {data.get('comment') or '—'}\n"
            f"Мессенджер: {data.get('channel') or 'telegram'}\nСобеседник: {name}\n\n"
            f"Прошлая переписка:\n{lines}\n\n"
            "Напиши ПЕРВОЕ сообщение, с которого Василий начнёт этот разговор сейчас. 1–3 коротких "
            "строки, каждая строка — отдельное сообщение. Только сам текст, без кавычек и пояснений.")
    try:
        text = llm.text(config.agent_model(camp["id"]), system=camp["agent_prompt"] or DESK_PROMPT,
                        messages=[{"role": "user", "content": user}], max_tokens=400)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"агент не ответил: {e}"}, status_code=502)
    return JSONResponse({"text": (text or "").replace("**", "").strip()})


async def _tg_send(acc_id: int, row: dict, parts: list[str]) -> tuple[int, list[int]]:
    from channels import listener
    from channels.telegram import _resolve_entity, _send_parts
    client = listener.CLIENTS[acc_id]
    ent = await _resolve_entity(client, row)
    ids = await _send_parts(client, ent, parts)
    return int(ent.id), ids


@router.post("/api/desk/start")
def start(data: dict = Body(...)) -> JSONResponse:
    """Отправить первое сообщение и передать диалог агенту."""
    text = (data.get("text") or "").strip()
    channel = data.get("channel") or "telegram"
    acc_id = int(data.get("account_id") or 0)
    comment = (data.get("comment") or "").strip()
    if not text:
        return JSONResponse({"error": "пустое сообщение"}, status_code=400)
    if not acc_id:
        return JSONResponse({"error": "не выбран номер"}, status_code=400)
    parts = [p.strip() for p in text.splitlines() if p.strip()]
    with database.get_conn() as conn:
        ensure_schema(conn)
        t = conn.execute("SELECT * FROM game_tasks WHERE id=?", (int(data["task_id"]),)).fetchone()
        if not t:
            return JSONResponse({"error": "задача не найдена"}, status_code=404)
        camp = desk_campaign(conn)
        c = _contact(conn, t)
        if not c:
            return JSONResponse({"error": "в задаче нет человека"}, status_code=400)
        if not conn.execute("SELECT 1 FROM campaign_accounts WHERE campaign_id=? AND account_id=?",
                            (camp["id"], acc_id)).fetchone():
            return JSONResponse({"error": "этого номера нет в команде кампании «%s»" % camp["name"]}, status_code=400)
        # Контекст для агента и снятие старых пауз: разговор начинается заново по этой задаче.
        ctx = f"Задача с рабочего стола ({datetime.now():%d.%m}): {t['text']}." + (f" Цель: {comment}" if comment else "")
        conn.execute("UPDATE contacts SET agent_context=?, hot_since=NULL WHERE id=?", (ctx, c["id"]))
        conn.execute("DELETE FROM campaign_paused_contacts WHERE campaign_id=? AND contact_id=?",
                     (camp["id"], c["id"]))
    if channel == "whatsapp":
        if not c.get("phone"):
            return JSONResponse({"error": "у человека нет телефона для WhatsApp"}, status_code=400)
        with database.get_conn() as conn:
            # Ручной старт оператором: без зазора между рассылками (is_test=1 — «быстро»).
            conn.execute("INSERT INTO wa_outbox (campaign_id, contact_id, account_id, phone, parts, is_test) "
                         "VALUES (?,?,?,?,?,1)", (camp["id"], c["id"], acc_id, c["phone"],
                                                  json.dumps(parts, ensure_ascii=False)))
    else:
        from channels import listener
        if acc_id not in listener.CLIENTS or listener._LOOP is None:
            return JSONResponse({"error": "слушатель не держит этот номер в Telegram"}, status_code=502)
        try:
            uid, ids = asyncio.run_coroutine_threadsafe(_tg_send(acc_id, c, parts), listener._LOOP).result(timeout=120)
        except Exception as e:  # noqa: BLE001
            with database.get_conn() as conn:
                conn.execute("UPDATE game_tasks SET start_error=? WHERE id=?", (f"{type(e).__name__}: {e}"[:300], t["id"]))
            return JSONResponse({"error": f"не ушло в Telegram: {type(e).__name__}: {e}"}, status_code=502)
        with database.get_conn() as conn:
            conn.execute("UPDATE contacts SET tg_user_id=COALESCE(tg_user_id, ?) WHERE id=?", (uid, c["id"]))
            database.add_message(conn, c["id"], "out", "\n".join(parts), intent=None, account_id=acc_id,
                                 tg_msg_ids=ids)
    with database.get_conn() as conn:
        conn.execute("INSERT INTO campaign_contacts (campaign_id, contact_id, account_id, sent_at) "
                     "VALUES (?,?,?,datetime('now')) ON CONFLICT(campaign_id, contact_id) "
                     "DO UPDATE SET account_id=excluded.account_id, sent_at=excluded.sent_at",
                     (camp["id"], c["id"], acc_id))
        conn.execute("UPDATE game_tasks SET channel=?, account_id=?, comment=?, started_at=?, "
                     "campaign_id=?, start_error=NULL WHERE id=?",
                     (channel, acc_id, comment, _now(), camp["id"], t["id"]))
    return JSONResponse({"ok": True, "queued": channel == "whatsapp"})


# ------------------------------------------------------- прогресс задачи -----
def progress(conn, task: dict) -> dict | None:
    """Шаги задачи после «Старта»: написал → ответил → готов к встрече → выполнено."""
    if not task.get("started_at") or not task.get("contact_id"):
        return None
    cid, since = task["contact_id"], task["started_at"]
    out = conn.execute("SELECT MIN(ts) t FROM messages WHERE contact_id=? AND direction='out' AND ts>=?",
                       (cid, since)).fetchone()["t"]
    inc = conn.execute("SELECT ts, text FROM messages WHERE contact_id=? AND direction='in' AND ts>=? "
                       "ORDER BY id", (cid, since)).fetchall()
    c = conn.execute("SELECT hot_since, lead_since, status FROM contacts WHERE id=?", (cid,)).fetchone()
    ready = None
    if c and ((c["hot_since"] and c["hot_since"] >= since) or (c["lead_since"] and c["lead_since"] >= since)):
        ready = c["hot_since"] or c["lead_since"]
    wa = None
    if task.get("channel") == "whatsapp" and not out:
        r = conn.execute("SELECT status, error FROM wa_outbox WHERE contact_id=? AND created_at>=? "
                         "ORDER BY id DESC LIMIT 1", (cid, since)).fetchone()
        wa = dict(r) if r else None
    last = conn.execute("SELECT direction, text FROM messages WHERE contact_id=? ORDER BY id DESC LIMIT 1",
                        (cid,)).fetchone()
    return {"channel": task.get("channel"), "started": since, "wrote": out,
            "answered": inc[0]["ts"] if inc else None, "answers": len(inc),
            "ready": ready, "wa": wa, "error": task.get("start_error"),
            "last": ({"dir": last["direction"], "text": (last["text"] or "")[:140]} if last else None)}


# ------------------------------------------------------------ план / факт -----
@router.get("/api/desk/stats")
def stats(days: int = 7) -> JSONResponse:
    """План/факт по дням: задач поставлено, запущено, написано, ответили, готовы, выполнено."""
    days = max(1, min(int(days or 7), 60))
    with database.get_conn() as conn:
        ensure_schema(conn)
        from web.game import _today
        today = _today(conn)
        d0 = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=days - 1)).strftime("%Y-%m-%d")
        target = conn.execute("SELECT COALESCE(SUM(daily_target),0) n FROM game_actions WHERE active=1").fetchone()["n"]
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM game_tasks WHERE COALESCE(src,'')<>'plan-deleted' AND "
            "(day>=? OR done_day>=? OR started_at>=?)", (d0, d0, d0))]
        out = []
        for i in range(days):
            d = (datetime.strptime(d0, "%Y-%m-%d") + timedelta(days=i)).strftime("%Y-%m-%d")
            planned = [t for t in rows if t["day"] == d]
            started = [t for t in rows if (t.get("started_at") or "")[:10] == d]
            pr = [progress(conn, t) for t in started]
            out.append({"day": d, "plan": target, "tasks": len(planned),
                        "started": len(started),
                        "wrote": sum(1 for p in pr if p and p["wrote"]),
                        "answered": sum(1 for p in pr if p and p["answered"]),
                        "ready": sum(1 for p in pr if p and p["ready"]),
                        "done": sum(1 for t in rows if t["done_day"] == d)})
        camp = desk_campaign(conn)
    tot = {k: sum(x[k] for x in out) for k in ("plan", "tasks", "started", "wrote", "answered", "ready", "done")}
    return JSONResponse({"days": out, "total": tot, "campaign_id": camp["id"]})
