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
import hashlib
import json
import time
from datetime import datetime, timedelta

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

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
    # Расшифровки голосовых из переписки: второй черновик по тому же человеку не платит
    # Deepgram заново и не ждёт минуту.
    conn.execute("CREATE TABLE IF NOT EXISTS desk_voice_cache (account_id INTEGER, peer_id INTEGER, "
                 "msg_id INTEGER, text TEXT, PRIMARY KEY (account_id, peer_id, msg_id))")
    # Разбор переписки (стиль Василия + контекст) по человеку. Пока переписка та же
    # (hist_hash), повторный черновик не шлёт модели всю историю и не разбирает заново.
    conn.execute("CREATE TABLE IF NOT EXISTS desk_insight (contact_id INTEGER PRIMARY KEY, hist_hash TEXT, "
                 "tone TEXT, context TEXT, ts TEXT DEFAULT (datetime('now')))")


# Переписка из Telegram в памяти: «Черновик» жмут несколько раз подряд (другой
# комментарий, другой тон) — перечитывать чат на всех номерах каждый раз незачем.
TG_CACHE_SEC = 900
_TG_CACHE: dict[int, tuple[float, int | None, list[dict]]] = {}


# ---------------------------------------------------- переписка из Telegram -----
# В базе Аксиома лежит только то, что прошло через систему. С «родных» номеров Василий
# годами переписывался руками — эта история есть только в самом Telegram. Чтобы агент
# писал как Василий и с того места, где остановились, черновик читает чат напрямую
# через слушатель (второй клиент на ту же сессию открывать нельзя — сгорит ключ).
HIST_LIMIT = 80        # последних сообщений чата
VOICE_MAX = 15         # последних голосовых расшифровываем (свои и собеседника)
VOICE_MAX_SEC = 600    # длиннее 10 минут не расшифровываем


async def _tg_find_chat(acc_ids: list[int], row: dict) -> tuple[int | None, list[dict]]:
    """С какого из наших номеров с человеком реально переписывались в Telegram.
    Берём номер с самой длинной перепиской и только по нему расшифровываем голосовые."""
    best, best_n = None, 0
    for acc in acc_ids:
        try:
            n = len(await _tg_history(acc, row, transcribe=False))
        except Exception:  # noqa: BLE001 — на этом номере чата нет / не резолвится
            continue
        if n > best_n:
            best, best_n = acc, n
    if best is None:
        return None, []
    return best, await _tg_history(best, row)


async def _tg_history(acc_id: int, row: dict, limit: int = HIST_LIMIT, transcribe: bool = True) -> list[dict]:
    """Последние сообщения чата с человеком, голосовые — с расшифровкой. Старые сверху."""
    from channels import listener
    from channels.telegram import _resolve_entity
    from integrations import stt
    client = listener.CLIENTS[acc_id]
    ent = await _resolve_entity(client, row)
    msgs = [m async for m in client.iter_messages(ent, limit=limit)][::-1]
    out, voices = [], []
    for m in msgs:
        voice = "голосовое" if m.voice else "видео-кружок" if m.video_note else None
        text = (m.raw_text or "").strip()
        if not voice and not text:
            text = "[фото]" if m.photo else "[видео]" if m.video else "[файл]" if m.document else ""
            if not text:
                continue          # служебное: звонок, закреп, вступление и т.п.
        item = {"out": bool(m.out), "ts": m.date.strftime("%Y-%m-%d %H:%M"), "text": text, "voice": voice}
        out.append(item)
        if voice:
            voices.append((item, m))
    if not transcribe:
        return out
    voices = voices[-VOICE_MAX:]
    with database.get_conn() as conn:
        cache = {r["msg_id"]: r["text"] for r in conn.execute(
            "SELECT msg_id, text FROM desk_voice_cache WHERE account_id=? AND peer_id=?", (acc_id, int(ent.id)))}

    async def _one(item: dict, m) -> None:
        if m.id in cache:
            item["said"] = cache[m.id]
            return
        if (getattr(m.file, "duration", 0) or 0) > VOICE_MAX_SEC:
            return
        listener._MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        target = listener._MEDIA_DIR / f"desk_{acc_id}_{ent.id}_{m.id}{m.file.ext or '.ogg'}"
        try:
            saved = await m.download_media(file=str(target))
            if not saved:
                return
            said = await asyncio.to_thread(stt.transcribe, saved, m.file.mime_type)
        except Exception:  # noqa: BLE001 — одно голосовое не должно ронять черновик
            return
        finally:
            target.unlink(missing_ok=True)      # диск сервера и так почти полон
        if said:
            item["said"] = said
            with database.get_conn() as conn:
                conn.execute("INSERT OR REPLACE INTO desk_voice_cache VALUES (?,?,?,?)",
                             (acc_id, int(ent.id), m.id, said))

    await asyncio.gather(*(_one(i, m) for i, m in voices))
    return out


class DeskVariants(BaseModel):
    humor: str = Field(description="Вариант с юмором. 1–3 строки, каждая уйдёт отдельным сообщением.")
    irony: str = Field(description="Вариант с лёгкой иронией. 1–3 строки.")
    serious: str = Field(description="Серьёзный вариант, по делу, без шуток. 1–3 строки.")


class DeskDraft(BaseModel):
    tone: str = Field(description="Как Василий общается именно с этим человеком: ты/вы, как обращается, "
                                  "длина и ритм сообщений, пунктуация и заглавные, эмодзи, любимые слова. "
                                  "2–4 строки, конкретно, с примерами его фраз.")
    context: str = Field(description="Контекст отношений и переписки: кто человек, что обсуждали (включая "
                                     "голосовые), о чём договорились, что осталось открытым, кто написал "
                                     "последним и когда. 2–5 строк, только факты из переписки.")
    humor: str = Field(description="Вариант с юмором. 1–3 строки, каждая уйдёт отдельным сообщением.")
    irony: str = Field(description="Вариант с лёгкой иронией. 1–3 строки.")
    serious: str = Field(description="Серьёзный вариант, по делу, без шуток. 1–3 строки.")


# Василий говорит со знакомыми как партнёр, а не как продавец, который ловит клиента.
# 07.12.2026 черновик Дроздову кончался «Назовите время, подстроюсь» — так не пишет.
EQUAL_TONE = ("ТОН — НА РАВНЫХ: уверенно, как партнёр. Не заискивай и не подстраивайся: никаких "
              "«подстроюсь», «как вам удобно», «буду признателен», «если найдёте минутку», «извините за "
              "беспокойство», «не отниму много времени». Предлагай прямо, как равный равному.")
# Зовём не «просто созвониться», а за результатом (правило Василия 07.12.2026).
BENEFIT = ("ВЫГОДА: в каждом сообщении, где зовёшь к разговору, — конкретный результат для ЭТОГО "
           "человека, что он получит («как привлекать клиентов без затрат на маркетинг и без найма "
           "менеджеров», «чтобы ИИ-агенты закрывали заявки за вас»). Привязывай к его делу из переписки "
           "и комментария. Одной фразой, без рекламных штампов и обещаний цифр, которых нет в комментарии.")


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
        db_hist = [{"out": m["direction"] == "out", "ts": (m["ts"] or "")[:16], "text": m["text"] or "",
                    "voice": None, "wa": m["channel"] == "whatsapp"} for m in conn.execute(
            "SELECT direction, text, ts, channel FROM messages WHERE contact_id=? ORDER BY id DESC LIMIT ?",
            (c["id"], HIST_LIMIT))][::-1]
    # Telegram: читаем сам чат с выбранного номера (там и ручная переписка, и голосовые).
    # WhatsApp истории не отдаёт — по нему берём то, что лежит в базе.
    channel = data.get("channel") or "telegram"
    acc_id = int(data.get("account_id") or 0) or _last_account_for(c["id"], channel)
    hist, src = db_hist, "база Аксиома"
    from channels import listener
    if listener._LOOP is not None and (c.get("username") or c.get("tg_user_id") or c.get("phone")):
        # Сначала выбранный номер (если пишем в Telegram), потом тот, где уже говорили,
        # потом остальные номера команды, подключённые слушателем. Читаем Telegram и
        # когда пишем в WhatsApp: там контекст и «ты»/«вы», WhatsApp истории не отдаёт.
        with database.get_conn() as conn:
            team = [a["id"] for a in _team(conn, camp["id"]) if a["tg"]]
            last_tg = _last_account(conn, c["id"], "telegram")
        order = ([acc_id] if channel == "telegram" and acc_id else []) + ([last_tg] if last_tg else []) + team
        cands = [a for i, a in enumerate(order) if a in listener.CLIENTS and a not in order[:i]]
        try:
            hit = _TG_CACHE.get(c["id"])
            if hit and time.time() - hit[0] < TG_CACHE_SEC and not data.get("fresh"):
                acc_tg, tg = hit[1], hit[2]
            else:
                acc_tg, tg = asyncio.run_coroutine_threadsafe(_tg_find_chat(cands, c), listener._LOOP).result(timeout=240)
                _TG_CACHE[c["id"]] = (time.time(), acc_tg, tg)
            if tg:
                hist = sorted(tg + [m for m in db_hist if m["wa"]], key=lambda m: m["ts"])
                src = f"чат Telegram (номер #{acc_tg})" + (" + WhatsApp из базы" if any(m["wa"] for m in db_hist) else "")
        except Exception as e:  # noqa: BLE001 — нет чата/не резолвится: остаётся база
            src = f"база Аксиома (Telegram не прочитан: {type(e).__name__})"
    address = {"ty": "Обращайся на «ТЫ» — так решил Василий.",
               "vy": "Обращайся на «ВЫ» — так решил Василий."}.get(
        data.get("address") or "",
        "«Ты» или «вы» — как Василий в переписке. Переписки нет — смотри, как Василий говорит о человеке "
        "в комментарии («покажу тебе», уменьшительное имя, «приём», скобочки — значит «ты» и по-дружески); "
        "иначе «вы».")
    name = c.get("person_name") or c.get("name") or ""

    def _line(m: dict) -> str:
        who = "Василий" if m["out"] else name or "Собеседник"
        body = m["text"]
        if m.get("voice"):
            said = m.get("said")
            body = f"[{m['voice']}] {said}" if said else f"[{m['voice']}, не расшифровано]"
            if m["text"]:
                body += f" (подпись: {m['text']})"
        return f"{who} ({m['ts']}{', WA' if m.get('wa') else ''}): {body}"

    lines = "\n".join(_line(m) for m in hist) or "(переписки ещё не было)"
    voices_n = sum(1 for m in hist if m.get("voice"))
    stat = {"source": src, "messages": len(hist), "voices": voices_n,
            "voices_heard": sum(1 for m in hist if m.get("said"))}
    hist_hash = hashlib.sha1(lines.encode("utf-8")).hexdigest()
    with database.get_conn() as conn:
        known = conn.execute("SELECT tone, context FROM desk_insight WHERE contact_id=? AND hist_hash=?",
                             (c["id"], hist_hash)).fetchone()
    model, system = config.agent_model(camp["id"]), camp["agent_prompt"] or DESK_PROMPT
    if known and not data.get("fresh"):
        # Переписка не изменилась: стиль и контекст уже разобраны. Модели — только разбор и
        # последние сообщения, а не вся история: в разы меньше токенов на каждый черновик.
        tail = "\n".join(lines.splitlines()[-10:])
        user = (f"Задача Василия: {t['text']}\nКомментарий Василия (цель): {data.get('comment') or '—'}\n"
                f"Мессенджер: {channel}\nСобеседник: {name}\nСейчас: {datetime.utcnow():%Y-%m-%d %H:%M} UTC\n\n"
                f"Стиль Василия с этим человеком: {known['tone']}\nКонтекст переписки: {known['context']}\n\n"
                f"Последние сообщения:\n{tail}\n\nОБРАЩЕНИЕ: {address}\n\n"
                "Напиши ТРИ варианта ПЕРВОГО сообщения, с которого Василий начнёт разговор сейчас, ради цели "
                "из комментария: humor — с юмором; irony — с лёгкой иронией; serious — серьёзно и по делу. "
                "Каждый — ровно в манере Василия из разбора стиля. Не выдумывай того, чего нет в контексте и "
                "комментарии. 1–3 коротких строки, каждая — отдельное сообщение, без кавычек.\n"
                + EQUAL_TONE + "\n" + BENEFIT)
        try:
            v = llm.structured(model, system=system, messages=[{"role": "user", "content": user}],
                               output_format=DeskVariants, max_tokens=1000, timeout=120)
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"error": f"агент не ответил: {e}"}, status_code=502)
        return _draft_reply(v, known["tone"], known["context"], data, {**stat, "cached": True})
    user = (f"Задача Василия: {t['text']}\nКомментарий Василия (цель): {data.get('comment') or '—'}\n"
            f"Мессенджер: {channel}\nСобеседник: {name}\nСейчас: {datetime.utcnow():%Y-%m-%d %H:%M} UTC\n\n"
            f"Переписка ({src}), старые сверху. Голосовые даны расшифровкой после метки:\n{lines}\n\n"
            f"ОБРАЩЕНИЕ: {address}\n\n"
            "Сделай по шагам.\n"
            "1. tone — разбери, как ВАСИЛИЙ пишет ИМЕННО ЭТОМУ человеку (только его сообщения и голосовые): "
            "ты или вы, как обращается по имени, длина сообщений, с заглавной или нет, ставит ли точки, "
            "эмодзи, скобочки, характерные слова и обороты. Нет его сообщений — напиши «переписки нет, "
            "стиль по умолчанию: коротко, на вы».\n"
            "2. context — о чём реально шла речь (и в голосовых), договорённости, обещания, что повисло, "
            "кто замолчал последним и сколько прошло времени.\n"
            "3. humor, irony, serious — ТРИ варианта ПЕРВОГО сообщения, с которого Василий начнёт "
            "разговор сейчас, ради цели из комментария: с юмором; с лёгкой иронией; серьёзно и по делу. "
            "Каждый — ровно в его манере из п.1, чтобы человек не отличил от Василия: та же длина, "
            "регистр, пунктуация, обращение. Продолжай с того места, где остановились, сошлись на "
            "конкретику из переписки, не здоровайся заново, если общались недавно. "
            "Не выдумывай того, чего нет в переписке и комментарии. 1–3 коротких строки, каждая — "
            "отдельное сообщение, без кавычек.\n" + EQUAL_TONE + "\n" + BENEFIT)
    try:
        d = llm.structured(model, system=system, messages=[{"role": "user", "content": user}],
                           output_format=DeskDraft, max_tokens=2000, timeout=120)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"агент не ответил: {e}"}, status_code=502)
    with database.get_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO desk_insight (contact_id, hist_hash, tone, context, ts) "
                     "VALUES (?,?,?,?,datetime('now'))", (c["id"], hist_hash, d.tone.strip(), d.context.strip()))
    return _draft_reply(d, d.tone.strip(), d.context.strip(), data, {**stat, "cached": False})


def _draft_reply(v, tone: str, context: str, data: dict, stat: dict) -> JSONResponse:
    insight = f"Стиль Василия с этим человеком: {tone}\nКонтекст переписки: {context}"
    if data.get("address") in ("ty", "vy"):
        insight += "\nОбращение: строго на «" + ("ты" if data["address"] == "ty" else "вы") + "» (решение Василия)."
    clean = lambda s: (s or "").replace("**", "").strip()  # noqa: E731
    variants = {"humor": clean(v.humor), "irony": clean(v.irony), "serious": clean(v.serious)}
    return JSONResponse({"text": variants["humor"], "variants": variants, "insight": insight, **stat})


def _last_account_for(contact_id: int, channel: str) -> int | None:
    with database.get_conn() as conn:
        return _last_account(conn, contact_id, channel)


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
        insight = (data.get("insight") or "").strip()
        if insight:
            # Разбор переписки из черновика: агент пишет в манере Василия весь диалог, а не
            # только первое сообщение (в базе ручной переписки с «родных» номеров нет).
            ctx += "\n" + insight[:2000] + "\nПиши каждое сообщение в этом стиле."
        ctx += "\n" + EQUAL_TONE + "\n" + BENEFIT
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


# ------------------------------------------------------ дожим молчуна -----
# Схема Василия 07.12.2026: человек не ответил на сообщение со «Старта» (прочитал
# и молчит или вовсе не прочитал) — через 6 часов лёгкое «Николай, вы здесь?» с юмором,
# молчит ещё сутки — второе, с иронией, другое. Дальше тишина. Тексты пишет агент в
# стиле Василия с этим человеком (contacts.agent_context из черновика). Общая лесенка
# планировщика сюда не годится: она только для Telegram и написана под холодных.
NUDGE_STEPS = (6, 24)  # часов: после нашего сообщения, после первого дожима


def ensure_nudge_schema(conn) -> None:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(game_tasks)")}
    for col, typ in (("nudge_n", "INTEGER DEFAULT 0"), ("nudge_at", "TEXT")):
        if col not in cols:
            conn.execute(f"ALTER TABLE game_tasks ADD COLUMN {col} {typ}")


def due_nudges(conn, now: datetime | None = None) -> list[dict]:
    """Задачи, по которым пора дожать: [{task, contact, step, read, history}]."""
    ensure_schema(conn)
    ensure_nudge_schema(conn)
    now = now or datetime.utcnow()
    camp = desk_campaign(conn)
    out = []
    for t in conn.execute("SELECT * FROM game_tasks WHERE started_at IS NOT NULL AND done_day IS NULL "
                          "AND contact_id IS NOT NULL AND COALESCE(nudge_n,0) < ?", (len(NUDGE_STEPS),)):
        t = dict(t)
        c = conn.execute("SELECT * FROM contacts WHERE id=?", (t["contact_id"],)).fetchone()
        if not c or c["hot_since"]:
            continue                                   # готов к встрече — дальше Василий
        cur = database.get_contact_campaign(conn, c["id"])
        if not cur or cur["id"] != camp["id"]:
            continue                                   # человека уже ведёт другая кампания
        if conn.execute("SELECT 1 FROM campaign_paused_contacts WHERE campaign_id=? AND contact_id=?",
                        (camp["id"], c["id"])).fetchone():
            continue                                   # «✋ Ручное» — молчим
        if conn.execute("SELECT 1 FROM messages WHERE contact_id=? AND direction='in' AND ts>=? LIMIT 1",
                        (c["id"], t["started_at"])).fetchone():
            continue                                   # ответил — диалог ведёт агент
        last = conn.execute("SELECT ts, read_at FROM messages WHERE contact_id=? AND direction='out' "
                            "AND ts>=? ORDER BY id DESC LIMIT 1", (c["id"], t["started_at"])).fetchone()
        if not last:
            continue                                   # WhatsApp ещё не доставил первое
        step = t["nudge_n"] or 0
        try:
            hours = (now - datetime.fromisoformat(last["ts"])).total_seconds() / 3600
        except (TypeError, ValueError):
            continue
        if hours < NUDGE_STEPS[step] or not database.outreach_allowed(camp, database.contact_tz(c)):
            continue
        hist = [dict(m) for m in conn.execute(
            "SELECT direction, text, ts FROM messages WHERE contact_id=? ORDER BY id DESC LIMIT 12", (c["id"],))][::-1]
        out.append({"task": t, "contact": dict(c), "step": step + 1, "read": bool(last["read_at"]),
                    "history": hist, "campaign": camp})
    return out


def nudge_text(item: dict) -> str | None:
    """Текст дожима от агента: коротко, с юмором, в стиле Василия. None — не вышло."""
    import config
    from agent import llm
    c, step = item["contact"], item["step"]
    name = c.get("person_name") or c.get("name") or ""
    lines = "\n".join(f"{'Василий' if m['direction'] == 'out' else name or 'Собеседник'} "
                      f"({(m['ts'] or '')[:16]}): {m['text']}" for m in item["history"])
    seen = ("прочитал и молчит" if item["read"] else "сообщение пока не прочитано (или мы не знаем, прочитано ли)")
    user = (f"Контекст и стиль Василия с этим человеком:\n{c.get('agent_context') or '—'}\n\n"
            f"Последняя переписка:\n{lines}\n\n"
            f"Собеседник {name}: {seen}, ответа нет. Это дожим №{step} из {len(NUDGE_STEPS)}.\n"
            + ("Напиши ОДНО короткое сообщение в духе «Имя, вы здесь?» — по-доброму, с лёгким юмором, "
               "чтобы человеку захотелось ответить. " if step == 1 else
               "Первый дожим уже был (он в переписке выше). Напиши ОДНО короткое сообщение, другое по "
               "форме, с безобидной самоиронией или иронией над ситуацией, без упрёка и давления, и "
               "верни к цели через выгоду для него (что он получит от разговора). ")
            + "Обращайся по имени так же, как Василий в переписке (ты или вы — как у него). Одна строка, "
              "максимум 15 слов, можно один смайлик или «)». Только текст, без кавычек.\n" + EQUAL_TONE)
    try:
        text = llm.text(config.agent_model(item["campaign"]["id"]),
                        system=item["campaign"]["agent_prompt"] or DESK_PROMPT,
                        messages=[{"role": "user", "content": user}], max_tokens=300, timeout=90)
    except Exception as e:  # noqa: BLE001
        print(f"[desk-nudge] агент не написал дожим контакту {c['id']}: {e}")
        return None
    text = " ".join((text or "").replace("**", "").split()).strip('"«»')
    return text or None


def nudge_tick() -> int:
    """Раз в тик планировщика пульта: разослать созревшие дожимы. Возвращает, сколько ушло."""
    with database.get_conn() as conn:
        items = due_nudges(conn)
    sent = 0
    for it in items:
        t, c = it["task"], it["contact"]
        text = nudge_text(it)
        if not text:
            continue                                   # попробуем на следующем тике
        acc = t["account_id"]
        if t["channel"] == "whatsapp":
            if not c.get("phone"):
                continue
            with database.get_conn() as conn:
                conn.execute("INSERT INTO wa_outbox (campaign_id, contact_id, account_id, phone, parts, is_test) "
                             "VALUES (?,?,?,?,?,1)", (it["campaign"]["id"], c["id"], acc, c["phone"],
                                                      json.dumps([text], ensure_ascii=False)))
        else:
            from channels import listener
            if not c.get("tg_user_id") or acc not in listener.CLIENTS:
                continue
            ids = listener.send_via_listener(acc, int(c["tg_user_id"]), [text])
            if not ids:
                continue
            with database.get_conn() as conn:
                database.add_message(conn, c["id"], "out", text, intent=None, account_id=acc, tg_msg_ids=ids)
        with database.get_conn() as conn:
            conn.execute("UPDATE game_tasks SET nudge_n=?, nudge_at=? WHERE id=?", (it["step"], _now(), t["id"]))
            database.add_event(conn, "scheduler", f"⏰ Дожим №{it['step']} по задаче: {c.get('name') or c['id']}",
                               text, level="good", contact_id=c["id"], campaign_id=it["campaign"]["id"],
                               account_id=acc)
        sent += 1
    return sent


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
