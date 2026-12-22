"""Нетворкинг: первое сообщение человеку со встречи и передача диалога агенту.

ЗАЧЕМ. После нетворкинга/выставки Василий через Джарвиса заводит человека: имя, точный
номер, запрос человека на встрече, что хочет от него (встреча/презентация), окна времени.
Джарвис показывает черновик приветствия + визитки, Василий жмёт «Отправить» — сюда приходит
готовый текст. Дальше диалог ведёт агент Axiom по правилам универсальной кампании
«Нетворкинг» (одна на все мероприятия), а время встречи согласует САМ, но только из окон
Василия (contacts.agent_slots; нет окон — общие слоты).

КАК УСТРОЕНО. Как у desk_tasks: одна видимая кампания, сегмент служебный (NET_TAG), рассылка
по базе из неё не уходит; человек попадает в неё только через /api/networking/intro.
На «родных» номерах агент отвечает лишь тем, кому написала кампания, где номер в команде
(listener._should_reply) — поэтому номера Василия стоят в команде кампании.

Запрос человека и задание кладутся в contacts.agent_context — агент читает их как
«контекст общения с этим человеком» и строит предложение встречи вокруг запроса.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime

from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse, RedirectResponse

from db import database

router = APIRouter()

NET_NAME = "Нетворкинг"
NET_TAG = "__networking__"

# Аккаунты Василия: 3 — WA 702 (казахский), 4 — WA 913 (российский), 5 — служебный WA,
# 6 — TG 988, 9352 — WA 989. В команду берём то, что реально есть в базе.
DEFAULT_TEAM = (3, 4, 5, 6, 9352)

NET_PROMPT = """Ты пишешь от имени Василия Пельца — предпринимателя (ИИ-внедрение, лидогенерация, недвижимость). Вы с этим человеком только что познакомились на нетворкинге/мероприятии и поговорили вживую; Василий отправил ему приветствие и визитку. Твоя задача — довести диалог до ВСТРЕЧИ или ПРЕЗЕНТАЦИИ (созвон или очно): на ней Василий задаст вопросы, покажет решение и обсудит условия. Продавать по переписке и называть цены не нужно.

Что у тебя есть в «контексте общения с этим человеком»: с чем человек приходил на нетворкинге (его запрос, боли, желания), что именно Василий хочет предложить и окна времени для встречи. Отталкивайся от запроса человека: «мы как раз говорили о вашем вопросе про …, предлагаю обсудить это предметно на короткой встрече». Если запроса в контексте нет — просто напомни о знакомстве и предложи встречу.

ПРАВИЛА:
— Пиши коротко, 1–2 реплики, не больше одного вопроса за раз. Обращение по имени (при необходимости «Имя Отчество»), не «Имя Фамилия». Если человек на «вы» — на «вы»; не здоровайся заново, приветствие уже было.
— ВРЕМЯ ВСТРЕЧИ СОГЛАСОВЫВАЙ САМ, но ТОЛЬКО из переданных окон. Предложи 2 варианта из окон. Если человек называет своё время — согласись только если оно попадает в окно; иначе вежливо предложи ближайшие окна. Время вне окон не называй и не обещай никогда.
— Возражения («не до этого», «пришлите в сообщении», «дорого», «нет времени») снимай коротко и по делу: встреча короткая (15–30 минут), без обязательств, приносит конкретику по его запросу. Не дави, не спорь, не придумывай цены, сроки, факты и кейсы, которых нет в контексте.
— На «не сейчас» не отпускай сразу: предложи другое окно или встречу позже. Если человек ясно отказался — поблагодарить и закончить, больше не писать.
— Согласие на конкретное время из окон — подтверди, зафиксируй дату и время и поблагодари.
— Если человек просит материалы/прайс — коротко ответь по контексту, что подробности лучше показать на встрече, и снова предложи время."""


def _now() -> str:
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")


def networking_campaign(conn) -> dict:
    """Кампания «Нетворкинг»; нет — создаём (запущенной, с номерами Василия в команде)."""
    r = conn.execute("SELECT * FROM campaigns WHERE audience_tag=? ORDER BY id LIMIT 1", (NET_TAG,)).fetchone()
    if r:
        have = {x["id"] for x in conn.execute(
            f"SELECT id FROM accounts WHERE id IN ({','.join('?' * len(DEFAULT_TEAM))})", DEFAULT_TEAM)}
        for a in DEFAULT_TEAM:  # команда могла расшириться после создания кампании
            if a in have:
                conn.execute("INSERT OR IGNORE INTO campaign_accounts (campaign_id, account_id, daily_limit) "
                             "VALUES (?,?,50)", (r["id"], a))
        return dict(r)
    cid = conn.execute(
        "INSERT INTO campaigns (name, product, audience_tag, channel, daily_limit, message_template, "
        "agent_prompt, tg_verified_only, status, work_hours_tz, work_hours_start, work_hours_end) "
        "VALUES (?,?,?,?,?,?,?,0,'running','Asia/Almaty','09:00','21:00')",
        (NET_NAME, "Знакомства на нетворкингах и выставках", NET_TAG, "telegram,whatsapp", 50,
         "{greeting}, {name}!", NET_PROMPT)).lastrowid
    have = {x["id"] for x in conn.execute(
        f"SELECT id FROM accounts WHERE id IN ({','.join('?' * len(DEFAULT_TEAM))})", DEFAULT_TEAM)}
    for a in DEFAULT_TEAM:
        if a in have:
            conn.execute("INSERT OR IGNORE INTO campaign_accounts (campaign_id, account_id, daily_limit) "
                         "VALUES (?,?,50)", (cid, a))
    return dict(conn.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone())


def _digits(s: str | None) -> str:
    return "".join(ch for ch in (s or "") if ch.isdigit())


async def _tg_send(acc_id: int, row: dict, parts: list[str]) -> tuple[int, list[int]]:
    from channels import listener
    from channels.telegram import _resolve_entity, _send_parts
    client = listener.CLIENTS[acc_id]
    ent = await _resolve_entity(client, row)
    ids = await _send_parts(client, ent, parts)
    return int(ent.id), ids


@router.get("/api/networking/config")
def config() -> JSONResponse:
    """Кампания и номера её команды (Джарвис выбирает отправителя по роли KZ/RU)."""
    from channels import listener
    with database.get_conn() as conn:
        camp = networking_campaign(conn)
        team = []
        for a in conn.execute(
                "SELECT a.id, a.label, a.tg_name, a.phone, a.username, COALESCE(a.wa_authed,0) wa "
                "FROM campaign_accounts ca JOIN accounts a ON a.id=ca.account_id "
                "WHERE ca.campaign_id=? ORDER BY a.id", (camp["id"],)):
            team.append({"id": a["id"], "label": a["label"] or a["tg_name"] or a["phone"],
                         "phone": a["phone"], "tg": a["id"] in listener.CLIENTS, "wa": a["wa"] == "yes"})
    return JSONResponse({"campaign_id": camp["id"], "name": camp["name"], "team": team})


@router.post("/api/networking/intro")
def intro(data: dict = Body(...)) -> JSONResponse:
    """Завести человека (или найти) и отправить первое сообщение; дальше ведёт агент.

    Тело: name, phone, channel ('whatsapp'|'telegram'), account_id, text (приветствие),
    request (запрос человека), goal (что предложить/о чём договориться), slots (окна, по
    строке), pains/fears/desires/interests, notes, pipeline_id, is_test, username.
    """
    def _s(v):
        """Строка из чего угодно (клиент мог прислать объект вместо номера)."""
        if v is None:
            return ""
        if isinstance(v, dict):
            v = v.get("phone") or v.get("number") or v.get("value") or ""
        elif isinstance(v, (list, tuple)):
            v = v[0] if v else ""
        return str(v).strip()

    text = _s(data.get("text"))
    channel = _s(data.get("channel")) or "whatsapp"
    try:
        acc_id = int(data.get("account_id") or 0)
    except (TypeError, ValueError):
        acc_id = 0
    name = _s(data.get("name"))
    phone = _s(data.get("phone"))
    username = _s(data.get("username")).lstrip("@")
    if not text:
        return JSONResponse({"error": "пустое сообщение"}, status_code=400)
    if not acc_id:
        return JSONResponse({"error": "не выбран номер отправителя"}, status_code=400)
    if not name:
        return JSONResponse({"error": "нет имени"}, status_code=400)
    if channel == "whatsapp" and len(_digits(phone)) < 10:
        return JSONResponse({"error": "для WhatsApp нужен номер телефона"}, status_code=400)
    if channel == "telegram" and not (phone or username):
        return JSONResponse({"error": "для Telegram нужен номер или @ник"}, status_code=400)
    parts = [p.strip() for p in text.splitlines() if p.strip()]
    request = _s(data.get("request"))
    goal = _s(data.get("goal"))
    slots = [s.strip() for s in (data.get("slots") or "").splitlines() if s.strip()] \
        if isinstance(data.get("slots"), str) else [str(s).strip() for s in (data.get("slots") or []) if str(s).strip()]

    with database.get_conn() as conn:
        camp = networking_campaign(conn)
        if not conn.execute("SELECT 1 FROM campaign_accounts WHERE campaign_id=? AND account_id=?",
                            (camp["id"], acc_id)).fetchone():
            return JSONResponse({"error": "этого номера нет в команде кампании «%s»" % camp["name"]}, status_code=400)
        row = database.find_contact_by_wa(conn, phone=phone) if phone else None
        if row is None and username:
            row = conn.execute("SELECT * FROM contacts WHERE username=? OR username=?",
                               (username, "@" + username)).fetchone()
        if row is None:
            cid = conn.execute("INSERT INTO contacts (name, phone, username, source, status) "
                               "VALUES (?,?,?, 'networking', 'new')",
                               (name, phone or None, username or None)).lastrowid
            created = True
        else:
            cid = row["id"]
            created = False
        ctx_lines = [f"Знакомство на нетворкинге ({datetime.now():%d.%m.%Y}); Василий написал первым "
                     f"(приветствие и визитка уже отправлены)."]
        if request:
            ctx_lines.append(f"Запрос человека на встрече: {request}")
        if goal:
            ctx_lines.append(f"Что Василий хочет предложить / цель: {goal}")
        if slots:
            ctx_lines.append("Окна для встречи (согласовывать ТОЛЬКО из них): " + "; ".join(slots))
        else:
            ctx_lines.append("Окон Василий не дал — время не назначай, скажи «сверюсь с календарём и вернусь».")
        ctx = "\n".join(ctx_lines)
        sets = ["agent_context=?", "agent_slots=?", "hot_since=NULL", "preferred_channel=?"]
        vals: list = [ctx, "\n".join(slots) or None, channel]
        for col in ("pains", "fears", "desires", "interests", "notes"):
            v = (data.get(col) or "").strip() if isinstance(data.get(col), str) else None
            if v:
                sets.append(f"{col}=?")
                vals.append(v)
        if data.get("pipeline_id"):
            sets.append("pipeline_id=?")
            vals.append(int(data["pipeline_id"]))
        if data.get("is_test"):
            sets.append("is_test=1")
        if phone and not (row and row["phone"]):
            sets.append("phone=?")
            vals.append(phone)
        conn.execute(f"UPDATE contacts SET {', '.join(sets)} WHERE id=?", (*vals, cid))
        conn.execute("DELETE FROM campaign_paused_contacts WHERE campaign_id=? AND contact_id=?",
                     (camp["id"], cid))
        c = dict(conn.execute("SELECT * FROM contacts WHERE id=?", (cid,)).fetchone())

    if channel == "whatsapp":
        with database.get_conn() as conn:
            conn.execute("INSERT INTO wa_outbox (campaign_id, contact_id, account_id, phone, parts, is_test) "
                         "VALUES (?,?,?,?,?,1)", (camp["id"], cid, acc_id, c["phone"] or phone,
                                                  json.dumps(parts, ensure_ascii=False)))
    else:
        from channels import listener
        if acc_id not in listener.CLIENTS or listener._LOOP is None:
            return JSONResponse({"error": "слушатель не держит этот номер в Telegram"}, status_code=502)
        try:
            uid, ids = asyncio.run_coroutine_threadsafe(_tg_send(acc_id, c, parts), listener._LOOP).result(timeout=120)
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"error": f"не ушло в Telegram: {type(e).__name__}: {e}"}, status_code=502)
        with database.get_conn() as conn:
            conn.execute("UPDATE contacts SET tg_user_id=COALESCE(tg_user_id, ?) WHERE id=?", (uid, cid))
            database.add_message(conn, cid, "out", "\n".join(parts), intent=None, account_id=acc_id,
                                 tg_msg_ids=ids)
    with database.get_conn() as conn:
        conn.execute("INSERT INTO campaign_contacts (campaign_id, contact_id, account_id, sent_at) "
                     "VALUES (?,?,?,datetime('now')) ON CONFLICT(campaign_id, contact_id) "
                     "DO UPDATE SET account_id=excluded.account_id, sent_at=excluded.sent_at",
                     (camp["id"], cid, acc_id))
        database.add_event(conn, "networking", f"🤝 Нетворкинг: написали {name}",
                           (request or goal)[:300] or None, contact_id=cid, campaign_id=camp["id"],
                           account_id=acc_id)
    # Записная книжка Google: никогда не роняет отправку, статус уходит в Джарвис.
    gc = {"status": "skipped"}
    try:
        from integrations import google_contacts_write as gcw
        with database.get_conn() as conn:
            is_test = conn.execute("SELECT is_test FROM contacts WHERE id=?", (cid,)).fetchone()["is_test"]
        if not is_test and phone:
            note = f"Нетворкинг {datetime.now():%d.%m.%Y}. Карточка: http://34.12.128.70:8000/#contacts/{cid}"
            if request:
                note += f"\nЗапрос: {request}"
            gc = gcw.create_contact(name, phone, note)
    except Exception as e:  # noqa: BLE001
        gc = {"status": "error", "error": f"{type(e).__name__}: {e}"}
    return JSONResponse({"ok": True, "contact_id": cid, "created": created, "campaign_id": camp["id"],
                         "queued": channel == "whatsapp", "google_contact": gc})


@router.get("/api/networking/google/status")
def google_status() -> JSONResponse:
    from integrations import google_contacts_write as gcw
    return JSONResponse({"enabled": gcw.enabled(), "authorized": gcw.authorized()})


@router.get("/api/networking/google/auth")
def google_auth(request: Request):
    """Разовое согласие Google на запись в «Контакты» (открывать по nip.io-адресу)."""
    from integrations import google_contacts_write as gcw
    if not gcw.enabled():
        return JSONResponse({"error": "нет google_credentials.json"}, status_code=503)
    origin = str(request.base_url).rstrip("/")
    return RedirectResponse(gcw.auth_url(origin), status_code=302)


_CONNECT_PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Google Контакты — подключение</title>
<body style="font:16px system-ui;max-width:640px;margin:30px auto;padding:0 16px">
<h2>Подключить запись в Google Контакты</h2>
<p><b>Шаг 1.</b> Нажмите кнопку — откроется Google. Выберите свой аккаунт и нажмите «Разрешить».</p>
<p><button id=go style="font-size:18px;padding:10px 18px">1. Открыть Google</button></p>
<p><b>Шаг 2.</b> Потом откроется пустая страница с ошибкой («сайт недоступен») — это нормально.
Нажмите на адресную строку браузера, выделите весь адрес (он начинается с <code>http://localhost</code>) и скопируйте.</p>
<p><b>Шаг 3.</b> Вставьте адрес сюда и нажмите кнопку:</p>
<p><input id=u style="width:100%;font-size:16px;padding:8px" placeholder="http://localhost:8765/?state=...&code=..."></p>
<p><button id=fin style="font-size:18px;padding:10px 18px">2. Готово</button></p>
<p id=msg style="font-weight:bold"></p>
<script>
const m=document.getElementById('msg');
document.getElementById('go').onclick=async()=>{
  const r=await fetch('/api/networking/google/connect',{method:'POST'});const j=await r.json();
  if(j.url){window.open(j.url,'_blank');m.textContent='Открыл Google в новой вкладке.';}else m.textContent=j.error||'Ошибка';};
document.getElementById('fin').onclick=async()=>{
  const r=await fetch('/api/networking/google/connect/finish',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url:document.getElementById('u').value})});
  const j=await r.json();m.textContent=j.ok?'Готово! Google Контакты подключены.':(j.error||'Ошибка');};
</script>"""


@router.get("/api/networking/google/connect")
def google_connect_page():
    from fastapi.responses import HTMLResponse
    return HTMLResponse(_CONNECT_PAGE)


@router.post("/api/networking/google/connect")
def google_connect():
    from integrations import google_contacts_write as gcw
    if not gcw.enabled():
        return JSONResponse({"error": "нет google_credentials.json"}, status_code=503)
    try:
        return JSONResponse({"url": gcw.local_auth_start()})
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": str(exc)}, status_code=500)


@router.post("/api/networking/google/connect/finish")
async def google_connect_finish(request: Request):
    from integrations import google_contacts_write as gcw
    try:
        payload = await request.json()
        gcw.local_auth_finish(str(payload.get("url") or ""))
        return JSONResponse({"ok": True})
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": str(exc)}, status_code=400)
