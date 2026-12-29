"""Веб-морда AXIOM — пульт оператора.

Разделы (левое меню): Дашборд, Мои агенты (аккаунты), CRM (база + воронка),
Досье, Кампании, Чаты. Поверх той же SQLite-книжки, что и Telegram-адаптер.

Запуск:

    python -m web.app                 # http://127.0.0.1:8000
    python -m web.app --port 9000
"""
from __future__ import annotations

import argparse
import codecs
import contextlib
import csv
import io
import json
import threading
import time as _t
import datetime as _dtmod
from pathlib import Path

from fastapi import FastAPI, Body, UploadFile, File, Form, Request, HTTPException
from fastapi.responses import FileResponse, JSONResponse, HTMLResponse, RedirectResponse

import config
from db import database
from importer.import_2gis import norm_phone, phone_from_link, tg_username

BASE_DIR = Path(__file__).resolve().parent
INDEX_HTML = BASE_DIR / "index.html"
KP_DIR = config.DB_PATH.parent / "kp"   # файлы КП кампаний (data/kp/)
AVATAR_DIR = config.DB_PATH.parent / "avatars"   # аватары агентов
EXPORT_DIR = config.DB_PATH.parent / "exports"  # CSV-выгрузки парсера (data/exports/)
MESSAGE_MEDIA_DIR = config.DB_PATH.parent / "message_media"

FUNNEL = [
    ("new", "Новые"), ("messaged", "Написано"), ("in_dialog", "В диалоге"),
    ("meeting_set", "Встреча назначена"), ("met", "Встреча прошла"), ("won", "Сделка"),
    ("nurture", "Прогрев"), ("lost", "Потеряны"), ("stop", "Стоп"),
]
FUNNEL_KEYS = [k for k, _ in FUNNEL]

app = FastAPI(title="AXIOM Dashboard")
from web.google_contacts import router as google_contacts_router
app.include_router(google_contacts_router)
from web.tg_dialogs import router as tg_dialogs_router
app.include_router(tg_dialogs_router)
from web.content_factory import router as content_factory_router
app.include_router(content_factory_router)
# «Игра»: план месяца → норма дня с очками → вечерняя рефлексия (web/game.py).
from web.game import router as game_router
app.include_router(game_router)
from web.desk_tasks import router as desk_tasks_router
app.include_router(desk_tasks_router)
from web.networking import router as networking_router
app.include_router(networking_router)
# WhatsApp-мост: Node-процессы номеров (whatsapp/index.js) ходят сюда за очередью и
# с входящими. Пароль пульта им не нужен — пускаем по токену, см. _auth_gate.
from channels.wa_bridge import router as wa_bridge_router
app.include_router(wa_bridge_router)

# --------------------------------------------------------------------------- #
#  Вход по паролю (закрытый доступ на сервере).                                #
#  Включается ТОЛЬКО если задана переменная окружения AXIOM_PASSWORD —         #
#  локально (без неё) пульт работает как раньше, без входа. Работает с любого  #
#  IP: привязки к адресу нет. ⚠️ По-настоящему безопасно только под HTTPS      #
#  (иначе пароль идёт по сети открытым текстом) — это следующий шаг.           #
# --------------------------------------------------------------------------- #
import hashlib as _hashlib
import hmac as _hmac
import os as _os_auth

_AUTH_PW = _os_auth.environ.get("AXIOM_PASSWORD", "").strip()
_AUTH_COOKIE = "axiom_auth"
_AUTH_OPEN = {"/login", "/favicon.ico", "/health", "/api/auth/request-code", "/api/auth/verify-code"}


def _auth_token() -> str:
    """Стабильный токен из пароля: меняется при смене пароля (старые входы слетают)."""
    return _hmac.new(_AUTH_PW.encode(), b"axiom-web-v1", _hashlib.sha256).hexdigest()


_LOGIN_HTML = """<!doctype html><html lang=ru><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>AXIOM — вход</title>
<style>
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
padding:16px;box-sizing:border-box;
background:#0b1020;font-family:system-ui,Segoe UI,Roboto,sans-serif;color:#e8ecf5}
/* width:320px без max-width прижимал карточку к самым краям на узких телефонах
   (360px вьюпорт), а с клавиатурой наверху ещё и обрезался низ — отсюда
   min-height вместо height и боковые отступы у body. */
.card{background:#141b2f;padding:32px 28px;border-radius:16px;width:320px;max-width:100%;
box-shadow:0 20px 60px rgba(0,0,0,.5);border:1px solid #222c46}
h1{font-size:20px;margin:0 0 4px;text-align:center}
p{color:#8b96b3;font-size:13px;margin:0 0 20px;text-align:center}
input{width:100%;box-sizing:border-box;padding:12px 14px;border-radius:10px;
border:1px solid #2a3557;background:#0d1428;color:#fff;font-size:15px;margin-bottom:12px}
button{width:100%;padding:12px;border:0;border-radius:10px;background:#5b6cff;
color:#fff;font-size:15px;font-weight:600;cursor:pointer}
button:hover{background:#4a5bef}
button.sec{background:transparent;border:1px solid #2a3557;color:#8b96b3;margin-top:8px}
button.sec:hover{border-color:#5b6cff;color:#e8ecf5}
.err{background:#3a1622;color:#ff9db1;padding:9px 12px;border-radius:8px;
font-size:13px;margin-bottom:12px;text-align:center}
.ok{background:#163a1e;color:#9bffb1;padding:9px 12px;border-radius:8px;font-size:13px;margin-bottom:12px;text-align:center}
.divider{display:flex;align-items:center;gap:12px;margin:16px 0;color:#4a5580;font-size:12px}
.divider:before,.divider:after{content:"";flex:1;height:1px;background:#1e2844}
.tab{display:flex;margin-bottom:18px;border-radius:10px;background:#0d1428;overflow:hidden}
.tab button{flex:1;padding:10px;border:0;background:transparent;color:#8b96b3;font-size:13px;cursor:pointer;border-radius:0}
.tab button.on{background:#5b6cff;color:#fff}
.hide{display:none}
.tg-info{font-size:12px;color:#6a75a0;margin-bottom:16px;text-align:center;line-height:1.5}
</style>
<div class=card>
<div class=tab>
<button id=t1 class=on onclick="switchTab(1)">🔑 Пароль</button>
<button id=t2 onclick="switchTab(2)">✈️ Telegram</button>
</div>

<!-- Пароль -->
<div id=pane1>
<form method=post action=/login>
<!--ERR-->
<input type=password name=password placeholder="Пароль" autofocus required>
<button type=submit>Войти</button>
</form>
</div>

<!-- Telegram -->
<div id=pane2 class=hide>
<p>Авторизация через бота</p>
<div class=tg-info>Напишите <b>/login</b> боту <b>@Jarvisvvp_bot</b>,<br>затем нажмите «Получить код»</div>
<div id=tg-status></div>
<button class=sec onclick="requestTgCode()">📱 Получить код</button>
<div id=tg-code-block class=hide style=margin-top:16px>
<input id=tg-code placeholder="6 цифр из Telegram" maxlength=6 autocomplete=off inputmode=numeric>
<button onclick="verifyTgCode()">Войти</button>
</div>
</div>
</div>

<script>
let tab=1;
function switchTab(n){tab=n;['t1','t2'].forEach((id,i)=>document.getElementById(id).className=i+1===n?'on':'');['pane1','pane2'].forEach((id,i)=>document.getElementById(id).className=i+1===n?'':'hide')}
function status(msg,ok){document.getElementById('tg-status').innerHTML=ok?'<div class=ok>'+msg+'</div>':'<div class=err>'+msg+'</div>'}
async function requestTgCode(){try{let r=await fetch('/api/auth/request-code',{method:'POST'});let d=await r.json();if(d.ok){status('Код отправлен в Telegram!',1);document.getElementById('tg-code-block').className='';document.getElementById('tg-code').focus()}else{status(d.error||'Ошибка',0)}}catch(e){status('Ошибка сети',0)}}
let _checking=0;
async function verifyTgCode(){let code=document.getElementById('tg-code').value.trim();if(code.length!==6){status('Введите 6 цифр',0);return}try{let r=await fetch('/api/auth/verify-code',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code})});let d=await r.json();if(d.ok){document.cookie='axiom_auth='+d.session_id+';path=/;max-age='+(30*24*3600);window.location.href='/'}else{status(d.error||'Неверный код',0)}}catch(e){status('Ошибка сети',0)}}
document.getElementById('tg-code').addEventListener('keydown',e=>{if(e.key==='Enter')verifyTgCode()});
</script>
</html>"""


@app.middleware("http")
async def _auth_gate(request: Request, call_next):
    # Если нет пароля И мы на локальной машине — защита выключена
    if not _AUTH_PW:
        host = (request.headers.get("host") or "").split(":")[0]
        if host in ("127.0.0.1", "localhost", "::1", "0.0.0.0"):
            return await call_next(request)
        # На внешнем IP/домене — Telegram-защита активна всегда
    path = request.url.path
    if path in _AUTH_OPEN:
        return await call_next(request)
    # Возврат из Google после согласия на Контакты: пульт могли открыть по IP, а
    # Google вернёт на nip.io (там cookie входа нет). Пускаем только со state,
    # подписанным нашим же сервером (выдан залогиненному, живёт 15 минут).
    if path == "/api/gcal/callback":
        from integrations import google_contacts_write as _gcw
        if _gcw.state_ok(request.query_params.get("state", "")):
            return await call_next(request)
    # /wa/* — внутренний мост для Node-процессов WhatsApp. Проверять «запрос с
    # localhost» нельзя: nginx сам ходит на 127.0.0.1, и снаружи всё выглядело бы
    # локальным. Поэтому только по токену, который пульт отдаёт своим процессам.
    if path.startswith("/wa/"):
        if _hmac.compare_digest(request.headers.get("x-axiom-wa", ""), WA_TOKEN):
            return await call_next(request)
        return JSONResponse({"error": "нет доступа"}, status_code=403)
    # /jarvis/* — Джарвис (agent-bot на этом же сервере) пишет итоги дня в «Игру».
    # Ключ JARVIS_GAME_TOKEN лежит в .env обоих; пустой ключ — вход закрыт.
    if path.startswith("/jarvis/"):
        key = _os_auth.environ.get("JARVIS_GAME_TOKEN", "")
        if key and _hmac.compare_digest(request.headers.get("x-axiom-jarvis", ""), key):
            return await call_next(request)
        return JSONResponse({"error": "нет доступа"}, status_code=403)
    cookie = request.cookies.get(_AUTH_COOKIE, "")
    # Проверка: пароль ИЛИ Telegram-сессия
    pw_ok = _AUTH_PW and _hmac.compare_digest(cookie, _auth_token())
    tg_ok = bool(cookie) and _bot_auth.check_session(cookie)
    if pw_ok or tg_ok:
        return await call_next(request)
    if path.startswith("/api/"):
        return JSONResponse({"error": "нужен вход в пульт"}, status_code=401)
    return RedirectResponse("/login", status_code=302)


@app.get("/login")
def login_page() -> HTMLResponse:
    return HTMLResponse(_LOGIN_HTML.replace("<!--ERR-->", ""))


@app.post("/login")
async def login_submit(request: Request):
    form = await request.form()
    pw = (form.get("password") or "").strip()
    if _AUTH_PW and _hmac.compare_digest(pw, _AUTH_PW):
        index_html = (BASE_DIR / "index.html").read_text(encoding="utf-8")
        # Те же no-cache заголовки, что и на «/». Без них браузер кэшировал пульт
        # под адресом /login — а именно там оператор и остаётся после входа
        # (…:8000/login#campaigns). После деплоя приходила СТАРАЯ страница: кнопка
        # обновления висела снова, хотя сервер уже обновился.
        resp = HTMLResponse(index_html, status_code=200, headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        })
        resp.set_cookie(_AUTH_COOKIE, _auth_token(), max_age=60 * 60 * 24 * 30,
                        httponly=True, samesite="lax")
        return resp
    return HTMLResponse(
        _LOGIN_HTML.replace("<!--ERR-->", '<div class=err>Неверный пароль</div>'),
        status_code=401,
    )


# --------------------------------------------------------------------------- #
#  Telegram bot auth (через @Jarvisvvp_bot)                                   #
# --------------------------------------------------------------------------- #
from channels import bot_auth as _bot_auth


@app.post("/api/auth/request-code")
async def tg_auth_request_code(request: Request) -> JSONResponse:
    """Запросить код авторизации через Telegram-бота."""
    result = _bot_auth.request_code()
    return JSONResponse(result)


@app.post("/api/auth/verify-code")
async def tg_auth_verify_code(payload: dict = Body(...)) -> JSONResponse:
    """Проверить код и создать сессию."""
    code = (payload.get("code") or "").strip()
    if len(code) != 6 or not code.isdigit():
        return JSONResponse({"ok": False, "error": "Код — 6 цифр"})
    result = _bot_auth.verify_code(code)
    return JSONResponse(result)


@app.get("/logout")
def logout() -> RedirectResponse:
    resp = RedirectResponse("/login", status_code=302)
    resp.delete_cookie(_AUTH_COOKIE)
    return resp


def _split_tags(raw: str | None) -> list[str]:
    return [t.strip() for t in (raw or "").split(",") if t.strip()]


def _seed_accounts(conn) -> None:
    """Если аккаунтов нет — заводим текущий залогиненный, чтобы было видно «кто есть кто»."""
    n = conn.execute("SELECT COUNT(*) c FROM accounts").fetchone()["c"]
    if n == 0:
        conn.execute(
            "INSERT INTO accounts (label, phone, username, role, status, daily_limit, notes) "
            "VALUES (?,?,?,?,?,?,?)",
            ("Основной", "+79288520610", "iivairf", "sdr", "active", 15, "Текущая залогиненная сессия"),
        )


# --------------------------------------------------------------------------- #
@app.get("/")
def index() -> FileResponse:
    # no-cache: пульт — один файл, который часто правится. Без этого браузер держит
    # СТАРЫЙ index.html из кэша и крутит старый скрипт (жалоба: «страница сама
    # перезагружается каждые ~20с» — это был авто-рефреш из давно удалённой версии,
    # живший в кэше). Заставляем браузер каждый раз брать свежую версию.
    return FileResponse(INDEX_HTML, headers={
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
    })


# ---- Дашборд -------------------------------------------------------------- #
@app.get("/api/stats")
def stats() -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        by_status = {r["status"]: r["c"] for r in conn.execute("SELECT status, COUNT(*) c FROM contacts GROUP BY status")}
        total = conn.execute("SELECT COUNT(*) c FROM contacts").fetchone()["c"]
        msg_in = conn.execute("SELECT COUNT(*) c FROM messages WHERE direction='in'").fetchone()["c"]
        msg_out = conn.execute("SELECT COUNT(*) c FROM messages WHERE direction='out'").fetchone()["c"]
        meetings = conn.execute("SELECT COUNT(*) c FROM deals WHERE meeting_at IS NOT NULL").fetchone()["c"]
        acc_by = {r["status"]: r["c"] for r in conn.execute("SELECT status, COUNT(*) c FROM accounts GROUP BY status")}
        acc = acc_by.get("active", 0)

        def _count(sql: str) -> int:
            try:
                return conn.execute(sql).fetchone()["c"]
            except Exception:  # noqa: BLE001
                return 0

        # Живые прокси = пул + те, что выданы аккаунтам напрямую. Считать только пул
        # было неверно: купленные через Proxy6 пишутся сразу в accounts.proxy, минуя
        # таблицу proxies, поэтому на дашборде они не отображались вовсе — «живых
        # прокси 0» при оплаченном парке. Уникальность по строке адреса, чтобы один
        # прокси, лежащий и в пуле, и в карточке, не посчитался дважды.
        proxies_alive = _count(
            "SELECT COUNT(*) c FROM ("
            "  SELECT DISTINCT proxy AS p FROM accounts"
            "   WHERE proxy IS NOT NULL AND proxy<>'' AND COALESCE(proxy_alive,1)<>0"
            "  UNION"
            "  SELECT DISTINCT 'pool:'||id FROM proxies"
            "   WHERE status='alive' AND COALESCE(assigned_to,0)=0"
            ")")
        chats_cat = _count("SELECT COUNT(*) c FROM chats")
        campaigns_running = _count("SELECT COUNT(*) c FROM campaigns WHERE status='running'")
        campaigns_total = _count("SELECT COUNT(*) c FROM campaigns")
        hits_new = _count("SELECT COUNT(*) c FROM chat_hits WHERE status='new'")
        ai_agents = _count("SELECT COUNT(*) c FROM ai_agents WHERE active=1")
        upcoming = _count("SELECT COUNT(*) c FROM deals WHERE meeting_at >= datetime('now')")
    funnel = [{"key": k, "label": lbl, "count": by_status.get(k, 0)} for k, lbl in FUNNEL]
    # Состояние ПРИЁМА — на главный экран. Тумблер слушателя живёт в «Парсере», в
    # блоке «Слушатель по ключам», и читается как настройка лидгена — а гасит он
    # заодно приём ответов, авто-ответ агента и весь дожим (планировщик шлёт только
    # через соединения слушателя). Именно поэтому 26.08 его выключили и не заметили:
    # три с половиной часа система была глухой, а на дашборде всё выглядело исправно.
    try:
        from channels import listener as _lst
        with database.get_conn() as c2:      # соединение выше уже закрыто (вышли из with)
            listen_enabled = database.get_setting(c2, "listener_enabled", "on") != "off"
        listening = sum(1 for v in _lst.STATUS.get("accounts", {}).values() if v.get("ok"))
    except Exception:  # noqa: BLE001 — слушатель мог не подняться, дашборд не роняем
        listen_enabled, listening = False, 0
    return JSONResponse({
        "total": total, "funnel": funnel,
        "listener": {"enabled": listen_enabled, "listening": listening},
        "messages": {"in": msg_in, "out": msg_out, "total": msg_in + msg_out},
        "meetings": meetings, "agents": acc,
        "accounts": {"active": acc_by.get("active", 0), "warming": acc_by.get("warming", 0),
                     "banned": acc_by.get("banned", 0), "total": sum(acc_by.values())},
        "resources": {"proxies_alive": proxies_alive, "chats": chats_cat, "ai_agents": ai_agents},
        "marketing": {"campaigns_running": campaigns_running, "campaigns_total": campaigns_total,
                      "hits_new": hits_new, "msg_out": msg_out, "msg_in": msg_in},
        "tasks": {"meetings": meetings, "upcoming": upcoming},
    })


# Направления, на которых Василий зарабатывает: строки сводной таблицы дашборда.
# match — подстроки имени воронки CRM (pipelines.name), регистр не важен. Воронки
# нет — строка всё равно показывается, с пометкой «нет воронки», чтобы дыра была видна.
_DIRECTIONS = [
    {"key": "vibe", "title": "ИИ100Вайб", "what": "клиенты для бизнеса, автоматизация, ИИ-агенты",
     "match": ["ии100вайб", "100вайб"], "won": "клиентов"},
    {"key": "proryv", "title": "ИИ-Прорыв", "what": "обучение вайбкодингу, система клиентов, контент-завод",
     "match": ["ии-прорыв", "прорыв"], "won": "участников"},
    {"key": "mind", "title": "Курс мышления и состояния", "what": "курс + терапия",
     "match": ["мышлен", "состоян", "терап"], "won": "участников"},
    {"key": "coop", "title": "Кооператив", "what": "квартиры под 1%, команда работает",
     "match": ["гпкооп", "кооп"], "won": "сделок"},
    {"key": "krym", "title": "ГГКрым", "what": "усадьба в Крыму",
     "match": ["ггкрым", "крым"], "won": "сделок"},
    {"key": "net", "title": "Нетворк (партнёры)", "what": "консультанты, тренеры, риэлторы — партнёрства",
     "match": ["нетворк", "партн"], "won": "партнёров"},
]
_REPLIED = ("in_dialog", "meeting_set", "met", "won")   # «сказал интересно» и дальше
_MEETING = ("meeting_set", "met", "won")
_PROG_CACHE: dict = {"ts": 0.0, "n": None}


def _progressive_members() -> int | None:
    """Участников в сообществе «Прогрессивные» — у бота сообщества, кэш 10 минут."""
    import time as _t
    if _t.time() - _PROG_CACHE["ts"] < 600:
        return _PROG_CACHE["n"]
    n = None
    try:
        from channels import invite_links as _il
        if _il.available():
            n = int(_il._bot("getChatMemberCount", chat_id=_il._chat_id()))
    except Exception:  # noqa: BLE001 — бот недоступен (локально его нет), таблицу не роняем
        n = None
    _PROG_CACHE.update(ts=_t.time(), n=n)
    return n


@app.get("/api/stats/directions")
def stats_directions() -> JSONResponse:
    """Сводная таблица дашборда: цифры по направлениям заработка + сообщество,
    риэлторы и партнёры-консультанты. Касания — исходящие сообщения людям этой
    воронки/сегмента за сегодня / 7 / 30 дней (время в базе — UTC)."""
    periods = {"day": "-1 day", "week": "-7 days", "month": "-30 days"}
    with database.get_conn() as conn:
        pipes = conn.execute(f"SELECT id, name FROM pipelines ORDER BY {database.PIPELINE_ORDER}").fetchall()
        prank = {p["id"]: i for i, p in enumerate(pipes)}

        def touches(where_contact: str, params: tuple = ()) -> dict:
            out = {}
            for k, delta in periods.items():
                cond = "date(m.ts)=date('now')" if k == "day" else f"m.ts >= datetime('now','{delta}')"
                out[k] = conn.execute(
                    f"SELECT COUNT(DISTINCT m.contact_id) c FROM messages m "
                    f"WHERE m.direction='out' AND {cond} AND m.contact_id IN ({where_contact})",
                    params).fetchone()["c"]
            return out

        # 30 дней по дням (UTC), старые слева: сколько разных людей за день
        days = [r["d"] for r in conn.execute(
            "WITH RECURSIVE t(i) AS (SELECT 29 UNION ALL SELECT i-1 FROM t WHERE i>0) "
            "SELECT date('now', '-' || i || ' days') d FROM t")]

        def daily(where_contact: str, params: tuple = (), direction: str = "out") -> list:
            got = {r["d"]: r["c"] for r in conn.execute(
                f"SELECT date(m.ts) d, COUNT(DISTINCT m.contact_id) c FROM messages m "
                f"WHERE m.direction=? AND m.ts >= date('now','-29 days') "
                f"AND m.contact_id IN ({where_contact}) GROUP BY date(m.ts)",
                (direction, *params))}
            return [got.get(x, 0) for x in days]

        import json as _json
        try:
            goals = _json.loads(database.get_setting(conn, "direction_goals", "{}") or "{}")
        except ValueError:
            goals = {}
        all_ids: list = []
        rows = []
        for d in _DIRECTIONS:
            ids = [p["id"] for p in pipes
                   if any(s in (p["name"] or "").lower() for s in d["match"])]
            row = {k: d[k] for k in ("key", "title", "what", "won")}
            row["_rank"] = min((prank[i] for i in ids), default=10**6)
            row["goal"] = goals.get(d["key"])
            cids = _direction_campaign_ids(conn, d, ids)
            row["camps"] = len(cids)
            row["camps_running"] = conn.execute(
                f"SELECT COUNT(*) c FROM campaigns WHERE status='running' AND id IN ({','.join('?' * len(cids)) or 'NULL'})",
                cids).fetchone()["c"] if cids else 0
            row["team"] = conn.execute(
                f"SELECT COUNT(DISTINCT account_id) c FROM campaign_accounts WHERE campaign_id IN ({','.join('?' * len(cids))})",
                cids).fetchone()["c"] if cids else 0
            if not ids:
                row["no_pipeline"] = True
                rows.append(row)
                continue
            all_ids += ids
            q = ",".join("?" * len(ids))
            st = {r["stage"] or "new": r["n"] for r in conn.execute(
                f"SELECT stage, COUNT(*) n FROM deals WHERE COALESCE(archived,0)=0 "
                f"AND pipeline_id IN ({q}) GROUP BY stage", ids)}
            row.update(
                total=sum(st.values()),
                replied=sum(st.get(s, 0) for s in _REPLIED),
                meetings=sum(st.get(s, 0) for s in _MEETING),
                won_n=st.get("won", 0),
                touches=touches(f"SELECT contact_id FROM deals WHERE COALESCE(archived,0)=0 "
                                f"AND pipeline_id IN ({q})", tuple(ids)),
                spark=daily(f"SELECT contact_id FROM deals WHERE COALESCE(archived,0)=0 "
                            f"AND pipeline_id IN ({q})", tuple(ids)),
                # клиенты за текущий месяц: переходы на «сделку» (история с 04.12.2026)
                # плюс сделки на этапе «сделка», обновлённые в этом месяце
                won_month=conn.execute(
                    f"SELECT COUNT(*) c FROM (SELECT deal_id id FROM game_stage_moves "
                    f"WHERE to_stage='won' AND ts >= date('now','start of month') AND pipeline_id IN ({q}) "
                    f"UNION SELECT id FROM deals WHERE stage='won' AND COALESCE(archived,0)=0 "
                    f"AND updated_at >= date('now','start of month') AND pipeline_id IN ({q}))",
                    (*ids, *ids)).fetchone()["c"],
            )
            rows.append(row)

        # Риэлторы: каналы/чаты недвижимости в каталоге + люди сегмента «недвижимость».
        realty_chats = conn.execute(
            "SELECT COUNT(*) c FROM chats WHERE topic LIKE '%недвиж%' OR title LIKE '%риел%' "
            "OR title LIKE '%риэл%' OR title LIKE '%Риел%' OR title LIKE '%Риэл%'").fetchone()["c"]
        realty_sql = ("SELECT id FROM contacts WHERE deleted_at IS NULL AND COALESCE(is_test,0)=0 "
                      "AND (segment='недвижимость' OR niche LIKE '%недвиж%' OR niche LIKE '%риел%' "
                      "OR niche LIKE '%риэл%' OR id IN (SELECT contact_id FROM campaign_contacts "
                      "WHERE campaign_id IN (SELECT id FROM campaigns WHERE name LIKE '%риел%' "
                      "OR name LIKE '%риэл%' OR name LIKE '% АН %' OR name LIKE '%Агентства недвиж%')))")

        # Партнёры: консультанты и тренеры (ниша + контакты партнёрских кампаний).
        partner_sql = ("SELECT id FROM contacts WHERE deleted_at IS NULL AND COALESCE(is_test,0)=0 "
                       "AND (niche LIKE '%консалт%' OR niche LIKE '%тренинг%' OR niche LIKE '%тренер%' "
                       "OR niche LIKE '%коуч%' OR id IN (SELECT contact_id FROM campaign_contacts "
                       "WHERE campaign_id IN (SELECT id FROM campaigns WHERE name LIKE '%Нетворкинг%' "
                       "OR name LIKE '%Консалт%' OR name LIKE '%партн%')))")

        def segment(sql: str) -> dict:
            base = conn.execute(f"SELECT COUNT(*) c FROM ({sql})").fetchone()["c"]
            # ответили = было хоть одно входящее; активные = писали нам за 30 дней
            replied = conn.execute(
                f"SELECT COUNT(DISTINCT contact_id) c FROM messages WHERE direction='in' "
                f"AND contact_id IN ({sql})").fetchone()["c"]
            active = conn.execute(
                f"SELECT COUNT(DISTINCT contact_id) c FROM messages WHERE direction='in' "
                f"AND ts >= datetime('now','-30 days') AND contact_id IN ({sql})").fetchone()["c"]
            interested = conn.execute(
                f"SELECT COUNT(DISTINCT contact_id) c FROM deals WHERE COALESCE(archived,0)=0 "
                f"AND stage IN ('in_dialog','meeting_set','met','won') AND contact_id IN ({sql})"
            ).fetchone()["c"]
            return {"base": base, "replied": replied, "active": active,
                    "interested": interested, "touches": touches(sql), "spark": daily(sql)}

        # Итог по всем направлениям для плиток KPI: касания и ответы по дням,
        # встречи и клиенты — по переходам этапов (история переходов с 04.12.2026).
        trend: dict = {"days": days}
        if all_ids:
            q = ",".join("?" * len(all_ids))
            dsql = f"SELECT contact_id FROM deals WHERE COALESCE(archived,0)=0 AND pipeline_id IN ({q})"
            trend["out"] = daily(dsql, tuple(all_ids), "out")
            trend["in"] = daily(dsql, tuple(all_ids), "in")
            for key, stages in (("meet", ("meeting_set",)), ("won", ("won",))):
                got = {r["d"]: r["c"] for r in conn.execute(
                    f"SELECT date(ts) d, COUNT(DISTINCT deal_id) c FROM game_stage_moves "
                    f"WHERE ts >= date('now','-29 days') AND pipeline_id IN ({q}) "
                    f"AND to_stage IN ({','.join('?' * len(stages))}) GROUP BY date(ts)",
                    (*all_ids, *stages))}
                trend[key] = [got.get(x, 0) for x in days]
        prog_goal = int(database.get_setting(conn, "progressive_goal", "100") or 100)

        rows.sort(key=lambda r: r.pop("_rank"))   # в порядке воронок, без воронки — в конце
        realty = segment(realty_sql)
        realty["chats"] = realty_chats
        partners = segment(partner_sql)
    return JSONResponse({"directions": rows, "progressive": _progressive_members(),
                         "progressive_goal": prog_goal, "trend": trend,
                         "realty": realty, "partners": partners})


def _direction_links(conn) -> dict:
    """Ручные привязки кампаний к направлениям: {key: {"add": [ids], "drop": [ids]}}."""
    import json as _json
    try:
        v = _json.loads(database.get_setting(conn, "direction_campaigns", "{}") or "{}")
    except ValueError:
        v = {}
    return v if isinstance(v, dict) else {}


def _direction_campaign_ids(conn, d: dict, pipe_ids: list | None = None) -> list:
    """Кампании направления: сами — по воронке (campaigns.pipeline_id), плюс привязанные
    вручную, минус отвязанные вручную. Архивные не берём."""
    if pipe_ids is None:
        pipe_ids = [p["id"] for p in conn.execute("SELECT id, name FROM pipelines")
                    if any(x in (p["name"] or "").lower() for x in d["match"])]
    link = _direction_links(conn).get(d["key"]) or {}
    add, drop = set(link.get("add") or []), set(link.get("drop") or [])
    auto = set()
    if pipe_ids:
        auto = {r["id"] for r in conn.execute(
            f"SELECT id FROM campaigns WHERE pipeline_id IN ({','.join('?' * len(pipe_ids))})", pipe_ids)}
    ids = (auto | add) - drop
    if not ids:
        return []
    return [r["id"] for r in conn.execute(
        f"SELECT id FROM campaigns WHERE COALESCE(archived,0)=0 AND id IN ({','.join('?' * len(ids))}) "
        f"ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'paused' THEN 1 WHEN 'draft' THEN 2 ELSE 3 END, id DESC",
        list(ids))]


@app.get("/api/stats/direction/{key}/campaigns")
def stats_direction_campaigns(key: str) -> JSONResponse:
    """Кампании направления, у каждой — команда аккаунтов и цифры по каждому аккаунту:
    отправлено (всего / 7 дней), ответили, заявки (сделка «интересно» и дальше)."""
    d = next((x for x in _DIRECTIONS if x["key"] == key), None)
    if not d:
        return JSONResponse({"error": "нет такого направления"}, status_code=404)
    with database.get_conn() as conn:
        cids = _direction_campaign_ids(conn, d)
        manual = set((_direction_links(conn).get(key) or {}).get("add") or [])
        notest = "AND cc.contact_id NOT IN (SELECT id FROM contacts WHERE COALESCE(is_test,0)=1)"
        stg = ",".join("'" + x + "'" for x in _REPLIED)
        camps = []
        for cid in cids:
            c = conn.execute("SELECT id, name, status, channel, pipeline_id FROM campaigns WHERE id=?",
                             (cid,)).fetchone()
            # по аккаунтам: кто сколько отправил и кто из получателей ответил
            # Касание = первое сообщение или «стук» тихого номера (knock_at при пустом
            # sent_at): у кампаний со стуком sent_at ставится только тем, кто ответил.
            # Ответ засчитываем аккаунту, которому человек ответил после касания.
            per = {r["a"]: dict(r) for r in conn.execute(
                f"SELECT cc.account_id a, COUNT(*) sent, "
                f"SUM(COALESCE(cc.knock_at, cc.sent_at) >= datetime('now','-7 days')) week, "
                f"SUM(EXISTS(SELECT 1 FROM messages m WHERE m.contact_id=cc.contact_id AND m.direction='in' "
                f"    AND (cc.account_id IS NULL OR m.account_id=cc.account_id) "
                f"    AND m.ts >= COALESCE(cc.knock_at, cc.sent_at))) replied, "
                f"SUM(EXISTS(SELECT 1 FROM deals dl WHERE dl.contact_id=cc.contact_id "
                f"    AND COALESCE(dl.archived,0)=0 AND dl.stage IN ({stg}))) leads "
                f"FROM campaign_contacts cc WHERE cc.campaign_id=? "
                f"AND COALESCE(cc.knock_at, cc.sent_at) IS NOT NULL {notest} "
                f"GROUP BY cc.account_id", (cid,))}
            team_ids = [r["account_id"] for r in conn.execute(
                "SELECT account_id FROM campaign_accounts WHERE campaign_id=?", (cid,))]
            team = []
            for aid in list(dict.fromkeys(team_ids + [a for a in per if a and a not in team_ids])):
                a = conn.execute("SELECT id, label, phone, tg_name, status, spam_status, frozen_at, "
                                 "session_alive, kind FROM accounts WHERE id=?", (aid,)).fetchone()
                st = per.get(aid) or {}
                state = "живой"
                if a is None:
                    state = "удалён"
                elif a["status"] == "archived":
                    state = "в архиве"
                elif a["frozen_at"]:
                    state = "заморожен"
                elif (a["spam_status"] or "") == "limited":
                    state = "спамблок"
                elif a["status"] == "warming":
                    state = "на прогреве"
                team.append({"id": aid, "in_team": aid in team_ids,
                             "name": (a["tg_name"] or a["label"] or a["phone"]) if a else f"#{aid}",
                             "phone": a["phone"] if a else None, "state": state,
                             "sent": st.get("sent") or 0, "week": st.get("week") or 0,
                             "replied": st.get("replied") or 0, "leads": st.get("leads") or 0})
            team.sort(key=lambda x: (-x["in_team"], -x["sent"]))
            tot = {k: sum(t[k] for t in team) for k in ("sent", "week", "replied", "leads")}
            camps.append({**dict(c), **tot, "team": team, "manual": cid in manual})
        others = [dict(r) for r in conn.execute(
            f"SELECT id, name, status FROM campaigns WHERE COALESCE(archived,0)=0 "
            f"{'AND id NOT IN (' + ','.join('?' * len(cids)) + ')' if cids else ''} ORDER BY id DESC", cids)]
    return JSONResponse({"key": key, "campaigns": camps, "others": others})


@app.post("/api/stats/direction/{key}/link")
def stats_direction_link(key: str, payload: dict = Body(default={})) -> JSONResponse:
    """Привязать (on=true) или отвязать (on=false) кампанию от направления. Кампанию
    не меняет — только отметка в настройках, рассылка идёт как шла."""
    import json as _json
    if key not in {x["key"] for x in _DIRECTIONS}:
        return JSONResponse({"ok": False, "error": "нет такого направления"}, status_code=400)
    try:
        cid = int(payload.get("campaign_id"))
    except (TypeError, ValueError):
        return JSONResponse({"ok": False, "error": "нужен campaign_id"}, status_code=400)
    on = bool(payload.get("on", True))
    with database.get_conn() as conn:
        links = _direction_links(conn)
        lk = links.setdefault(key, {})
        add, drop = set(lk.get("add") or []), set(lk.get("drop") or [])
        if on:
            add.add(cid); drop.discard(cid)
        else:
            add.discard(cid); drop.add(cid)
        lk["add"], lk["drop"] = sorted(add), sorted(drop)
        database.set_setting(conn, "direction_campaigns", _json.dumps(links))
    return JSONResponse({"ok": True})


@app.post("/api/stats/direction_goal")
def stats_direction_goal(payload: dict = Body(default={})) -> JSONResponse:
    """Цель направления: клиентов в месяц. goal=0 — убрать цель."""
    import json as _json
    key = (payload.get("key") or "").strip()
    if key not in {d["key"] for d in _DIRECTIONS}:
        return JSONResponse({"ok": False, "error": "нет такого направления"}, status_code=400)
    try:
        n = int(payload.get("goal") or 0)
    except (TypeError, ValueError):
        return JSONResponse({"ok": False, "error": "цель — целое число"}, status_code=400)
    with database.get_conn() as conn:
        try:
            goals = _json.loads(database.get_setting(conn, "direction_goals", "{}") or "{}")
        except ValueError:
            goals = {}
        if n > 0:
            goals[key] = n
        else:
            goals.pop(key, None)
        database.set_setting(conn, "direction_goals", _json.dumps(goals))
    return JSONResponse({"ok": True, "goals": goals})


@app.post("/api/stats/progressive_goal")
def stats_progressive_goal(payload: dict = Body(default={})) -> JSONResponse:
    """Цель по участникам «Прогрессивных» для шкалы на дашборде."""
    try:
        n = int(payload.get("goal") or 0)
    except (TypeError, ValueError):
        n = 0
    if n < 1:
        return JSONResponse({"ok": False, "error": "цель — целое число больше нуля"}, status_code=400)
    with database.get_conn() as conn:
        database.set_setting(conn, "progressive_goal", str(n))
    return JSONResponse({"ok": True, "goal": n})


@app.get("/api/sms/countries")
def sms_countries() -> JSONResponse:
    """hero-sms: баланс + страны с ценой/наличием для tg. READ-ONLY, денег не тратит —
    нужно, чтобы в UI выбрать страну перед регистрацией. Ключ наружу не отдаём."""
    from channels.sms_hero import SmsHeroError, balance, countries
    try:
        bal = balance()
        cs = countries("tg")
        # средняя цена в наличии — прикинуть, на сколько номеров хватит баланса
        avail = [c for c in cs if c["count"] > 0]
        return JSONResponse({"ok": True, "balance": bal, "countries": cs,
                             "available": len(avail)})
    except SmsHeroError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)


@app.post("/api/sms/register")
def sms_register(payload: dict = Body(default={})) -> JSONResponse:
    """Купить номера через hero-sms + опционально прокси через Proxy6 + создать аккаунты.
    ТРАТИТ ДЕНЬГИ: get_number() + proxy6.buy() за каждый номер."""
    from channels.phone_register import buy_and_save
    from channels.sms_hero import SmsHeroError

    country = payload.get("country")
    qty = int(payload.get("qty") or 1)
    label = (payload.get("label") or "").strip()
    proxy_period = int(payload.get("proxy_period") or 0)
    proxy_version = int(payload.get("proxy_version") or 4)

    if not country:
        return JSONResponse({"ok": False, "error": "выбери страну"}, status_code=400)
    if qty < 1 or qty > 10:
        return JSONResponse({"ok": False, "error": "от 1 до 10 номеров за раз"}, status_code=400)
    if proxy_period and proxy_period < 7:
        return JSONResponse({"ok": False, "error": "прокси минимум на 7 дней"}, status_code=400)

    try:
        created = buy_and_save(int(country), qty, label, proxy_period, proxy_version)
    except SmsHeroError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)

    with_paid = sum(1 for a in created if (a.get("proxy") or "").startswith("socks5://"))
    with_mt = sum(1 for a in created if (a.get("proxy") or "").startswith("tg://"))
    without = len(created) - with_paid - with_mt
    parts = []
    if with_paid:
        parts.append(f"{with_paid} с Proxy6 ({proxy_period} дн)")
    if with_mt:
        parts.append(f"{with_mt} с бесплатным MTProto")
    if without:
        parts.append(f"{without} без прокси")
    proxy_note = " · " + ", ".join(parts) if parts else ""

    return JSONResponse({
        "ok": True,
        "msg": f"Куплено {len(created)} номеров{proxy_note}. Подключи через 🔌 Подключить.",
        "accounts": created,
    })


# --- Авто-регистрация (полный цикл) ---


@app.post("/api/auto/register")
def auto_register(payload: dict = Body(default={})) -> JSONResponse:
    """Полная авто-регистрация: купить номер → SMS → Telegram → прокси → упаковка.
    Запускается ОТДЕЛЬНЫМ ПРОЦЕССОМ (не потоком), возвращает task_id для опроса статуса.

    ЗАЧЕМ ОТДЕЛЬНЫЙ ПРОЦЕСС, А НЕ ПОТОК (как было). Раньше регистрация шла в
    threading.Thread внутри процесса пульта, и деплой (рестарт uvicorn) убивал её на
    середине — 29.08 так оборвали ожидание SMS ровно после того, как номер и прокси
    были куплены и деньги списаны: аккаунт не создался, а факт покупки узнали только
    по балансу. Свой subprocess переживает рестарт родителя (та же логика, что у
    campaign_send — Popen, а не Thread), а прогресс лежит в файле, не в памяти
    процесса, которая обнуляется при рестарте вместе с _AUTO_TASKS."""
    import os
    import subprocess
    import sys
    import uuid

    country = payload.get("country")
    qty = int(payload.get("qty") or 1)
    proxy_period = int(payload.get("proxy_period") or 7)
    proxy_version = int(payload.get("proxy_version") or 4)

    if not country:
        return JSONResponse({"ok": False, "error": "выбери страну"}, status_code=400)
    if not config.TG_API_ID or not config.TG_API_HASH:
        return JSONResponse({"ok": False, "error": "Заполни TG_API_ID и TG_API_HASH в .env"}, status_code=400)

    task_id = str(uuid.uuid4())[:8]
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    out_path = LOG_DIR / f"auto_register_{task_id}.json"

    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    args = [sys.executable, "-m", "channels.auto_register",
            "--country", str(country), "--qty", str(qty),
            "--proxy-period", str(proxy_period), "--proxy-version", str(proxy_version)]
    with open(out_path, "w", encoding="utf-8") as f:
        subprocess.Popen(args, cwd=str(BASE_DIR.parent), env=env,
                         stdout=f, stderr=subprocess.STDOUT)
    return JSONResponse({"ok": True, "task_id": task_id})


@app.get("/api/auto/status/{task_id}")
def auto_status(task_id: str) -> JSONResponse:
    """Статус задачи авто-регистрации — читает файл-лог процесса, а не память пульта.
    Так статус переживает рестарт: даже если пульт передеплоили посреди регистрации,
    опрос покажет то, что процесс успел записать, а не «задача не найдена»."""
    safe = "".join(ch for ch in task_id if ch.isalnum())
    out_path = LOG_DIR / f"auto_register_{safe}.json"
    if not out_path.exists():
        return JSONResponse({"ok": False, "error": "задача не найдена"}, status_code=404)
    text = out_path.read_text(encoding="utf-8", errors="replace")
    data = _last_json(text)
    if data is not None:
        return JSONResponse({"done": True, "result": data, "progress": []})
    return JSONResponse({"done": False, "result": {}, "progress": [],
                         "tail": text[-500:]})


@app.get("/api/proxy6/whoami")
def proxy6_whoami() -> JSONResponse:
    """Проверка ключа Proxy6 (PROXY6_API_KEY в .env) — баланс и валюта аккаунта."""
    from channels.proxy6 import Proxy6Error, whoami
    try:
        return JSONResponse({"ok": True, **whoami()})
    except Proxy6Error as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@app.get("/api/proxy6/countries")
def proxy6_countries(version: int = 3) -> JSONResponse:
    """Где у Proxy6 ЕСТЬ прокси и сколько. READ-ONLY, денег не тратит.

    ЗАЧЕМ. Саморегистрация покупает номер, а затем прокси ТОЙ ЖЕ страны: Telegram
    должен видеть вход из страны номера, иначе SMS часто не доставляется (проверено
    29.08 на номере ЮАР — код не пришёл именно из-за отката на прокси без гео).
    Проверить наличие прокси по стране было нечем, и деньги за номер тратились
    вслепую. Теперь список стран виден ДО покупки номера.

    version по умолчанию 3 (IPv4 Shared) — самый дешёвый вариант, на котором и
    считается бюджет; 4 — индивидуальный IPv4, 6 — IPv6."""
    from channels.proxy6 import Proxy6Error, available, countries
    try:
        codes = countries(version)
        out = []
        for c in codes[:60]:          # запросов много, ограничиваем разумным числом
            try:
                out.append({"country": c, "count": available(c, version)})
            except Proxy6Error:
                continue
        out.sort(key=lambda x: -x["count"])
        return JSONResponse({"ok": True, "version": version,
                             "countries": [c for c in out if c["count"] > 0]})
    except Proxy6Error as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)


@app.post("/api/proxy6/price_bulk")
def proxy6_price_bulk(payload: dict = Body(...)) -> JSONResponse:
    """Сколько СПИШЕТСЯ по факту за выбранные аккаунты — до самой покупки. Проверка
    цены идёт ОДИН раз на всё выбранное количество (Proxy6 считает по count), не по
    странам отдельно — цена одинакова для версии/срока независимо от страны."""
    import phone_geo
    from channels.proxy6 import Proxy6Error, price
    ids = [int(x) for x in (payload.get("ids") or []) if str(x).isdigit()]
    period = int(payload.get("period") or 30)
    version = int(payload.get("version") or 4)
    if not ids:
        return JSONResponse({"error": "ничего не выбрано"}, status_code=400)
    with database.get_conn() as conn:
        qm = ",".join("?" * len(ids))
        rows = conn.execute(f"SELECT id, phone, country FROM accounts WHERE id IN ({qm})", ids).fetchall()
    known = [r["id"] for r in rows if r["country"] or phone_geo.detect(r["phone"])]
    skipped = len(ids) - len(known)
    if not known:
        return JSONResponse({"error": "ни у одного выбранного аккаунта не определена страна"}, status_code=400)
    try:
        p = price(count=len(known), period=period, version=version)
    except Proxy6Error as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return JSONResponse({"ok": True, **p, "accounts": len(known), "skipped_no_country": skipped})


# ---- Мои агенты (аккаунты) ------------------------------------------------ #
def _days_since(ts: str | None) -> int | None:
    """Сколько дней прошло с даты ts (SQLite datetime, UTC). None — если не распарсили.
    Нужно для колонки «жив N дней» = живучесть аккаунта с момента покупки."""
    if not ts:
        return None
    from datetime import datetime
    try:
        dt = datetime.fromisoformat(str(ts).replace("T", " ").split(".")[0])
    except (ValueError, TypeError):
        return None
    return max(0, (datetime.utcnow() - dt).days)


_BIO_STYLE_KEY = "bio_style_history"     # app_settings: JSON-список последних инструкций (новые — первыми)
_BIO_STYLE_KEEP = 10                     # храним с запасом, в диалоге показываем 3


def _bio_style_history() -> list[str]:
    with database.get_conn() as conn:
        raw = database.get_setting(conn, _BIO_STYLE_KEY, "[]")
    try:
        items = json.loads(raw or "[]")
    except (ValueError, TypeError):       # руками покорёженное значение — не роняем пульт из-за истории
        return []
    return [str(x) for x in items if isinstance(x, str) and x.strip()][:_BIO_STYLE_KEEP]


def _bio_style_remember(style: str) -> None:
    """Инструкцию — в начало истории, дубли убираем (повтор темы не должен вытеснять остальные)."""
    style = (style or "").strip()
    if not style:
        return
    items = [style] + [s for s in _bio_style_history() if s.strip().lower() != style.lower()]
    with database.get_conn() as conn:
        database.set_setting(conn, _BIO_STYLE_KEY, json.dumps(items[:_BIO_STYLE_KEEP], ensure_ascii=False))


@app.get("/api/accounts/bio_styles")
def bio_styles() -> JSONResponse:
    """Для диалога «✨ Оформить»: прошлые инструкции + примеры того, что ИИ по ним выдал."""
    database.init_db()
    with database.get_conn() as conn:
        samples = [
            {"label": r["label"], "bio": r["description"]}
            for r in conn.execute(
                "SELECT label, description FROM accounts WHERE description IS NOT NULL "
                "AND TRIM(description)<>'' ORDER BY id DESC LIMIT 5")
        ]
    return JSONResponse({"ok": True, "history": _bio_style_history(), "samples": samples})


@app.post("/api/accounts/bio_variants")
def bio_variants(payload: dict = Body(default={})) -> JSONResponse:
    """Генератор вариантов bio для превью в диалоге «Оформить»: оператор задаёт бриф,
    видит N вариантов, отмечает удачные — они уйдут пулом в упаковку (каждому свой)."""
    from channels.profile_gen import generate_bio_variants
    brief = (payload.get("brief") or "").strip()
    link = (payload.get("link") or "").strip()
    count = max(1, min(int(payload.get("count") or 6), 12))
    gender = (payload.get("gender") or "").strip() or None
    variants = generate_bio_variants(brief, count=count, link=link or None, gender=gender)
    return JSONResponse({"ok": True, "variants": variants})


@app.get("/api/accounts")
def accounts_list() -> JSONResponse:
    import phone_geo
    database.init_db()
    with database.get_conn() as conn:
        _seed_accounts(conn)
        rows = conn.execute("SELECT * FROM accounts ORDER BY id").fetchall()
        # Назначение на ИДУЩИЕ кампании. Отдаём его вместе с аккаунтом, чтобы
        # оператор не поставил один номер в две одновременные рассылки.
        assigned_campaigns: dict[int, list[dict]] = {}
        for x in conn.execute(
            "SELECT ca.account_id, c.id, c.name, c.status "
            "FROM campaign_accounts ca JOIN campaigns c ON c.id=ca.campaign_id "
            "WHERE c.status='running' ORDER BY c.id"
        ):
            assigned_campaigns.setdefault(x["account_id"], []).append({
                "id": x["id"], "name": x["name"], "status": x["status"],
            })
        # сколько чатов «держит»/слушает каждый аккаунт (по инвентаризации, joined_by)
        chats_by = {r["aid"]: r["c"] for r in conn.execute(
            "SELECT joined_by aid, COUNT(*) c FROM chats WHERE joined_by IS NOT NULL "
            "AND in_account='yes' GROUP BY joined_by")}
        # набор слушающих чаты; старый одиночный ключ — фолбэк для настроек до перехода
        listen_csv = database.get_setting(conn, "listen_account_ids")
        if not listen_csv:
            listen_csv = database.get_setting(conn, "listen_account_id") or ""
        listen_ids = {x.strip() for x in listen_csv.split(",") if x.strip()}
        notify_id = database.get_setting(conn, "notify_sender_account_id")
        # начало заморозки: дата Telegram, а пока её нет — из журнала событий
        from channels.appeal import frozen_since
        frozen_from = {r["id"]: r["freeze_since"] or frozen_since(conn, r["id"])
                       for r in rows if r["frozen_at"]}
    out = []
    for r in rows:
        d = dict(r)
        d["freeze_since"] = frozen_from.get(d["id"])
        # Рассчитываем до удаления tg_session из ответа: браузеру нужен только
        # безопасный итог, а не сама строка авторизации.
        d["cold_outreach"] = _cold_outreach_state(d)
        d["tg_connected"] = bool(d.pop("tg_session", None))  # секрет наружу не отдаём
        # Запасная сессия — тоже полноценный доступ к аккаунту. В браузер отдаём только
        # факт наличия: строку не показываем даже оператору, ей нечего делать в UI.
        d["spares"] = sum(bool((d.pop(k, None) or "").strip())
                          for k in ("tg_session_spare", "tg_session_spare2"))
        d["has_spare"] = d["spares"] > 0
        d["chats_count"] = chats_by.get(d["id"], 0)
        # кто шлёт владельцу личное уведомление при назначенной встрече (channels/notify.py)
        d["is_notifier"] = bool(notify_id) and str(d["id"]) == str(notify_id)
        # кто сейчас опрашивает публичные чаты каталога (channels.chat_keywords) — по
        # умолчанию личный номер из .env, назначить аккаунты можно тут же в таблице
        # галочками; их может быть несколько, включая «родные» (чтение чатов им можно)
        d["is_listener"] = str(d["id"]) in listen_ids
        # Назначение аккаунта. Хранимое acc_role в приоритете; если не проставлено
        # (все аккаунты, заведённые до появления поля) — выводим из того, что уже
        # известно: родной по protected, служебный — если он уведомитель или слушатель
        # чатов, остальные боевые. Так список сразу разделён на три вида, без ручной
        # разметки полусотни карточек.
        if not (d.get("acc_role") or "").strip():
            d["acc_role"] = ("own" if d.get("protected")
                             else "service" if (d["is_notifier"] or d["is_listener"])
                             else "combat")
            d["acc_role_auto"] = True
        # страна: сохранённый ISO2 или определяем по номеру на лету (+ готовая надпись с флагом)
        code = d.get("country") or phone_geo.detect(d.get("phone"))
        d["country_label"] = phone_geo.label(code) if code else ""
        d["days_alive"] = _days_since(d.get("bought_at") or d.get("created_at"))
        d["active_campaigns"] = assigned_campaigns.get(d["id"], [])
        d["campaign_available"] = not bool(d["active_campaigns"])
        out.append(d)
    # Родные сверху, за ними служебные, боевые в конце: родных и служебных единицы,
    # и искать их среди полусотни боевых по id — основной источник путаницы.
    # Сортируем здесь, а не в SQL: acc_role у старых записей вычисляется выше.
    role_order = {"own": 0, "service": 1, "combat": 2}
    out.sort(key=lambda a: (role_order.get(a.get("acc_role"), 2), a["id"]))
    return JSONResponse(out)


@app.get("/api/account/{acc_id}/story_contacts")
def account_story_contacts(acc_id: int) -> JSONResponse:
    """Личная записная книжка и наблюдения сториз для одного аккаунта."""
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT s.*, c.name AS crm_name, c.username AS crm_username "
            "FROM account_story_contacts s LEFT JOIN contacts c ON c.id=s.contact_id "
            "WHERE s.account_id=? ORDER BY COALESCE(s.last_story_at,s.first_seen_at) DESC LIMIT 500",
            (acc_id,),
        ).fetchall()
    return JSONResponse([dict(r) for r in rows])


@app.post("/api/settings/listen_account")
def settings_listen_account(payload: dict = Body(...)) -> JSONResponse:
    """Какие аккаунты опрашивают публичные чаты (channels.chat_keywords).

    Аккаунтов может быть несколько: обход каталога — это тысячи запросов истории, и
    размазать их по нескольким номерам безопаснее, чем гнать одним (FloodWait на 13.8ч
    поймали именно так). Сюда можно назначать и «родных» — чтение чужих сообщений в
    публичном чате им разрешено, в отличие от авто-ответа, прогрева и рассылки, где
    фильтр по protected остаётся (listener.py, warmup.py).

    Принимаем и `account_ids` (список — новый режим), и `account_id` (одиночный —
    старые вызовы), чтобы не ломать то, что уже настроено."""
    ids = payload.get("account_ids")
    if ids is None:
        one = payload.get("account_id")
        ids = [one] if one else []
    clean: list[int] = []
    for x in ids:
        try:
            clean.append(int(x))
        except (TypeError, ValueError):
            continue
    with database.get_conn() as conn:
        if clean:
            qm = ",".join("?" * len(clean))
            found = {r["id"] for r in conn.execute(
                f"SELECT id FROM accounts WHERE id IN ({qm})", clean)}
            missing = [i for i in clean if i not in found]
            if missing:
                return JSONResponse({"error": f"аккаунты не найдены: {missing}"}, status_code=404)
        database.set_setting(conn, "listen_account_ids", ",".join(str(i) for i in clean))
        # старый одиночный ключ держим синхронным: его читает фолбэк в _listen_clients
        database.set_setting(conn, "listen_account_id", str(clean[0]) if clean else "")
    return JSONResponse({"ok": True, "account_ids": clean})


@app.get("/api/settings/notify")
def settings_notify_get() -> JSONResponse:
    """Кто уведомляет владельца о назначенных встречах и куда (см. channels/notify.py)."""
    with database.get_conn() as conn:
        return JSONResponse({
            "sender_account_id": database.get_setting(conn, "notify_sender_account_id", "") or None,
            "target": database.get_setting(conn, "notify_owner_target", "") or "",
            "backup_ids": [int(x) for x in (database.get_setting(conn, "notify_backup_ids", "") or "")
                           .split(",") if x.strip().isdigit()],
        })


@app.post("/api/settings/notify_sender")
def settings_notify_sender(payload: dict = Body(...)) -> JSONResponse:
    """Какой аккаунт шлёт уведомления о встречах в личку владельцу — обычно «родной»
    номер, чтобы сообщение выглядело как обычная переписка, а не служебный алерт."""
    acc_id = payload.get("account_id")
    with database.get_conn() as conn:
        if acc_id:
            row = conn.execute(
                "SELECT id FROM accounts WHERE id=? AND tg_session IS NOT NULL AND tg_session<>'' "
                "AND COALESCE(session_alive,1)=1 "
                "AND (session_state IS NULL OR session_state='' OR session_state='alive')",
                (acc_id,)).fetchone()
            if not row:
                return JSONResponse({"error": "выбери аккаунт с живой сессией Telegram"}, status_code=400)
            database.set_setting(conn, "notify_sender_account_id", str(acc_id))
        else:
            database.set_setting(conn, "notify_sender_account_id", "")
    return JSONResponse({"ok": True})


@app.post("/api/settings/notify_backup")
def settings_notify_backup(payload: dict = Body(...)) -> JSONResponse:
    """Резервные отправители уведомлений: если основной не отправит (сессия умерла,
    Telegram придержал номер) — пробуем этих по очереди.

    Без явного списка резервом служил «любой живой аккаунт», а это и боевой
    рассыльщик: уведомление о лиде уходило бы с номера, который прямо сейчас шлёт
    холодные сообщения и первым попадает под PeerFlood. Оператор выбирает 2-3
    служебных — они вне кампаний, их рассылкой не жжёт."""
    ids = payload.get("account_ids") or []
    clean: list[int] = []
    with database.get_conn() as conn:
        for raw in ids:
            try:
                acc_id = int(raw)
            except (TypeError, ValueError):
                continue
            if not conn.execute(
                "SELECT 1 FROM accounts WHERE id=? AND tg_session IS NOT NULL AND tg_session<>'' "
                "AND COALESCE(session_alive,1)=1 "
                "AND (session_state IS NULL OR session_state='' OR session_state='alive')",
                (acc_id,)).fetchone():
                return JSONResponse({"error": "в резерв можно добавить только аккаунт с живой сессией Telegram"}, status_code=400)
            if acc_id not in clean:
                clean.append(acc_id)
        database.set_setting(conn, "notify_backup_ids", ",".join(str(i) for i in clean))
    return JSONResponse({"ok": True, "account_ids": clean})


@app.post("/api/settings/notify_target")
def settings_notify_target(payload: dict = Body(...)) -> JSONResponse:
    """Кому слать уведомления о встречах — телефон (+7...) или @username получателя."""
    target = (payload.get("target") or "").strip()
    with database.get_conn() as conn:
        database.set_setting(conn, "notify_owner_target", target)
    return JSONResponse({"ok": True, "target": target})


@app.get("/api/settings/reply_delay")
def settings_reply_delay_get() -> JSONResponse:
    """Диапазон паузы «увидел → ответил» в диалоге (channels/telegram.py::_reply_delay_range)."""
    with database.get_conn() as conn:
        return JSONResponse({
            "min_sec": int(database.get_setting(conn, "reply_delay_min_sec", "30") or 30),
            "max_sec": int(database.get_setting(conn, "reply_delay_max_sec", "60") or 60),
        })


@app.post("/api/settings/reply_delay")
def settings_reply_delay_set(payload: dict = Body(...)) -> JSONResponse:
    lo = max(1, int(payload.get("min_sec") or 30))
    hi = max(lo, int(payload.get("max_sec") or 60))
    with database.get_conn() as conn:
        database.set_setting(conn, "reply_delay_min_sec", str(lo))
        database.set_setting(conn, "reply_delay_max_sec", str(hi))
    return JSONResponse({"ok": True, "min_sec": lo, "max_sec": hi})


# Модели для живого диалога. Порядок = порядок в списке пульта.
# Claude идёт первым не из вкуса: диалог требует строгой JSON-схемы (реплики, намерение,
# согласовано ли время), а дешёвые провайдеры умеют лишь «верни какой-нибудь JSON» —
# и регулярно отдают пустоту, что означает молчание в ответ живому человеку.
# Цена в названии — не украшение: сценарий кампании уходит в модель НА КАЖДОЕ
# сообщение вместе с историей, и разница между Opus и Haiku это разница в 25 раз на
# том же диалоге. 17.09.2026 тесты на Sonnet съели полдоллара за час, и понять это
# по одному названию модели было нельзя. Порядок — от дешёвых к дорогим.
AGENT_MODEL_CHOICES = [
    {"id": "deepseek:deepseek-chat",
     "name": "DeepSeek — самый дешёвый (~0,1¢/ответ), но в диалоге срывается"},
    # 03.12.2026 кампании переведены сюда с Haiku 4.5 (в 10 раз дешевле). Без этой
    # строки форма кампании не находила модель в списке и при сохранении сбрасывала
    # её на общую — то есть на Sonnet, в 20 раз дороже.
    {"id": "claude-haiku-5-5",
     "name": "Claude Haiku 5.5 — дёшево и послушно (~0,05¢/ответ)"},
    {"id": "gemini:gemini-2.5-flash",
     "name": "Gemini 2.5 Flash — дёшево и быстро (~0,1¢/ответ)"},
    {"id": "openai:gpt-4.1-mini",
     "name": "GPT-4.1 mini — дёшево, уверенно держит инструкции (~0,2¢/ответ)"},
    {"id": "claude-haiku-4-5",
     "name": "Claude Haiku 4.5 — устарела, в 10 раз дороже Haiku 5.5 (~0,4¢/ответ)"},
    {"id": "openai:gpt-4.1",
     "name": "GPT-4.1 — сильный диалог (~1,2¢/ответ)"},
    {"id": "claude-sonnet-5",
     "name": "Claude Sonnet 5 — рабочая лошадка для диалогов (~1,3¢/ответ)"},
    {"id": "claude-opus-5",
     "name": "Claude Opus 5 — самый умный, дорогой (~6¢/ответ)"},
]


@app.get("/api/settings/agent_model")
def settings_agent_model_get() -> JSONResponse:
    """Какая модель ведёт диалоги + есть ли под неё ключ."""
    from agent import llm
    with database.get_conn() as conn:
        picked = (database.get_setting(conn, "agent_model", "") or "").strip()
    current = config.agent_model()
    return JSONResponse({
        "current": current, "picked": picked, "from_env": config.AGENT_MODEL,
        "has_key": llm.available(current),
        "choices": [{**c, "has_key": llm.available(c["id"])} for c in AGENT_MODEL_CHOICES],
    })


@app.post("/api/settings/agent_model")
def settings_agent_model_set(payload: dict = Body(...)) -> JSONResponse:
    """Сменить модель диалогов. Пусто — вернуться к тому, что задано в .env."""
    from agent import llm
    model = (payload.get("model") or "").strip()
    if model and not llm.available(model):
        return JSONResponse(
            {"error": f"под «{model}» нет ключа — агент не сможет ответить. "
                      f"Добавь ключ в .env на сервере или выбери другую модель."},
            status_code=400)
    # ДИАЛОГИ — ТОЛЬКО CLAUDE. С 13.10.2026 здесь две недели стоял deepseek:deepseek-chat,
    # и всё это время лиды не доходили до лички: модель не ставила intent 'agreed'/'positive',
    # а hot (и значит notify_hot) висит только на них. Сбой был полностью молчаливым —
    # агент отвечал, диалоги шли, тревог не было. Поэтому переключение на чужого
    # провайдера теперь требует явного подтверждения, а не делается одним кликом.
    if model and not llm.is_anthropic(model) and not payload.get("i_know_it_breaks_leads"):
        return JSONResponse(
            {"error": f"«{model}» — не Claude, а для ЖИВЫХ ДИАЛОГОВ это уже ломало "
                      f"лидогенерацию: 13-25.10.2026 на DeepSeek агент перестал отмечать "
                      f"согласие, и 14 лидов не дошли до лички. Диалоги стоят ~1$/мес — "
                      f"экономить тут нечего. Для массовых задач (обогащение, досье) "
                      f"дешёвая модель задаётся отдельно, через AXIOM_MODEL."},
            status_code=400)
    with database.get_conn() as conn:
        database.set_setting(conn, "agent_model", model)
        # Момент переключения: по нему /api/agent/why_silent отличает «агент молчит
        # прямо сейчас» от «упирался в старую модель до переключения». Без метки
        # вчерашний отказ Anthropic по деньгам сутки висел бы главной проблемой уже
        # после перехода на DeepSeek.
        database.set_setting(conn, "agent_model_switched_ts",
                             _dtmod.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"))
        database.add_event(conn, "info", f"🤖 Модель агента: {model or config.AGENT_MODEL}",
                           "Сменил модель для живых диалогов из пульта.", level="good")
    return JSONResponse({"ok": True, "current": config.agent_model()})


@app.get("/api/settings/meeting_url")
def settings_meeting_url_get() -> JSONResponse:
    """Постоянная ссылка на созвон (Телемост/Zoom/Meet) — её агент даёт человеку сразу
    при согласии на время (см. integrations/meetings._meeting_url)."""
    with database.get_conn() as conn:
        url = (database.get_setting(conn, "meeting_url", "") or "").strip()
    return JSONResponse({"url": url, "from_env": bool(config.PERMANENT_MEETING_URL and not url)})


@app.post("/api/settings/meeting_url")
def settings_meeting_url_set(payload: dict = Body(...)) -> JSONResponse:
    url = (payload.get("url") or "").strip()
    if url and not url.startswith(("http://", "https://")):
        return JSONResponse({"error": "ссылка должна начинаться с https:// — так её и увидит клиент"},
                            status_code=400)
    with database.get_conn() as conn:
        database.set_setting(conn, "meeting_url", url)
    return JSONResponse({"ok": True, "url": url})


@app.get("/api/settings/deepgram_key")
def settings_deepgram_key_get() -> JSONResponse:
    """Задан ли ключ Deepgram для расшифровки входящих голосовых (integrations/stt).
    Сам ключ наружу не отдаём — только хвост, чтобы было видно, какой стоит."""
    from integrations import stt
    key = stt.api_key()
    return JSONResponse({"set": bool(key), "tail": key[-4:] if key else ""})


@app.post("/api/settings/deepgram_key")
def settings_deepgram_key_set(payload: dict = Body(...)) -> JSONResponse:
    from integrations import stt
    key = (payload.get("key") or "").strip()
    ok = stt.check_key(key) if key else None
    if key and ok is False:
        return JSONResponse({"error": "Deepgram не принял этот ключ — проверь, что скопирован целиком"},
                            status_code=400)
    with database.get_conn() as conn:
        database.set_setting(conn, stt.SETTING, key)
    return JSONResponse({"ok": True, "set": bool(key), "checked": ok is True})


@app.get("/api/settings/org_notes")
def settings_org_notes_get() -> JSONResponse:
    """Свободные заметки к оргструктуре — план по департаментам, цели, расчёты."""
    with database.get_conn() as conn:
        notes = database.get_setting(conn, "org_notes", "") or ""
    return JSONResponse({"notes": notes})


@app.post("/api/settings/org_notes")
def settings_org_notes_set(payload: dict = Body(...)) -> JSONResponse:
    notes = payload.get("notes") or ""
    with database.get_conn() as conn:
        database.set_setting(conn, "org_notes", notes)
    return JSONResponse({"ok": True})


CONNECTOR_IDS = ("max", "avito", "threads", "vk", "whatsapp", "instagram", "facebook")


@app.get("/api/connectors")
def connectors_list() -> JSONResponse:
    """Статус всех коннекторов — какие настроены, у каких есть токен."""
    items = {}
    with database.get_conn() as conn:
        for cid in CONNECTOR_IDS:
            raw = database.get_setting(conn, f"connector_{cid}", "")
            if not raw:
                items[cid] = {"configured": False}
                continue
            try:
                data = json.loads(raw)
            except ValueError:
                data = {}
            items[cid] = {
                "configured": bool((data.get("fields") or {}).get("token")),
                "note": data.get("note", ""),
                "fields": data.get("fields", {}),
                "updated_at": data.get("updated_at", ""),
            }
    return JSONResponse({"items": items})


@app.post("/api/connectors/{cid}/config")
def connectors_set_config(cid: str, payload: dict = Body(...)) -> JSONResponse:
    if cid not in CONNECTOR_IDS:
        return JSONResponse({"error": "неизвестный коннектор"}, status_code=404)
    import datetime as _dt
    data = {
        "fields": payload.get("fields") or {},
        "note": payload.get("note") or "",
        "updated_at": _dt.datetime.now().strftime("%d.%m.%Y %H:%M"),
    }
    with database.get_conn() as conn:
        database.set_setting(conn, f"connector_{cid}", json.dumps(data, ensure_ascii=False))
    return JSONResponse({"ok": True})


@app.post("/api/connectors/{cid}/test")
def connectors_test(cid: str) -> JSONResponse:
    """Проверка связи — пока заглушка до реализации самого коннектора (см. axiom/channels/connectors/)."""
    if cid not in CONNECTOR_IDS:
        return JSONResponse({"error": "неизвестный коннектор"}, status_code=404)
    with database.get_conn() as conn:
        raw = database.get_setting(conn, f"connector_{cid}", "")
    if not raw:
        return JSONResponse({"ok": False, "error": "коннектор не настроен — сначала укажи токен"})
    try:
        from channels.connectors import registry
        return JSONResponse(registry.test_connection(cid, json.loads(raw)))
    except NotImplementedError:
        return JSONResponse({"ok": False, "error": "проверка связи для этого коннектора ещё не реализована"})
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(e)})


@app.post("/api/accounts")
def accounts_add(payload: dict = Body(...)) -> JSONResponse:
    import phone_geo
    f = {k: (payload.get(k) or None) for k in ("label", "phone", "username", "role", "status", "notes")}
    f["status"] = f["status"] or "warming"
    limit = int(payload.get("daily_limit") or 15)
    if not f["label"] and not f["phone"]:
        return JSONResponse({"error": "нужен хотя бы ярлык или телефон"}, status_code=400)
    country = payload.get("country") or phone_geo.detect(f["phone"])   # страна по коду номера
    with database.get_conn() as conn:
        # Дубль ищем ДО вставки, чтобы ответить по-человечески. Раньше здесь ловилось
        # исключение SQLite и наружу уходило «возможно, такой телефон уже есть (UNIQUE
        # constraint failed: accounts.phone)». Оно не отвечало на единственный вопрос,
        # который в этот момент есть у оператора: чей это номер и где его смотреть, —
        # а слово «возможно» заставляло гадать, добавился аккаунт или нет. Плюс сама
        # форма не очищалась после успеха (см. index.html, #a-add), поэтому типовой
        # сценарий был такой: аккаунт УЖЕ заведён, поля остались заполненными, оператор
        # жмёт «Добавить» второй раз и получает эту ошибку на собственную же удачную
        # попытку. Ищем по цифрам номера, а не по строке: +7 989…, 7989…, 8989… — это
        # один и тот же телефон, и «не нашли дубль» из-за формата было бы хуже всего.
        if f["phone"]:
            digits = "".join(ch for ch in f["phone"] if ch.isdigit())
            dup = conn.execute(
                "SELECT id, label, status, phone, "
                "       COALESCE(substr(bought_at,1,16),'') AS added "
                "FROM accounts "
                "WHERE replace(replace(replace(replace(replace("
                "        COALESCE(phone,''),'+',''),' ',''),'(',''),')',''),'-','') = ? "
                "   OR phone = ?",
                (digits, f["phone"]),
            ).fetchone()
            if dup:
                return JSONResponse({
                    "error": f"Этот номер уже заведён — «{dup['label'] or ('#' + str(dup['id']))}»",
                    "duplicate_id": dup["id"],
                    "duplicate_label": dup["label"],
                    "duplicate_status": dup["status"],
                    "duplicate_added": dup["added"],
                }, status_code=400)
        try:
            cur = conn.execute(
                "INSERT INTO accounts (label, phone, username, role, status, daily_limit, notes, country, bought_at) "
                "VALUES (?,?,?,?,?,?,?,?,datetime('now'))",
                (f["label"], f["phone"], f["username"], f["role"], f["status"], limit, f["notes"], country),
            )
        except Exception as e:
            return JSONResponse({"error": f"не удалось завести аккаунт: {e}"}, status_code=400)
        return JSONResponse({"ok": True, "id": cur.lastrowid, "label": f["label"]})


@app.post("/api/accounts/{acc_id}/delete")
def accounts_delete(acc_id: int) -> JSONResponse:
    with database.get_conn() as conn:
        conn.execute("DELETE FROM accounts WHERE id=?", (acc_id,))
    return JSONResponse({"ok": True})


@app.post("/api/accounts/bulk")
def accounts_bulk(payload: dict = Body(...)) -> JSONResponse:
    """Массовые операции над выбранными аккаунтами: лимит, статус, прогрев, проверка."""
    ids = []
    for x in (payload.get("ids") or []):
        try:
            ids.append(int(x))
        except (TypeError, ValueError):
            continue
    action = (payload.get("action") or "").strip()
    if not ids:
        return JSONResponse({"error": "не выбран ни один аккаунт"}, status_code=400)
    qm = ",".join("?" * len(ids))
    if action == "limit":
        limit = int(payload.get("daily_limit") or 0)
        if limit <= 0:
            return JSONResponse({"error": "укажи лимит > 0"}, status_code=400)
        with database.get_conn() as conn:
            conn.execute(f"UPDATE accounts SET daily_limit=? WHERE id IN ({qm})", (limit, *ids))
        return JSONResponse({"ok": True, "updated": len(ids), "daily_limit": limit})
    if action == "status":
        status = (payload.get("status") or "").strip()
        if status not in ("warming", "active", "paused", "banned", "archived"):
            return JSONResponse({"error": "плохой статус"}, status_code=400)
        with database.get_conn() as conn:
            conn.execute(f"UPDATE accounts SET status=? WHERE id IN ({qm})", (status, *ids))
            # Ушёл в архив/бан — ОТДАЙ прокси. Мёртвому аккаунту выход в сеть не нужен,
            # а heal() считает занятым любой назначенный адрес (иначе два аккаунта сядут
            # на один IP и сожгут сессию). На живой базе 40 архивных держали 39 живых
            # прокси: в пуле 28 alive, свободных для выдачи — 3, и шесть аккаунтов в
            # прогреве стояли без прокси не потому, что прокси кончились, а потому что
            # их разобрали мертвецы. Освобождаем только у архивных/забаненных: у paused
            # аккаунт вернётся в строй, и отбирать адрес незачем.
            freed = 0
            if status in ("archived", "banned"):
                cur = conn.execute(
                    f"UPDATE accounts SET proxy='', proxy_alive=NULL, proxy_checked_at=NULL "
                    f"WHERE id IN ({qm}) AND COALESCE(proxy,'')<>''", ids)
                freed = cur.rowcount or 0
        return JSONResponse({"ok": True, "updated": len(ids), "status": status,
                             "proxies_freed": freed})
    if action == "owner":
        # Пустая строка снимает пометку.
        owner = str(payload.get("owner") or "").strip()[:60]
        with database.get_conn() as conn:
            conn.execute(f"UPDATE accounts SET owner=? WHERE id IN ({qm})", (owner, *ids))
        return JSONResponse({"ok": True, "updated": len(ids), "owner": owner})
    if action == "acc_role":
        role = (payload.get("acc_role") or "").strip()
        if role not in ("own", "service", "combat"):
            return JSONResponse({"error": "роль: own | service | combat"}, status_code=400)
        with database.get_conn() as conn:
            conn.execute(f"UPDATE accounts SET acc_role=? WHERE id IN ({qm})", (role, *ids))
            # «Родной» и protected — одно обещание «автоматика не трогает», держим их
            # согласованными: иначе аккаунт с ролью own продолжал бы уходить в прогрев
            # и рассылку, а оператор считал бы его защищённым.
            conn.execute(f"UPDATE accounts SET protected=? WHERE id IN ({qm})",
                         (1 if role == "own" else 0, *ids))
        return JSONResponse({"ok": True, "updated": len(ids), "acc_role": role})
    if action == "protect":
        val = 1 if payload.get("protected") else 0
        with database.get_conn() as conn:
            conn.execute(f"UPDATE accounts SET protected=? WHERE id IN ({qm})", (val, *ids))
            # Роль own принудительно держит protected=1 (см. action=="acc_role"), поэтому
            # СНЯТИЕ защиты обязано снять и её — иначе флаг возвращается ролью и выглядит
            # как «галочка не сохраняется». Живьём: #2 Максим865 сняли защиту, а парсинг
            # продолжал отказывать. Роль меняем только у тех, кто действительно был own.
            demoted = 0
            if not val:
                cur = conn.execute(
                    f"UPDATE accounts SET acc_role='combat' WHERE id IN ({qm}) AND acc_role='own'",
                    ids)
                demoted = cur.rowcount or 0
        return JSONResponse({"ok": True, "updated": len(ids), "protected": val,
                             "role_changed": demoted})
    if action == "warmup":
        with database.get_conn() as conn:
            rows = conn.execute(
                f"SELECT id, tg_session, COALESCE(protected,0) protected, "
                f"COALESCE(acc_role,'') acc_role FROM accounts WHERE id IN ({qm})", ids
            ).fetchall()
            # Греем по алгоритму ТОЛЬКО боевые. Родной трогать нельзя (им пользуется
            # владелец), а служебному прогрев не нужен вовсе: он существует ради
            # допуска в холодную рассылку, куда служебный не идёт никогда. Раньше
            # кнопка ставила служебным status='warming', и пульт потом показывал по
            # ним «прогрев», который никогда не двигался.
            skip = [r["id"] for r in rows if r["protected"] or r["acc_role"] == "service"]
            protected = skip                                                  # родных/служебных не трогаем
            warmable = [r for r in rows if not r["protected"] and r["acc_role"] != "service"]
            ready = [r["id"] for r in warmable if r["tg_session"]]
            no_sess = [r["id"] for r in warmable if not r["tg_session"]]
            if ready:
                rq = ",".join("?" * len(ready))
                conn.execute(
                    f"UPDATE accounts SET status='warming' WHERE id IN ({rq}) "
                    "AND status NOT IN ('active','banned')", ready,
                )
        if ready:
            _spawn("channels.warmup", "--run")
        return JSONResponse({"ok": True, "warming": len(ready), "skipped_no_session": no_sess,
                             "skipped_protected": len(protected)})
    if action == "check":
        for i in ids:
            _spawn("channels.health", "--id", str(i))
        return JSONResponse({"ok": True, "checking": len(ids)})
    if action == "identity":
        bio_style = (payload.get("bio_style") or "").strip()
        # выбранные оператором в превью варианты bio (пул) — каждому аккаунту достаётся
        # СВОЙ из пула (без повторов пока хватает), чтобы не было одинаковых профилей.
        bios = [b.strip() for b in (payload.get("bios") or []) if isinstance(b, str) and b.strip()]
        with database.get_conn() as conn:
            rows = conn.execute(f"SELECT id FROM accounts WHERE id IN ({qm}) "
                                "AND tg_session IS NOT NULL AND tg_session<>''", ids).fetchall()
            queued = [r["id"] for r in rows]
            # пул кладём в настройку — identity его заберёт и очистит (одноразово)
            database.set_setting(conn, "bio_pool_pending",
                                 json.dumps(bios, ensure_ascii=False) if bios else "")
            # заменить фото на новое из пула лиц: чистим avatar → ensure_avatar подберёт
            # новое (пул лиц в приоритете) и снесёт старые фото в Telegram
            if payload.get("refresh_photo") and queued:
                conn.execute(f"UPDATE accounts SET avatar=NULL WHERE id IN "
                             f"({','.join('?' * len(queued))})", queued)
        skipped = len(ids) - len(queued)
        if queued and bio_style:
            _bio_style_remember(bio_style)
        if queued:
            _spawn("channels.identity", "--ids", ",".join(str(i) for i in queued), "--bio-style", bio_style)
        return JSONResponse({"ok": True, "queued": len(queued), "skipped_no_session": skipped,
                             "bio_pool": len(bios)})
    if action == "protect":
        # 2FA (сразу) + смена номера на свой (если аккаунту 24+ч и 2FA уже стоит) —
        # см. channels/account_protect.py. Деньги за смену номера тратятся только у
        # готовых кандидатов, модуль сам решает, кому ещё рано (fresh-лок Telegram).
        country = payload.get("country")
        country = int(country) if country not in (None, "") else None
        with database.get_conn() as conn:
            rows = conn.execute(
                f"SELECT id FROM accounts WHERE id IN ({qm}) AND session_alive=1 "
                "AND tg_session IS NOT NULL AND tg_session<>'' AND COALESCE(protected,0)=0", ids).fetchall()
        queued = [r["id"] for r in rows]
        skipped = len(ids) - len(queued)
        if queued:
            args = ["channels.account_protect", "--ids", ",".join(str(i) for i in queued)]
            if country is not None:
                args += ["--country", str(country)]
            _spawn(*args)
        return JSONResponse({"ok": True, "queued": len(queued), "skipped_not_eligible": skipped,
                             "phone_change": country is not None})
    if action == "proxy6_buy":
        import phone_geo
        period = int(payload.get("period") or 30)
        version = int(payload.get("version") or 4)
        with database.get_conn() as conn:
            rows = conn.execute(f"SELECT id, phone, country FROM accounts WHERE id IN ({qm})", ids).fetchall()
        queued = [r["id"] for r in rows if r["country"] or phone_geo.detect(r["phone"])]
        skipped = len(ids) - len(queued)
        if queued:
            _spawn("channels.proxy6_bulk", "--ids", ",".join(str(i) for i in queued),
                  "--period", str(period), "--version", str(version))
        return JSONResponse({"ok": True, "queued": len(queued), "skipped_no_country": skipped})
    if action == "proxy_check":
        with database.get_conn() as conn:
            rows = conn.execute(f"SELECT id FROM accounts WHERE id IN ({qm}) "
                                "AND proxy IS NOT NULL AND proxy<>''", ids).fetchall()
        queued = [r["id"] for r in rows]
        skipped = len(ids) - len(queued)
        if queued:
            _spawn("channels.proxy_check", "--ids", ",".join(str(i) for i in queued))
        return JSONResponse({"ok": True, "queued": len(queued), "skipped_no_proxy": skipped})
    if action == "session_check":
        with database.get_conn() as conn:
            rows = conn.execute(f"SELECT id FROM accounts WHERE id IN ({qm}) "
                                "AND tg_session IS NOT NULL AND tg_session<>''", ids).fetchall()
        queued = [r["id"] for r in rows]
        skipped = len(ids) - len(queued)
        if queued:
            _spawn("channels.session_check", "--ids", ",".join(str(i) for i in queued))
        return JSONResponse({"ok": True, "queued": len(queued), "skipped_no_session": skipped})
    if action == "proxy_pool_assign":
        with database.get_conn() as conn:
            rows = conn.execute(
                f"SELECT id FROM accounts WHERE id IN ({qm}) AND COALESCE(protected,0)=0", ids
            ).fetchall()
        queued = [r["id"] for r in rows]
        skipped = len(ids) - len(queued)
        if queued:
            _spawn("channels.proxy_pool", "--refresh", "--ids", ",".join(str(i) for i in queued))
        return JSONResponse({"ok": True, "queued": len(queued), "skipped_protected": skipped})
    if action == "rekey":
        # Живым аккаунтам: перейти на свой ключ и закрыть старый (см.
        # channels.session_spare.rekey_one — живая запаска или свежая + выход из старого).
        # Один процесс на всю пачку — внутри строго по одному, с паузой.
        with database.get_conn() as conn:
            rows = conn.execute(f"SELECT id FROM accounts WHERE id IN ({qm}) "
                                "AND COALESCE(protected,0)=0 AND session_alive=1 "
                                "AND COALESCE(tg_session,'')<>''", ids).fetchall()
        queued = [r["id"] for r in rows]
        if queued:
            _spawn("channels.session_spare", "--rekey", "--ids", ",".join(str(i) for i in queued))
        return JSONResponse({"ok": True, "queued": len(queued),
                             "skipped_dead_or_protected": len(ids) - len(queued)})
    if action == "onboard":
        with database.get_conn() as conn:
            rows = conn.execute(f"SELECT id FROM accounts WHERE id IN ({qm}) "
                                "AND tg_session IS NOT NULL AND tg_session<>''", ids).fetchall()
        queued = [r["id"] for r in rows]
        skipped = len(ids) - len(queued)
        if queued:
            args = ["channels.onboard", "--ids", ",".join(str(i) for i in queued)]
            if payload.get("bio_only"):
                args.append("--bio-only")
            _spawn(*args)
        return JSONResponse({"ok": True, "queued": len(queued), "skipped_no_session": skipped})
    if action == "inventory":
        with database.get_conn() as conn:
            rows = conn.execute(f"SELECT id FROM accounts WHERE id IN ({qm}) "
                                "AND tg_session IS NOT NULL AND tg_session<>''", ids).fetchall()
        queued = [r["id"] for r in rows]
        for i in queued:
            _spawn("channels.chat_inventory", "--id", str(i))
        skipped = len(ids) - len(queued)
        return JSONResponse({"ok": True, "queued": len(queued), "skipped_no_session": skipped})
    if action == "proxy":
        proxies = [p.strip() for p in (payload.get("proxies") or []) if p and p.strip()]
        if not proxies:
            return JSONResponse({"error": "нет прокси в списке"}, status_code=400)
        # БЕЗ ПОВТОРОВ. Раньше здесь стояло proxies[i % len(proxies)]: при списке
        # короче выделения один адрес молча уходил нескольким аккаунтам — прямое
        # нарушение «1 прокси = 1 аккаунт», то самое, от чего сессия, увиденная с
        # двух IP, сгорает навсегда. Уж лучше часть аккаунтов останется без прокси
        # (безопасный отказ, так же ведёт себя proxy_pool.assign) и оператор увидит,
        # сколько именно адресов не хватило.
        with database.get_conn() as conn:
            from channels.telegram import proxy_key
            taken = {proxy_key(r["proxy"]) for r in conn.execute(
                "SELECT proxy FROM accounts WHERE proxy IS NOT NULL AND proxy<>'' "
                f"AND id NOT IN ({qm})", ids).fetchall()}
            free = [p for p in dict.fromkeys(proxies) if proxy_key(p) not in taken]
            n = 0
            for aid in ids:
                if not free:
                    break
                conn.execute("UPDATE accounts SET proxy=?, proxy_alive=NULL, "
                             "proxy_checked_at=NULL WHERE id=?", (free.pop(0), aid))
                n += 1
        left = len(ids) - n
        out = {"ok": True, "updated": n, "proxies": len(proxies), "without_proxy": left}
        if left:
            out["warn"] = (f"Адресов не хватило: назначено {n}, ещё {left} аккаунт(ов) "
                           f"остались без прокси. Один прокси на несколько аккаунтов не "
                           f"выдаю — это сжигает сессии. Загрузи ещё адресов.")
        return JSONResponse(out)
    return JSONResponse({"error": "неизвестное действие"}, status_code=400)


# ---- ИИ-агенты (роль+задача+промпт+аккаунт) ------------------------------- #
@app.get("/api/aiagents")
def aiagents_list() -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT ag.*, a.label AS account_label, a.phone AS account_phone "
            "FROM ai_agents ag LEFT JOIN accounts a ON a.id=ag.account_id ORDER BY ag.id"
        ).fetchall()
    return JSONResponse([dict(r) for r in rows])


@app.post("/api/aiagents")
def aiagents_save(payload: dict = Body(...)) -> JSONResponse:
    aid = payload.get("id")
    name = (payload.get("name") or "").strip() or None
    task = (payload.get("task") or "").strip() or "other"
    prompt = (payload.get("prompt") or "").strip() or None
    account_id = payload.get("account_id") or None
    active = 1 if payload.get("active", True) else 0
    if not name:
        return JSONResponse({"error": "нужно имя агента"}, status_code=400)
    with database.get_conn() as conn:
        if aid:
            conn.execute(
                "UPDATE ai_agents SET name=?, task=?, prompt=?, account_id=?, active=? WHERE id=?",
                (name, task, prompt, account_id, active, int(aid)),
            )
            new_id = int(aid)
        else:
            cur = conn.execute(
                "INSERT INTO ai_agents (name, task, prompt, account_id, active) VALUES (?,?,?,?,?)",
                (name, task, prompt, account_id, active),
            )
            new_id = cur.lastrowid
    return JSONResponse({"ok": True, "id": new_id})


@app.post("/api/aiagents/{aid}/delete")
def aiagents_delete(aid: int) -> JSONResponse:
    with database.get_conn() as conn:
        conn.execute("DELETE FROM ai_agents WHERE id=?", (aid,))
    return JSONResponse({"ok": True})


# ---- Оргструктура (отделы + сотрудники, живые/виртуальные) --------------- #
@app.get("/api/org/tree")
def org_tree() -> JSONResponse:
    """Дерево отделов с сотрудниками внутри — для схемы «как в Битрикс»."""
    database.init_db()
    with database.get_conn() as conn:
        depts = conn.execute("SELECT * FROM departments ORDER BY sort_order, id").fetchall()
        members = conn.execute(
            "SELECT m.*, ag.name AS agent_name, ag.task AS agent_task, "
            "acc.label AS account_label, acc.username AS account_username, "
            "acc.session_alive AS account_alive, acc.status AS account_status "
            "FROM org_members m LEFT JOIN ai_agents ag ON ag.id=m.ai_agent_id "
            "LEFT JOIN accounts acc ON acc.id=m.account_id "
            "ORDER BY m.sort_order, m.id"
        ).fetchall()
    by_dept: dict[int, list] = {}
    for r in members:
        d = dict(r)
        if d["kind"] == "agent" and d.get("agent_name"):
            d["name"] = d["name"] or d["agent_name"]
        by_dept.setdefault(d["department_id"], []).append(d)
    tree = []
    for r in depts:
        d = dict(r)
        d["members"] = by_dept.get(d["id"], [])
        tree.append(d)
    return JSONResponse({"departments": tree})


def _dept_descendants(conn, did: int) -> set[int]:
    """Все потомки отдела (чтобы не дать перетащить отдел внутрь самого себя)."""
    rows = conn.execute("SELECT id, parent_id FROM departments").fetchall()
    kids: dict[int, list[int]] = {}
    for r in rows:
        kids.setdefault(r["parent_id"] or 0, []).append(r["id"])
    out: set[int] = set()
    stack = list(kids.get(did, []))
    while stack:
        x = stack.pop()
        if x in out:
            continue
        out.add(x)
        stack.extend(kids.get(x, []))
    return out


@app.post("/api/org/department")
def org_department_save(payload: dict = Body(...)) -> JSONResponse:
    did = payload.get("id")
    name = (payload.get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "нужно название отдела"}, status_code=400)
    description = (payload.get("description") or "").strip() or None
    parent_id = payload.get("parent_id") or None
    color = (payload.get("color") or "").strip() or None
    head_member_id = payload.get("head_member_id") or None
    if did and parent_id and int(parent_id) == int(did):
        return JSONResponse({"error": "отдел не может быть родителем самого себя"}, status_code=400)
    with database.get_conn() as conn:
        if did and parent_id and int(parent_id) in _dept_descendants(conn, int(did)):
            return JSONResponse(
                {"error": "нельзя вложить отдел в собственный подотдел"}, status_code=400
            )
        if did:
            conn.execute(
                "UPDATE departments SET name=?, description=?, parent_id=?, color=?, head_member_id=? "
                "WHERE id=?",
                (name, description, parent_id, color, head_member_id, int(did)),
            )
            new_id = int(did)
        else:
            # Новый отдел встаёт последним среди соседей по уровню.
            nxt = conn.execute(
                "SELECT COALESCE(MAX(sort_order),0)+1 n FROM departments "
                "WHERE IFNULL(parent_id,0)=IFNULL(?,0)",
                (parent_id,),
            ).fetchone()["n"]
            cur = conn.execute(
                "INSERT INTO departments (name, description, parent_id, sort_order, color) "
                "VALUES (?,?,?,?,?)",
                (name, description, parent_id, nxt, color),
            )
            new_id = cur.lastrowid
    return JSONResponse({"ok": True, "id": new_id})


@app.post("/api/org/department/{did}/move")
def org_department_move(did: int, payload: dict = Body(...)) -> JSONResponse:
    """Перетаскивание отдела на схеме: смена родителя и/или порядка среди соседей.

    `parent_id` = null — поднять на верхний уровень. `index` — позиция среди соседей
    (0 = первым); если не передан, отдел встаёт последним.
    """
    parent_id = payload.get("parent_id") or None
    index = payload.get("index")
    if parent_id and int(parent_id) == did:
        return JSONResponse({"error": "отдел не может быть родителем самого себя"}, status_code=400)
    with database.get_conn() as conn:
        if not conn.execute("SELECT 1 FROM departments WHERE id=?", (did,)).fetchone():
            return JSONResponse({"error": "отдел не найден"}, status_code=404)
        if parent_id and int(parent_id) in _dept_descendants(conn, did):
            return JSONResponse(
                {"error": "нельзя вложить отдел в собственный подотдел"}, status_code=400
            )
        conn.execute("UPDATE departments SET parent_id=? WHERE id=?", (parent_id, did))
        # Пересобираем порядок соседей: вынимаем переносимый и вставляем на нужное место.
        sibs = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM departments WHERE IFNULL(parent_id,0)=IFNULL(?,0) "
                "ORDER BY sort_order, id",
                (parent_id,),
            ).fetchall()
        ]
        sibs = [x for x in sibs if x != did]
        pos = len(sibs) if index is None else max(0, min(int(index), len(sibs)))
        sibs.insert(pos, did)
        for i, x in enumerate(sibs):
            conn.execute("UPDATE departments SET sort_order=? WHERE id=?", (i, x))
    return JSONResponse({"ok": True})


@app.post("/api/org/department/{did}/delete")
def org_department_delete(did: int, payload: dict = Body(default={})) -> JSONResponse:
    """Удаление отдела. `move_to` — куда переселить сотрудников и подотделы.

    Без `move_to` непустой отдел удалить нельзя (защита от случайной потери людей):
    фронт в этом случае спрашивает, в какой отдел переносить.
    """
    move_to = (payload or {}).get("move_to") or None
    with database.get_conn() as conn:
        n_members = conn.execute(
            "SELECT COUNT(*) c FROM org_members WHERE department_id=?", (did,)
        ).fetchone()["c"]
        n_children = conn.execute(
            "SELECT COUNT(*) c FROM departments WHERE parent_id=?", (did,)
        ).fetchone()["c"]
        if n_members or n_children:
            if not move_to:
                return JSONResponse(
                    {
                        "error": "сначала перенеси сотрудников/подотделы из этого отдела",
                        "need_move": True,
                        "members": n_members,
                        "children": n_children,
                    },
                    status_code=400,
                )
            if int(move_to) == did:
                return JSONResponse({"error": "нельзя перенести в удаляемый отдел"}, status_code=400)
            if not conn.execute("SELECT 1 FROM departments WHERE id=?", (int(move_to),)).fetchone():
                return JSONResponse({"error": "отдел-приёмник не найден"}, status_code=400)
            conn.execute(
                "UPDATE org_members SET department_id=? WHERE department_id=?", (int(move_to), did)
            )
            # Подотделы поднимаем к родителю удаляемого, а не в приёмник — так ветка
            # сохраняет форму; в приёмник уходят только люди.
            parent = conn.execute(
                "SELECT parent_id FROM departments WHERE id=?", (did,)
            ).fetchone()["parent_id"]
            conn.execute("UPDATE departments SET parent_id=? WHERE parent_id=?", (parent, did))
        conn.execute("DELETE FROM departments WHERE id=?", (did,))
    return JSONResponse({"ok": True})


@app.get("/api/org/members")
def org_members_list() -> JSONResponse:
    """Плоский список сотрудников (для вкладки «Сотрудники» — таблицей)."""
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT m.*, d.name AS department_name, ag.name AS agent_name, ag.task AS agent_task, "
            "acc.label AS account_label, acc.username AS account_username, acc.phone AS account_phone, "
            "acc.session_alive AS account_alive, acc.status AS account_status "
            "FROM org_members m LEFT JOIN departments d ON d.id=m.department_id "
            "LEFT JOIN ai_agents ag ON ag.id=m.ai_agent_id "
            "LEFT JOIN accounts acc ON acc.id=m.account_id ORDER BY d.sort_order, m.id"
        ).fetchall()
    items = [dict(r) for r in rows]
    for x in items:
        if x["kind"] == "agent" and x.get("agent_name"):
            x["name"] = x["name"] or x["agent_name"]
    return JSONResponse(items)


@app.post("/api/org/member")
def org_member_save(payload: dict = Body(...)) -> JSONResponse:
    mid = payload.get("id")
    department_id = payload.get("department_id")
    if not department_id:
        return JSONResponse({"error": "нужно выбрать отдел"}, status_code=400)
    kind = payload.get("kind") or "human"
    name = (payload.get("name") or "").strip() or None
    role = (payload.get("role") or "").strip() or None
    phone = (payload.get("phone") or "").strip() or None
    email = (payload.get("email") or "").strip() or None
    ai_agent_id = payload.get("ai_agent_id") or None
    # Слияние: должность сама несёт аккаунт-исполнителя и (для ИИ) задачу/промпт.
    account_id = payload.get("account_id") or None
    task = (payload.get("task") or "").strip() or None
    prompt = (payload.get("prompt") or "").strip() or None
    needs_access = 1 if payload.get("needs_access") else 0
    notes = (payload.get("notes") or "").strip() or None
    if not name and not role:
        return JSONResponse({"error": "нужно имя или название должности"}, status_code=400)
    with database.get_conn() as conn:
        if mid:
            conn.execute(
                "UPDATE org_members SET department_id=?, kind=?, name=?, role=?, phone=?, email=?, "
                "ai_agent_id=?, account_id=?, task=?, prompt=?, needs_access=?, notes=? WHERE id=?",
                (department_id, kind, name, role, phone, email, ai_agent_id, account_id, task,
                 prompt, needs_access, notes, int(mid)),
            )
            new_id = int(mid)
        else:
            cur = conn.execute(
                "INSERT INTO org_members (department_id, kind, name, role, phone, email, ai_agent_id, "
                "account_id, task, prompt, needs_access, notes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (department_id, kind, name, role, phone, email, ai_agent_id, account_id, task,
                 prompt, needs_access, notes),
            )
            new_id = cur.lastrowid
    return JSONResponse({"ok": True, "id": new_id})


@app.post("/api/org/member/{mid}/move")
def org_member_move(mid: int, payload: dict = Body(...)) -> JSONResponse:
    """Переместить сотрудника в другой отдел (drag-and-drop на схеме).

    `index` — позиция внутри отдела; без него сотрудник встаёт последним. Порядок
    внутри отдела пересобирается целиком, чтобы sort_order не разъезжался.
    """
    department_id = payload.get("department_id")
    index = payload.get("index")
    if not department_id:
        return JSONResponse({"error": "нужно выбрать отдел"}, status_code=400)
    department_id = int(department_id)
    with database.get_conn() as conn:
        if not conn.execute("SELECT 1 FROM departments WHERE id=?", (department_id,)).fetchone():
            return JSONResponse({"error": "отдел не найден"}, status_code=400)
        conn.execute("UPDATE org_members SET department_id=? WHERE id=?", (department_id, mid))
        sibs = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM org_members WHERE department_id=? ORDER BY sort_order, id",
                (department_id,),
            ).fetchall()
        ]
        sibs = [x for x in sibs if x != mid]
        pos = len(sibs) if index is None else max(0, min(int(index), len(sibs)))
        sibs.insert(pos, mid)
        for i, x in enumerate(sibs):
            conn.execute("UPDATE org_members SET sort_order=? WHERE id=?", (i, x))
    return JSONResponse({"ok": True})


@app.post("/api/org/member/{mid}/delete")
def org_member_delete(mid: int) -> JSONResponse:
    with database.get_conn() as conn:
        # Если удаляем руководителя — снимаем его с отдела, иначе останется битая ссылка.
        conn.execute("UPDATE departments SET head_member_id=NULL WHERE head_member_id=?", (mid,))
        conn.execute("DELETE FROM org_members WHERE id=?", (mid,))
    return JSONResponse({"ok": True})


@app.get("/api/org/unlinked-accounts")
def org_unlinked_accounts() -> JSONResponse:
    """Аккаунты из resources, не привязанные к org_members — для пула ресурсов."""
    database.init_db()
    with database.get_conn() as conn:
        linked = {r["account_id"] for r in conn.execute(
            "SELECT account_id FROM org_members WHERE account_id IS NOT NULL"
        ).fetchall()}
        rows = conn.execute(
            "SELECT id, label, username, phone, session_alive, status FROM accounts ORDER BY id"
        ).fetchall()
    items = [dict(r) for r in rows if r["id"] not in linked]
    return JSONResponse(items)


@app.get("/api/account/{acc_id}")
def account_detail(acc_id: int) -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (acc_id,)).fetchone()
    if not row:
        return JSONResponse({"error": "not found"}, status_code=404)
    d = dict(row)
    d["tg_connected"] = bool(d.pop("tg_session", None))   # секрет наружу не отдаём
    d["spares"] = sum(bool((d.pop(k, None) or "").strip())   # то же самое
                      for k in ("tg_session_spare", "tg_session_spare2"))
    d["has_spare"] = d["spares"] > 0
    with database.get_conn() as conn:
        d["chats_count"] = conn.execute(
            "SELECT COUNT(*) c FROM chats WHERE joined_by=? AND in_account='yes'", (acc_id,)
        ).fetchone()["c"]
        # последние отчёты прогрева — карточка показывает «что делал и когда»
        d["warm_runs"] = [dict(r) for r in conn.execute(
            "SELECT text, ts FROM events WHERE account_id=? AND type='warm_run' "
            "ORDER BY id DESC LIMIT 6", (acc_id,))]
        d["warm_actions"] = [dict(r) for r in conn.execute(
            "SELECT text, ts FROM events WHERE account_id=? AND type='warm_action' "
            "ORDER BY id DESC LIMIT 80", (acc_id,))]
        # План показываем ДО запуска, а не только ретроспективный лог: оператор
        # сразу видит ожидаемую нагрузку следующей ступени и исследовательский слот.
        try:
            from channels.warmup import WARM_PLAN
            stage = int(d.get("warm_stage") or 0)
            plan = dict(WARM_PLAN.get(min(stage, max(WARM_PLAN)), WARM_PLAN[max(WARM_PLAN)]))
            plan["stage"] = stage
            plan["research"] = 5 <= stage <= 7
            if plan["research"]:
                plan["read"] = max(0, int(plan.get("read") or 0) - 1)
            d["warm_next_plan"] = plan
        except Exception:  # карточка не должна сломаться, если модуль недоступен
            d["warm_next_plan"] = None
    return JSONResponse(d)


_ACCOUNT_EDIT_FIELDS = ("label", "phone", "username", "role", "status", "daily_limit",
                        "description", "proxy", "protected", "chats_backup", "kind")


@app.post("/api/account/{acc_id}/update")
def account_update(acc_id: int, payload: dict = Body(...)) -> JSONResponse:
    sets, vals = [], []
    for k in _ACCOUNT_EDIT_FIELDS:
        if k in payload:
            v = payload.get(k)
            if k == "daily_limit":
                v = int(v or 15)
            elif k == "protected":
                v = 1 if v else 0
            else:
                v = (v or None)
            sets.append(f"{k}=?"); vals.append(v)
    if not sets:
        return JSONResponse({"ok": True})
    # Прокси, уже занятый другим аккаунтом, не отдаём молча: два аккаунта на одном
    # выходе — прямая дорога к AuthKeyDuplicatedError (сессия, увиденная с двух IP,
    # жжётся навсегда; три аккаунта так уже потеряны). Раздача из пула это учитывает,
    # а ручное назначение — не учитывало вовсе.
    if payload.get("proxy") and not payload.get("force"):
        key = _proxy_key(payload.get("proxy"))
        if key:
            with database.get_conn() as conn:
                others = conn.execute(
                    "SELECT id, label, proxy FROM accounts WHERE id<>? AND proxy IS NOT NULL "
                    "AND proxy<>'' AND COALESCE(status,'') NOT IN ('archived','banned')",
                    (acc_id,)).fetchall()
            busy = [dict(o) for o in others if _proxy_key(o["proxy"]) == key]
            if busy:
                who = ", ".join(f"{b['label'] or '#'+str(b['id'])}" for b in busy[:5])
                return JSONResponse({
                    "needs_confirm": True,
                    "warn": f"Этот прокси уже занят: {who}.\n\nДва аккаунта на одном адресе "
                            f"Telegram видит как одного человека, а при смене прокси в пуле "
                            f"один из них меняет IP на живой сессии — так сессии и сгорают.\n\n"
                            f"Назначить всё равно?"}, status_code=200)

    vals.append(acc_id)
    renamed = None
    with database.get_conn() as conn:
        conn.execute(f"UPDATE accounts SET {', '.join(sets)} WHERE id=?", vals)
        # У аккаунта ДВА поля с именем: label (что видит оператор в пульте) и
        # tg_name (что уходит в сам профиль Telegram и по чьему полу подбирается
        # фото). Переименование в пульте меняло только label — и личность
        # разъезжалась: в списке «Кристина Орлова», в Telegram «Никита», на
        # аватаре мужчина. Переупаковка это не лечила, потому что честно брала
        # tg_name. Держим их синхронными: назвали человека — значит его так и зовут.
        if "label" in payload:
            new = (payload.get("label") or "").strip()
            row = conn.execute("SELECT tg_name, avatar FROM accounts WHERE id=?", (acc_id,)).fetchone()
            old_tg = ((row["tg_name"] if row else None) or "").strip()
            # Номера и служебные метки («+7999…», «#12», «acc 3») именем не считаем.
            looks_human = bool(new) and not new.startswith(("+", "#")) and not new[0].isdigit()
            if looks_human and new != old_tg:
                conn.execute("UPDATE accounts SET tg_name=? WHERE id=?", (new, acc_id))
                renamed = {"tg_name": new, "was": old_tg or None}
                # Пол мог смениться вместе с именем — тогда старое фото врёт.
                # Снимаем отметку об аватаре, чтобы «оформить сейчас» подобрал новое.
                try:
                    from channels.ru_names import gender_of
                    if old_tg and gender_of(new) != gender_of(old_tg):
                        conn.execute("UPDATE accounts SET avatar=NULL WHERE id=?", (acc_id,))
                        renamed["avatar_reset"] = True
                except Exception:  # noqa: BLE001 — определение пола не критично
                    pass
    return JSONResponse({"ok": True, "renamed": renamed})


@app.post("/api/account/{acc_id}/avatar")
async def account_avatar_upload(acc_id: int, file: UploadFile = File(...)) -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        row = conn.execute("SELECT avatar FROM accounts WHERE id=?", (acc_id,)).fetchone()
        if not row:
            return JSONResponse({"error": "аккаунт не найден"}, status_code=404)
        old = row["avatar"] if "avatar" in row.keys() else None
    raw = await file.read()
    if not raw:
        return JSONResponse({"error": "пустой файл"}, status_code=400)
    if len(raw) > 5 * 1024 * 1024:
        return JSONResponse({"error": "картинка больше 5 МБ"}, status_code=400)
    ext = Path(file.filename or "img.png").suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
        ext = ".png"
    AVATAR_DIR.mkdir(parents=True, exist_ok=True)
    name = f"a{acc_id}{ext}"
    (AVATAR_DIR / name).write_bytes(raw)
    if old and old != name:
        try:
            (AVATAR_DIR / old).unlink(missing_ok=True)
        except OSError:
            pass
    with database.get_conn() as conn:
        conn.execute("UPDATE accounts SET avatar=? WHERE id=?", (name, acc_id))
    return JSONResponse({"ok": True, "avatar": name})


@app.post("/api/account/{acc_id}/proxy_auto")
def account_proxy_auto(acc_id: int) -> JSONResponse:
    """Выдать аккаунту СВОБОДНЫЙ прокси из пула (бесплатный MTProto или купленный socks5).

    Две правки против прежней версии:
    • ссылка строится через proxy_pool._link() — раньше tg://proxy склеивался руками из
      server/port/secret, и купленный socks5 превращался в нерабочую MTProto-строку;
    • берём только НЕ занятый адрес. Раньше брался первый живой по сортировке, и
      аккаунт мог получить прокси, на котором уже сидит другой: две сессии с одного
      IP — это и есть тот сценарий, что жжёт аккаунты."""
    from channels.proxy_pool import _hostport, pick_free
    from channels.telegram import proxy_key
    with database.get_conn() as conn:
        acc = conn.execute("SELECT id FROM accounts WHERE id=?", (acc_id,)).fetchone()
        if not acc:
            return JSONResponse({"error": "аккаунт не найден"}, status_code=404)
    # Свободным считается сервер, а не доменное имя (см. proxy_pool.pick_free): разные
    # имена одного сервера сажали разные аккаунты на один IP.
    got = pick_free(1, skip_id=acc_id)
    if not got:
        return JSONResponse({"error": "в пуле нет СВОБОДНЫХ живых прокси — обнови пул "
                                      "или загрузи свой список в разделе «Прокси»"},
                            status_code=400)
    link = got[0]
    hp = _hostport(proxy_key(link))      # запись пула лежит под доменом, не под IP
    with database.get_conn() as conn:
        conn.execute("UPDATE accounts SET proxy=? WHERE id=?", (link, acc_id))
        if hp:
            conn.execute("UPDATE proxies SET assigned_to=? WHERE server=? AND port=?",
                         (acc_id, hp[0], hp[1]))
    return JSONResponse({"ok": True, "proxy": link})


@app.post("/api/account/{acc_id}/login/start")
async def account_login_start(acc_id: int) -> JSONResponse:
    """Шаг 1 веб-логина: запросить у Telegram код подтверждения."""
    from channels.account_login_web import start_login
    res = await start_login(acc_id)
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


@app.post("/api/account/{acc_id}/login/sms")
async def account_login_sms(acc_id: int) -> JSONResponse:
    """Шаг 1б: переслать код по SMS, если он ушёл в приложение Telegram.

    У аккаунта со сгоревшей сессией нет ни одного активного устройства, и код
    «в приложение» доставить некуда — без этой кнопки вход невозможен."""
    from channels.account_login_web import resend_sms
    res = await resend_sms(acc_id)
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


@app.post("/api/account/{acc_id}/login/qr")
async def account_login_qr(acc_id: int) -> JSONResponse:
    """Вход по QR — когда код подтверждения получить нельзя.

    Telegram иногда шлёт код только «в приложение» и SMS не предлагает
    (next_type=None). Если до активного устройства не добраться, остаётся QR."""
    from channels.account_login_web import qr_start
    res = await qr_start(acc_id)
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)


@app.post("/api/account/{acc_id}/login/qr_wait")
async def account_login_qr_wait(acc_id: int, payload: dict = Body(default={})) -> JSONResponse:
    """Ждать скан QR. Ответ `expired` — ссылка протухла, в ней же новая."""
    from channels.account_login_web import qr_wait
    res = await qr_wait(acc_id, payload.get("password") or "")
    ok = res.get("ok") or res.get("need_password") or res.get("expired")
    return JSONResponse(res, status_code=200 if ok else 400)


@app.post("/api/account/{acc_id}/login/qr_cancel")
async def account_login_qr_cancel(acc_id: int) -> JSONResponse:
    """Закрыть временный клиент QR-входа (окно закрыли, не досканировав)."""
    from channels.account_login_web import qr_cancel
    return JSONResponse(await qr_cancel(acc_id))


@app.post("/api/account/{acc_id}/login/code")
async def account_login_code(acc_id: int, payload: dict = Body(...)) -> JSONResponse:
    """Шаг 2 веб-логина: ввести код (+ пароль 2FA при необходимости)."""
    from channels.account_login_web import submit_code
    res = await submit_code(acc_id, payload.get("code") or "", payload.get("password") or "")
    code = 200 if (res.get("ok") or res.get("need_password")) else 400
    return JSONResponse(res, status_code=code)


@app.post("/api/account/{acc_id}/proxy_find")
def account_proxy_find(acc_id: int) -> JSONResponse:
    """Найти живой бесплатный SOCKS5 и назначить аккаунту (с логом)."""
    res = _run_capture(["channels.proxy_find", "--assign", str(acc_id), "--need", "1", "--max-test", "120"], timeout=240)
    proxy = None
    with database.get_conn() as conn:
        row = conn.execute("SELECT proxy FROM accounts WHERE id=?", (acc_id,)).fetchone()
        if row:
            proxy = row["proxy"]
    return JSONResponse({"ok": res.get("ok"), "output": res.get("output"), "proxy": proxy})


@app.post("/api/account/{acc_id}/proxy_renew")
async def account_proxy_renew(acc_id: int) -> JSONResponse:
    """Замена прокси в один клик — под красный значок «мёртвый» в колонке «Прокси».

    Берёт готовые механизмы: сначала бесплатный MTProto из пула (proxy_pool), если
    там пусто или всё дохлое — свежий бесплатный SOCKS5 (proxy_find). Кандидата
    проверяем живым коннектом к Telegram и только после этого пишем в карточку с
    proxy_alive=1 — чтобы значок стал зелёным по факту, а не авансом.

    Прокси, уже стоящие на ДРУГИХ аккаунтах, не берём: антибан держится на
    «1 прокси = 1 аккаунт»."""
    import asyncio

    import config
    from channels import proxy_find, proxy_pool

    with database.get_conn() as conn:
        acc = conn.execute("SELECT id FROM accounts WHERE id=?", (acc_id,)).fetchone()
        if not acc:
            return JSONResponse({"error": "аккаунт не найден"}, status_code=404)
        from channels.telegram import proxy_key
        taken = {proxy_key(r["proxy"]) for r in conn.execute(
            "SELECT proxy FROM accounts WHERE IFNULL(proxy,'')<>'' AND id<>?", (acc_id,))}

    api_id, api_hash = int(config.TG_API_ID), config.TG_API_HASH
    tried = 0
    found = None
    seen: set[str] = set(taken)
    # 1) бесплатный MTProto из пула — свободных берём сразу пачкой и проверяем
    # параллельно: последовательно это до 8с на кандидата прямо в запросе.
    # Занятость pick_free считает сам, по серверам; в поток — он резолвит домены и
    # стучится в серверы.
    mts: list[str] = await asyncio.to_thread(proxy_pool.pick_free, 4, None, acc_id)
    if mts:
        tried += len(mts)
        checks = await asyncio.gather(*[
            proxy_pool._test_account_proxy(acc_id, f"#{acc_id}", px, api_id, api_hash)
            for px in mts])
        found = next((px for px, ok in zip(mts, checks) if ok), None)
        seen.update(mts)
    # 2) пул не выручил — идём за свежим бесплатным SOCKS5 (find_fast уже проверяет
    # каждого кандидата реальным запросом к Telegram, повторно не гоняем)
    if not found:
        fresh = await proxy_find.find_fast(need=1, max_test=120, exclude=seen)
        tried += 1 if fresh else 0
        found = fresh[0] if fresh else None
    if not found:
        return JSONResponse(
            {"error": "свободного живого прокси сейчас не нашлось — нажми ещё раз "
                      "(бесплатные списки обновляются) или купи резидентный через Proxy6",
             "tried": tried},
            status_code=503)
    with database.get_conn() as conn:
        conn.execute("UPDATE accounts SET proxy=?, proxy_alive=1, proxy_checked_at=datetime('now') "
                     "WHERE id=?", (found, acc_id))
        database.add_event(conn, "proxy_renew", f"🌐 Прокси заменён: аккаунт #{acc_id}",
                           f"новый прокси {found} (проверен коннектом к Telegram)",
                           level="good", account_id=acc_id)
    return JSONResponse({"ok": True, "proxy": found, "proxy_alive": 1, "tried": tried})


@app.post("/api/account/{acc_id}/warm_now")
def account_warm_now(acc_id: int) -> JSONResponse:
    """Прогреть один аккаунт сейчас и вернуть лог (для проверки из пульта)."""
    res = _run_capture(["channels.warmup", "--id", str(acc_id)], timeout=300)
    return JSONResponse({"ok": res.get("ok"), "output": res.get("output")})


@app.post("/api/account/{acc_id}/inventory")
def account_inventory(acc_id: int) -> JSONResponse:
    """Инвентаризация чатов ЭТОГО аккаунта (его сессия) — заносит группы/каналы в каталог."""
    res = _run_capture(["channels.chat_inventory", "--id", str(acc_id)], timeout=240)
    return JSONResponse({"ok": res.get("ok"), "output": res.get("output")})


# --------------------------------------------------------------------------- #
#  WhatsApp: по Node-процессу (whatsapp/index.js, Baileys) на привязанный номер. #
# --------------------------------------------------------------------------- #
# Пульт сам держит эти процессы (_wa_supervisor): поднимает после рестарта/деплоя,
# перезапускает упавшие. Процесс живёт в группе сервиса — systemd при рестарте
# пульта гасит и их, а супервизор нового процесса поднимает заново. Сессии номеров
# лежат в whatsapp/auth_<номер> (в .gitignore): деплой (reset --hard) их не стирает.
import os as _os
import secrets as _secrets
WA_DIR = Path(_os.environ.get("AXIOM_WA_DIR") or (BASE_DIR.parent / "whatsapp"))
# Токен доступа Node → /wa/* (см. _auth_gate). Новый на каждый запуск пульта: дочерние
# процессы получают его в env и умирают вместе с пультом.
WA_TOKEN = _secrets.token_hex(16)
_WA_PROCS: dict = {}   # acc_id -> Popen
_WA_LOG: dict = {}     # acc_id -> последние строки вывода (для кода привязки и пульта)
_WA_SPAWNED: dict = {}  # acc_id -> time.time() последнего запуска (антицикл)
WA_RESPAWN_SEC = 120
WA_REPLACED_PAUSE_SEC = 30 * 60


def _wa_node() -> str | None:
    import shutil
    return shutil.which("node") or (r"C:\Program Files\nodejs\node.exe"
                                    if Path(r"C:\Program Files\nodejs\node.exe").exists() else None)


def _wa_modules_outdated() -> bool:
    """Установленный Baileys другой старшей версии, чем требует package.json.

    node_modules и package-lock на сервере не в git: без этой проверки смена версии
    в package.json деплоем не доезжала бы — модули ставились только при первом
    запуске. 08.12.2026 WhatsApp перестал принимать отправку от Baileys 6.7.24
    (bad-request 400 на sendMessage у всех номеров), 7.2.1 отправляет."""
    import json as _json
    import re
    try:
        want = _json.loads((WA_DIR / "package.json").read_text(encoding="utf-8"))[
            "dependencies"]["@whiskeysockets/baileys"]
        have = _json.loads((WA_DIR / "node_modules" / "@whiskeysockets" / "baileys" /
                            "package.json").read_text(encoding="utf-8"))["version"]
    except (OSError, KeyError, ValueError):
        return False
    w = re.search(r"\d+", want)
    h = re.search(r"\d+", have)
    return bool(w and h and w.group() != h.group())


def _wa_ensure_modules() -> str | None:
    """node_modules ставим сами при первом запуске на сервере. None — всё готово."""
    import shutil
    import subprocess
    if (WA_DIR / "node_modules" / "@whiskeysockets").exists() and not _wa_modules_outdated():
        return None
    npm = shutil.which("npm")
    if not npm:
        return "npm не найден — поставь Node.js 20+"
    try:
        r = subprocess.run([npm, "install", "--omit=dev", "--no-audit", "--no-fund"],
                           cwd=str(WA_DIR), capture_output=True, text=True, timeout=600)
    except Exception as e:  # noqa: BLE001
        return f"npm install упал: {e}"
    if r.returncode != 0:
        return "npm install: " + (r.stderr or r.stdout or "")[-400:]
    return None


def _wa_digits(phone: str | None) -> str:
    import re
    return re.sub(r"\D", "", phone or "")


def _wa_has_session(digits: str) -> bool:
    """Номер привязан на ЭТОЙ машине. creds.json Baileys создаёт сразу при старте, а
    поле me заполняет уже в момент ЗАПРОСА кода — ещё до ввода на телефоне. Признак
    завершённой привязки — account (подпись устройства, приходит только после
    подтверждения с телефона), для обоих способов: по коду и по QR."""
    f = WA_DIR / f"auth_{digits}" / "creds.json"
    try:
        return bool(json.loads(f.read_text(encoding="utf-8")).get("account"))
    except (OSError, ValueError):
        return False


def _wa_alive(acc_id: int) -> bool:
    p = _WA_PROCS.get(acc_id)
    return bool(p and p.poll() is None)


def _wa_spawn(acc_id: int, pair: bool = False):
    """Запустить Node-процесс номера. Старый процесс этого номера гасим: два
    подключения одним номером WhatsApp рвёт кодом 440 и оба падают."""
    import subprocess
    import threading
    with database.get_conn() as conn:
        a = conn.execute("SELECT phone, proxy, COALESCE(proxy_alive,1) proxy_alive "
                         "FROM accounts WHERE id=?", (acc_id,)).fetchone()
    if not a:
        raise RuntimeError("аккаунт не найден")
    digits = _wa_digits(a["phone"])
    if not digits:
        raise RuntimeError("у аккаунта не задан номер телефона")
    if not (WA_DIR / "index.js").exists():
        raise RuntimeError(f"WhatsApp-модуль не найден в {WA_DIR}")
    node = _wa_node()
    if not node:
        raise RuntimeError("Node.js не найден — установи Node 20+")
    err = _wa_ensure_modules()
    if err:
        raise RuntimeError(err)
    _wa_stop(acc_id)
    args = [node, "index.js", "--auth", digits, "--account", str(acc_id)]
    if pair:
        args.append("--pair")
    # Прокси номера из Telegram сюда НЕ подставляем. 24.09.2026 первая же привязка
    # 967 упёрлась в бесплатный SOCKS из пула, который уже умер: WhatsApp получал
    # «Connection Closed» по кругу, код не выдавался. Статичный IP сервера для
    # WhatsApp — нормальный стабильный адрес; «сессия с двух IP» — беда Telegram,
    # не WhatsApp. Нужен прокси — задай его явно в env AXIOM_WA_PROXY_<id аккаунта>.
    px = (_os.environ.get(f"AXIOM_WA_PROXY_{acc_id}") or "").strip()
    if px:
        args += ["--proxy", px]
    env = dict(_os.environ)
    env["AXIOM_BRIDGE"] = f"http://127.0.0.1:{_os.environ.get('AXIOM_PORT', '8000')}"
    env["AXIOM_WA_TOKEN"] = WA_TOKEN
    log_path = config.BASE_DIR / "data" / "logs" / f"wa_{acc_id}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if log_path.exists() and log_path.stat().st_size > 5_000_000:
            log_path.unlink()
    except OSError:
        pass
    proc = subprocess.Popen(args, cwd=str(WA_DIR), env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                            errors="replace")
    _WA_PROCS[acc_id] = proc
    _WA_SPAWNED[acc_id] = _t.time()
    buf: list[str] = []
    _WA_LOG[acc_id] = buf

    def _reader() -> None:
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"\n=== {_dtmod.datetime.now():%Y-%m-%d %H:%M:%S} старт {' '.join(args[1:4])}\n")
            for ln in proc.stdout:  # type: ignore[union-attr]
                f.write(ln)
                f.flush()
                buf.append(ln)
                if len(buf) > 300:
                    del buf[:100]
    threading.Thread(target=_reader, daemon=True).start()
    return proc


def _wa_stop(acc_id: int) -> None:
    p = _WA_PROCS.pop(acc_id, None)
    if p and p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=10)
        except Exception:  # noqa: BLE001
            p.kill()


def _wa_stop_all() -> None:
    for aid in list(_WA_PROCS):
        _wa_stop(aid)


def _wa_supervisor() -> None:
    """Держит поднятыми процессы всех привязанных WhatsApp-номеров.

    Не поднимаем: при выключенном тумблере (settings.wa_enabled=off), у забаненных,
    у номеров без сессии на ЭТОЙ машине (привязали когда-то на ноутбуке — нужен новый
    код в пульте), и полчаса после 440 «сессию перехватило другое подключение» —
    иначе мы бы бодались с тем, кто её перехватил, и WhatsApp снял бы привязку."""
    _t.sleep(20)
    while True:
        try:
            with database.get_conn() as conn:
                on = database.get_setting(conn, "wa_enabled", "on") != "off"
                rows = conn.execute(
                    "SELECT id, phone, status, wa_state, wa_state_at FROM accounts "
                    "WHERE wa_authed='yes'").fetchall()
            if not on:
                _wa_stop_all()
            else:
                for r in rows:
                    aid = r["id"]
                    if _wa_alive(aid):
                        continue
                    if r["status"] == "banned":
                        continue
                    digits = _wa_digits(r["phone"])
                    if not digits or not _wa_has_session(digits):
                        if r["wa_state"] != "no_session":
                            with database.get_conn() as conn:
                                conn.execute("UPDATE accounts SET wa_state='no_session', "
                                             "wa_state_at=datetime('now') WHERE id=?", (aid,))
                        continue
                    if _t.time() - _WA_SPAWNED.get(aid, 0) < WA_RESPAWN_SEC:
                        continue
                    if r["wa_state"] == "replaced" and r["wa_state_at"]:
                        try:
                            age = (_dtmod.datetime.utcnow() - _dtmod.datetime.fromisoformat(
                                str(r["wa_state_at"]))).total_seconds()
                        except ValueError:
                            age = WA_REPLACED_PAUSE_SEC
                        if age < WA_REPLACED_PAUSE_SEC:
                            continue
                    try:
                        _wa_spawn(aid)
                        print(f"[wa] поднял процесс номера #{aid}")
                    except Exception as e:  # noqa: BLE001
                        print(f"[wa] #{aid}: {e}")
                        _WA_SPAWNED[aid] = _t.time()
        except Exception as e:  # noqa: BLE001 — фоновый тик не должен ронять пульт
            print(f"[wa supervisor] {e}")
        _t.sleep(30)


@app.get("/api/wa/status")
def wa_status_api() -> JSONResponse:
    """WhatsApp-номера: привязан ли, жив ли процесс, что в очереди."""
    with database.get_conn() as conn:
        on = database.get_setting(conn, "wa_enabled", "on") != "off"
        rows = conn.execute(
            "SELECT id, label, phone, wa_authed, wa_state, wa_state_at, "
            "COALESCE(protected,0) protected FROM accounts "
            "WHERE wa_authed IN ('yes','no') OR wa_state IS NOT NULL ORDER BY id").fetchall()
        out = []
        for r in rows:
            q = conn.execute(
                "SELECT SUM(status IN ('pending','sending')) queued, "
                "SUM(status='sent' AND date(sent_at)=date('now')) sent_today, "
                "SUM(status='failed') failed FROM wa_outbox WHERE account_id=?",
                (r["id"],)).fetchone()
            d = dict(r)
            d["running"] = _wa_alive(r["id"])
            d["has_session"] = _wa_has_session(_wa_digits(r["phone"]))
            d["queued"] = q["queued"] or 0
            d["sent_today"] = q["sent_today"] or 0
            d["failed"] = q["failed"] or 0
            d["log"] = "".join(_WA_LOG.get(r["id"], [])[-15:])
            out.append(d)
    return JSONResponse({"enabled": on, "accounts": out, "node": bool(_wa_node()),
                         "dir": str(WA_DIR)})


@app.post("/api/wa/toggle")
def wa_toggle(payload: dict = Body(...)) -> JSONResponse:
    """Общий рубильник WhatsApp: off — гасим все процессы номеров (очередь ждёт)."""
    on = "on" if payload.get("enabled") else "off"
    with database.get_conn() as conn:
        database.set_setting(conn, "wa_enabled", on)
    if on == "off":
        _wa_stop_all()
    return JSONResponse({"ok": True, "enabled": on == "on"})




def _wa_qr_state(acc_id: int) -> dict:
    """Последний QR из вывода процесса номера + подключился ли он уже."""
    qr, connected, closed = None, False, None
    for ln in list(_WA_LOG.get(acc_id, [])):
        if ln.startswith("QRSVG: "):
            qr = ln[7:].strip()
        elif "подключён как" in ln:
            connected = True
        elif "[conn] закрыт" in ln:
            closed = ln.strip()
    return {"qr": qr, "connected": connected, "closed": closed,
            "running": _wa_alive(acc_id)}


@app.post("/api/account/{acc_id}/wa_qr")
def account_wa_qr_start(acc_id: int) -> JSONResponse:
    """Привязка WhatsApp по QR: запускаем процесс номера без --pair и ждём первый QR.
    Дальше страница опрашивает GET /wa_qr — QR обновляется каждые ~20 секунд."""
    import shutil
    import time
    database.init_db()
    with database.get_conn() as conn:
        ph = conn.execute("SELECT phone FROM accounts WHERE id=?", (acc_id,)).fetchone()
    digits = _wa_digits(ph["phone"] if ph else "")
    if digits and not _wa_has_session(digits):
        _wa_stop(acc_id)
        shutil.rmtree(WA_DIR / f"auth_{digits}", ignore_errors=True)
    for attempt in range(2):
        try:
            _wa_spawn(acc_id, pair=False)
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"error": str(e)}, status_code=400)
        with database.get_conn() as conn:
            conn.execute("UPDATE accounts SET wa_state='pairing', wa_state_at=datetime('now') "
                         "WHERE id=?", (acc_id,))
        deadline = time.time() + 40
        while time.time() < deadline:
            st = _wa_qr_state(acc_id)
            if st["qr"] or st["connected"] or not st["running"]:
                break
            time.sleep(0.5)
        st = _wa_qr_state(acc_id)
        if st["connected"]:
            return JSONResponse({"ok": True, "already": True,
                                 "hint": "Номер уже привязан — QR не нужен."})
        if st["qr"]:
            return JSONResponse({"ok": True, **st})
        # 401 на старте: процесс сам стёр мёртвую сессию — пробуем ещё раз начисто.
        if attempt == 0 and st["closed"] and "code=401" in st["closed"]:
            continue
        break
    _wa_stop(acc_id)
    return JSONResponse({"ok": False, "error": "не удалось получить QR (см. лог)",
                         "output": "".join(_WA_LOG.get(acc_id, [])[-20:])})


@app.get("/api/account/{acc_id}/wa_qr")
def account_wa_qr_poll(acc_id: int) -> JSONResponse:
    return JSONResponse(_wa_qr_state(acc_id))


@app.post("/api/account/{acc_id}/wa_login")
def account_wa_login(acc_id: int) -> JSONResponse:
    """Подключить WhatsApp по коду привязки: запускает Node-процесс номера в режиме
    привязки и возвращает 8-значный код. Код вводишь на телефоне: WhatsApp →
    Связанные устройства → Привязать → по номеру телефона. После привязки этот же
    процесс остаётся работать (слушает входящие, берёт очередь) — супервизор его
    не дублирует.

    Если старая сессия номера мертва (сняли привязку с телефона), Node получает 401,
    сам стирает её и выходит — тогда пробуем второй раз уже начисто."""
    for attempt in range(2):
        resp = _wa_login_once(acc_id)
        body = json.loads(resp.body)
        if body.get("ok") or attempt or "code=401" not in (body.get("output") or ""):
            return resp
    return resp


def _wa_login_once(acc_id: int) -> JSONResponse:
    import re
    import shutil
    import time
    database.init_db()
    # Недопривязанная сессия (код запросили, но не ввели) WhatsApp отбивает кодом 401,
    # и новый код с ней не получить — стираем её. Готовую сессию не трогаем.
    with database.get_conn() as conn:
        ph = conn.execute("SELECT phone FROM accounts WHERE id=?", (acc_id,)).fetchone()
    digits = _wa_digits(ph["phone"] if ph else "")
    if digits and not _wa_has_session(digits):
        _wa_stop(acc_id)
        shutil.rmtree(WA_DIR / f"auth_{digits}", ignore_errors=True)
    try:
        _wa_spawn(acc_id, pair=True)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e)}, status_code=400)
    with database.get_conn() as conn:
        conn.execute("UPDATE accounts SET wa_state='pairing', wa_state_at=datetime('now') "
                     "WHERE id=?", (acc_id,))
    proc = _WA_PROCS[acc_id]
    code = None
    deadline = time.time() + 45
    while time.time() < deadline:
        for ln in list(_WA_LOG.get(acc_id, [])):
            m = re.search(r"КОД:\s*([A-Z0-9\-]{6,12})", ln)
            if m:
                code = m.group(1).strip()
                break
            if "подключён как" in ln:
                return JSONResponse({"ok": True, "already": True,
                                     "hint": "Номер уже привязан — процесс подключился по "
                                             "сохранённой сессии, код не нужен."})
        if code or proc.poll() is not None:
            break
        time.sleep(0.4)
    if code:
        return JSONResponse({"ok": True, "code": code,
                             "hint": "На телефоне: WhatsApp → Связанные устройства → Привязать "
                                     "устройство → «Привязать по номеру телефона» → введи код. "
                                     "Статус «WA ✓» появится сам через несколько секунд."})
    _wa_stop(acc_id)
    return JSONResponse({"ok": False, "error": "не удалось получить код привязки (см. лог)",
                         "output": "".join(_WA_LOG.get(acc_id, [])[-20:])}, status_code=200)


@app.post("/api/account/{acc_id}/tdesktop")
def account_tdesktop(acc_id: int) -> JSONResponse:
    """Собрать портативный Telegram Desktop для аккаунта (зайти в него руками)."""
    res = _run_capture(["channels.tg_export", "--id", str(acc_id)], timeout=200)
    out = res.get("output") or ""
    info = {}
    try:
        import json as _json
        info = _json.loads(out.strip().split("\n")[-1])
    except Exception:  # noqa: BLE001
        pass
    return JSONResponse({"ok": bool(info.get("ok")), "folder": info.get("folder"),
                         "exe": info.get("exe"), "error": info.get("error"), "output": out})


@app.get("/api/account/{acc_id}/chats")
def account_chats(acc_id: int) -> JSONResponse:
    """Чаты, числящиеся за аккаунтом (по инвентаризации) — для резервного списка в карточке."""
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, title, username, link, kind, members_count, can_write "
            "FROM chats WHERE joined_by=? AND in_account='yes' ORDER BY members_count DESC NULLS LAST, title",
            (acc_id,)).fetchall()
    return JSONResponse([dict(r) for r in rows])


@app.post("/api/account/{acc_id}/gen_bio")
def account_gen_bio(acc_id: int) -> JSONResponse:
    """Сгенерировать короткое человеческое bio (ИИ) под роль/легенду аккаунта."""
    from channels.profile_gen import generate_bio
    with database.get_conn() as conn:
        row = conn.execute("SELECT role, label, description FROM accounts WHERE id=?", (acc_id,)).fetchone()
    if not row:
        return JSONResponse({"error": "аккаунт не найден"}, status_code=404)
    bio = generate_bio(role=row["role"], label=row["label"], description=row["description"])
    return JSONResponse({"ok": True, "bio": bio})


@app.post("/api/account/{acc_id}/profile_setup")
async def account_profile_setup(acc_id: int) -> JSONResponse:
    """Оформить профиль сейчас: аватар + bio (описание) из карточки + приватность
    (спрятать номер, защита от репортов). Приватность применяется даже если карточка
    пустая — спрятать номер полезно любому купленному аккаунту."""
    from telethon.sessions import StringSession
    from channels.avatar_gen import ensure_avatar
    from channels.telegram import build_client
    from channels.warmup import _setup_profile
    with database.get_conn() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (acc_id,)).fetchone()
    if not row:
        return JSONResponse({"error": "аккаунт не найден"}, status_code=404)
    acc = dict(row)
    if not acc.get("tg_session"):
        return JSONResponse({"error": "у аккаунта нет сессии — сначала залогинь его (кнопка «Логин»)"}, status_code=400)
    acc["avatar"] = ensure_avatar(acc)   # сток/ИИ-фото под пол из имени, если своё не загружено
    client = build_client(StringSession(acc["tg_session"]), acc.get("proxy"),
                          acc.get("api_id"), acc.get("api_hash"))
    # Слушатель держит своё подключение к этой же сессии — без паузы второе
    # подключение отсюда читается Telegram как угон (AuthKeyDuplicatedError).
    # Ровно так 12.09.2026 при оформлении профилей легло 19 аккаунтов разом,
    # включая старые боевые, не участвовавшие в операции напрямую — слушатель
    # держит ~50 сессий одновременно, и коллизия задевает случайные из них.
    # _listener_released — обычный (sync) контекстный менеджер с блокирующим
    # sleep(7) внутри; в async-роуте это заморозило бы event loop на 7с и
    # придержало бы ВСЕ остальные запросы к пульту. Входим/выходим из него в
    # отдельном потоке через asyncio.to_thread, а Telegram-вызовы внутри
    # остаются await — event loop не блокируется ни на паузе, ни на работе.
    import asyncio
    ctx = _listener_released()
    await asyncio.to_thread(ctx.__enter__)
    try:
        await client.start()
        done = await _setup_profile(client, acc, force=True)   # bio+аватар+приватность
        me = await client.get_me()
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"не удалось оформить: {e}"}, status_code=400)
    finally:
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            pass
        await asyncio.to_thread(ctx.__exit__, None, None, None)
    return JSONResponse({"ok": True, "username": me.username or str(me.id), "set": done})


@app.get("/api/account/{acc_id}/inspect")
async def account_inspect(acc_id: int) -> JSONResponse:
    """Инспектор: живой профиль аккаунта (как оформлен, спрятан ли номер) + диалоги."""
    from channels.inspect import inspect
    with database.get_conn() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (acc_id,)).fetchone()
    if not row:
        return JSONResponse({"error": "аккаунт не найден"}, status_code=404)
    acc = dict(row)
    if not acc.get("tg_session"):
        return JSONResponse({"error": "нет сессии — сначала подключи аккаунт (кнопка «Подключить»)"}, status_code=400)
    try:
        data = await inspect(acc)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"не удалось прочитать аккаунт: {e}"}, status_code=400)
    return JSONResponse(data)


@app.get("/api/account/{acc_id}/dialog_messages")
async def account_dialog_messages(acc_id: int, peer: int) -> JSONResponse:
    """Сообщения выбранного диалога аккаунта (peer — id из /inspect). Read-only."""
    from channels.inspect import dialog_messages
    with database.get_conn() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (acc_id,)).fetchone()
    if not row:
        return JSONResponse({"error": "аккаунт не найден"}, status_code=404)
    acc = dict(row)
    if not acc.get("tg_session"):
        return JSONResponse({"error": "нет сессии"}, status_code=400)
    try:
        data = await dialog_messages(acc, peer)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"не удалось прочитать переписку: {e}"}, status_code=400)
    return JSONResponse(data)


@app.get("/api/account/{acc_id}/avatar")
def account_avatar(acc_id: int):
    with database.get_conn() as conn:
        row = conn.execute("SELECT avatar FROM accounts WHERE id=?", (acc_id,)).fetchone()
    name = row["avatar"] if row and "avatar" in row.keys() else None
    if not name or not (AVATAR_DIR / name).exists():
        return JSONResponse({"error": "нет аватара"}, status_code=404)
    return FileResponse(AVATAR_DIR / name)


@app.post("/api/accounts/{acc_id}/proxy")
def accounts_set_proxy(acc_id: int, payload: dict = Body(...)) -> JSONResponse:
    proxy = (payload.get("proxy") or "").strip() or None
    with database.get_conn() as conn:
        conn.execute("UPDATE accounts SET proxy=? WHERE id=?", (proxy, acc_id))
    return JSONResponse({"ok": True, "proxy": proxy})


@app.post("/api/accounts/proxy_all")
def accounts_proxy_all(payload: dict = Body(...)) -> JSONResponse:
    proxy = (payload.get("proxy") or "").strip() or None
    with database.get_conn() as conn:
        conn.execute("UPDATE accounts SET proxy=?", (proxy,))
    return JSONResponse({"ok": True})


# ---- Пул бесплатных MTProto-прокси --------------------------------------- #
@app.get("/api/proxies")
def proxies_list() -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT p.*, a.label AS acc_label FROM proxies p "
            "LEFT JOIN accounts a ON a.id=p.assigned_to "
            "ORDER BY (p.status='alive') DESC, p.ping_ms IS NULL, p.ping_ms"
        ).fetchall()
        alive = conn.execute("SELECT COUNT(*) c FROM proxies WHERE status='alive'").fetchone()["c"]
    return JSONResponse({"alive": alive, "items": [dict(r) for r in rows]})


@app.post("/api/proxies/refresh")
def proxies_refresh() -> JSONResponse:
    """Собрать свежие прокси из каналов и веб-списков, проверить, раздать аккаунтам.

    Таймаут 900с, а не 240: заход читает десяток каналов-доноров плюс веб-списки и
    проверяет полторы сотни адресов РЕАЛЬНЫМ подключением к Telegram — после
    расширения донорской базы в 240с он перестал укладываться и обрывался на
    середине, так и не раздав собранное."""
    res = _run_capture(["channels.proxy_pool", "--refresh"], timeout=900)
    return JSONResponse({"ok": res.get("ok"), "output": res.get("output")})


@app.post("/api/proxies/import")
def proxies_import(payload: dict = Body(...)) -> JSONResponse:
    """Загрузить СВОЙ список прокси (купленных у провайдера) в пул.

    Пул наполнялся единственным способом — харвестом бесплатных MTProto из публичных
    каналов, и положить купленные адреса было некуда: платный прокси попадал в систему
    только напрямую в accounts.proxy (как делает proxy6_bulk), минуя учёт, авто-раздачу
    и лечение. Этот роут — вход в пул для любого провайдера.

    Принимает text (многострочный) или list. Форматы: socks5://user:pass@host:port,
    http://…, host:port:user:pass, host:port, а также tg://proxy (смешанный список).
    """
    from channels import proxy_pool
    raw = payload.get("text")
    if raw is None:
        raw = payload.get("proxies") or payload.get("list") or []
    source = (payload.get("source") or "manual").strip()[:64] or "manual"
    try:
        res = proxy_pool.import_list(raw, source=source)
    except Exception as e:  # noqa: BLE001 — кривой ввод не должен ронять пульт
        return JSONResponse({"error": f"не смог разобрать список: {e}"}, status_code=400)
    if not res["added"]:
        return JSONResponse({"ok": True, **res, "checking": False})
    # Импорт кладёт записи со статусом 'new' — раздача берёт только 'alive'. Без
    # проверки оператор увидел бы «загружено 100», а в раздаче ноль и никакого
    # объяснения. Запускаем refresh в фоне: он прогонит новые адреса живым
    # подключением и сразу раздаст их аккаунтам без прокси.
    import subprocess
    import sys
    try:
        subprocess.Popen([sys.executable, "-m", "channels.proxy_pool", "--refresh"],
                         cwd=str(BASE_DIR.parent))
        checking = True
    except Exception as e:  # noqa: BLE001
        print(f"[proxies import] не смог запустить проверку: {e}")
        checking = False
    return JSONResponse({"ok": True, **res, "checking": checking})


@app.post("/api/proxies/{pid}/delete")
def proxies_delete(pid: int) -> JSONResponse:
    """Убрать запись из пула вручную (истёк срок аренды, сменил провайдера).

    Аккаунт, которому этот адрес уже выдан, НЕ трогаем: обнулять accounts.proxy
    опасно — пустой proxy у build_client означает не «без прокси», а выход с общего
    IP сервера. Аккаунт продолжит ходить по старому адресу, пока heal не подставит
    новый; здесь мы лишь убираем адрес из выдачи."""
    database.init_db()
    with database.get_conn() as conn:
        cur = conn.execute("DELETE FROM proxies WHERE id=?", (pid,))
    if not (cur.rowcount or 0):
        return JSONResponse({"error": "прокси не найден"}, status_code=404)
    return JSONResponse({"ok": True, "deleted": pid})


@app.get("/api/proxies/auto")
def proxies_auto_get() -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        return JSONResponse({
            "auto": database.get_setting(conn, "proxy_auto", "off") == "on",
            "interval_min": int(database.get_setting(conn, "proxy_interval_min", "360")),
            "interval_h": int(database.get_setting(conn, "proxy_interval_min", "360")) // 60,
            "last_run": database.get_setting(conn, "proxy_last_run", None),
        })


@app.post("/api/proxies/auto")
def proxies_auto_set(payload: dict = Body(...)) -> JSONResponse:
    """interval_min — в МИНУТАХ (приоритет), interval_h — в часах (старый вызов).

    Часами задать сбор чаще раза в час было нельзя, а публичный MTProto-прокси живёт
    30 минут — пару часов: за 2 часа между заходами половина собранного успевала
    умереть, отсюда вечный дефицит пула. Нижняя граница 15 минут: один заход читает
    каналы и проверяет полторы сотни адресов реальными подключениями — это минуты
    работы, запускать его чаще значит гнать заходы внахлёст без новых прокси на
    выходе (доноры обновляются раз в часы, а не секунды)."""
    auto = "on" if payload.get("auto") else "off"
    if payload.get("interval_min") is not None:
        interval_min = max(15, min(int(payload["interval_min"]), 24 * 60))
    else:
        interval_min = max(15, int(payload.get("interval_h") or 6) * 60)
    with database.get_conn() as conn:
        database.set_setting(conn, "proxy_auto", auto)
        database.set_setting(conn, "proxy_interval_min", str(interval_min))
    return JSONResponse({"ok": True, "auto": auto == "on",
                         "interval_min": interval_min,
                         "interval_h": round(interval_min / 60, 2)})


@app.get("/api/keywords/auto")
def keywords_auto_get() -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        return JSONResponse({
            "auto": database.get_setting(conn, "kw_auto", "off") == "on",
            "interval_min": int(database.get_setting(conn, "kw_interval_min", "60")),
            "last_run": database.get_setting(conn, "kw_last_run", None),
        })


@app.post("/api/keywords/auto")
def keywords_auto_set(payload: dict = Body(...)) -> JSONResponse:
    auto = "on" if payload.get("auto") else "off"
    interval_min = max(15, int(payload.get("interval_min") or 60))
    with database.get_conn() as conn:
        database.set_setting(conn, "kw_auto", auto)
        database.set_setting(conn, "kw_interval_min", str(interval_min))
    return JSONResponse({"ok": True, "auto": auto == "on", "interval_min": interval_min})


@app.post("/api/keywords/listen_now")
def keywords_listen_now() -> JSONResponse:
    """Прослушать чаты по ключам СЕЙЧАС (фоновый процесс)."""
    _spawn("channels.chat_keywords", "--limit", "300")
    return JSONResponse({"ok": True})


LOG_DIR = config.DB_PATH.parent / "logs"


def _log_run(name: str, result) -> None:
    """Пишет вывод фонового запуска в файл-лог (data/logs/<name>.log) — чтобы
    не гадать по немой консоли, что реально произошло на автомате.

    Размер файла ограничен: у логов не было потолка, и proxy_heal.log дорос до 20 МБ,
    а listener.log — до 173 МБ при 3.5 ГБ свободного диска. Кончающееся место на
    диске SQLite отдаёт как «database is locked», а это у нас уже оплачено
    аккаунтами (см. _rotate_if_big в channels/listener.py)."""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        ts = __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        out = (result.stdout or "") + (result.stderr or "")
        try:
            from channels.listener import _rotate_if_big
            _rotate_if_big(LOG_DIR / f"{name}.log")
        except Exception:  # noqa: BLE001 — ротация не должна мешать самой записи
            pass
        with open(LOG_DIR / f"{name}.log", "a", encoding="utf-8") as f:
            f.write(f"\n===== {ts} (код выхода {result.returncode}) =====\n{out}\n")
    except Exception as e:  # noqa: BLE001
        print(f"[log {name}] не удалось записать лог: {e}")


_SECRET_RE = None


def _mask_secrets(text: str) -> str:
    """Вырезать секреты из лога ПЕРЕД отдачей наружу.

    Логи пишут всё подряд, включая строки подключения и куски окружения: там живьём
    встречаются ключи API, пароли прокси и StringSession аккаунта. Лог смотрят, чтобы
    понять поломку, а не чтобы раздать доступы — поэтому маскируем на выходе, а не
    надеемся, что «туда ничего такого не попадёт»."""
    global _SECRET_RE
    import re
    if _SECRET_RE is None:
        _SECRET_RE = re.compile(
            r"(sk-[A-Za-z0-9_\-]{8,}"          # ключи Anthropic/DeepSeek/OpenAI
            r"|AIza[A-Za-z0-9_\-]{10,}"         # Google
            r"|[A-Za-z0-9+/]{40,}={0,2}"        # длинные base64 (сессии Telethon)
            r"|(?<=://)[^:@/\s]+:[^@/\s]+(?=@))"  # логин:пароль в прокси-URL
        )
    masked = _SECRET_RE.sub("***", text or "")
    # плюс явные значения из окружения — на случай формата, что не поймал шаблон
    for var in ("ANTHROPIC_API_KEY", "DEEPSEEK_API_KEY", "GEMINI_API_KEY",
                "TG_API_HASH", "AXIOM_PASSWORD", "TG_STRING_SESSION"):
        val = (getattr(config, var, "") or "").strip()
        if val and len(val) > 6:
            masked = masked.replace(val, "***")
    return masked


@app.get("/api/logs")
def logs_tail(name: str = "service", lines: int = 200) -> JSONResponse:
    """Хвост логов прямо из пульта — чтобы разбирать поломку, не заходя на сервер.

    name=service — журнал systemd (туда идёт весь stdout пульта: ошибки агента,
    слушателя, рассылки). Иначе — файл из data/logs/<name>.log.
    Секреты маскируются (см. _mask_secrets). Доступ — под общим паролем пульта."""
    n = max(10, min(int(lines or 200), 2000))
    if name == "service":
        import subprocess
        try:
            r = subprocess.run(
                ["journalctl", "-u", "axiom-web", "-n", str(n), "--no-pager"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
            out = (r.stdout or "") + (r.stderr or "")
            if not out.strip():
                return JSONResponse({"name": name, "text": "",
                                     "note": "journalctl пуст или недоступен под этим пользователем"})
        except FileNotFoundError:
            return JSONResponse({"name": name, "text": "",
                                 "note": "journalctl не найден (не systemd-хост)"})
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"name": name, "text": "", "note": f"не смог прочитать: {e}"})
        return JSONResponse({"name": name, "text": _mask_secrets(out)[-200000:]})
    # файловые логи фоновых запусков
    safe = "".join(ch for ch in name if ch.isalnum() or ch in "_-")
    p = LOG_DIR / f"{safe}.log"
    if not p.exists():
        avail = sorted(x.stem for x in LOG_DIR.glob("*.log")) if LOG_DIR.exists() else []
        return JSONResponse({"error": f"нет лога «{safe}»", "available": avail}, status_code=404)
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e)}, status_code=500)
    tail = "\n".join(text.splitlines()[-n:])
    return JSONResponse({"name": safe, "text": _mask_secrets(tail)})


def _proxy_heal_scheduler() -> None:
    """Быстрое лечение прокси: раз в PROXY_HEAL_MIN минут проверить и переставить отвалившиеся.

    ЗАЧЕМ ОТДЕЛЬНЫМ ЦИКЛОМ. Лечение (proxy_pool.heal) висело прицепом к обновлению пула
    (--refresh), а тот ходит раз в несколько часов (proxy_interval_min, по умолчанию 360).
    Прокси же отваливается за минуты: аккаунт с мёртвым адресом выпадает из прогрева и из
    рассылки — и стоит так до следующего планового прогона, то есть полдня. Пул и лечение
    живут в РАЗНОМ ритме: искать новые прокси раз в 2-6 часов нормально, а замечать
    отвалившийся нужно за минуты. Поэтому здесь свой таймер, не связанный с --refresh.

    Безопасно гонять часто: heal НЕ трогает аккаунты, подключённые слушателем прямо
    сейчас (смена прокси под живой сессией = второй IP на том же ключе = сожжённая
    сессия, см. комментарий в proxy_pool.heal). Отвалившиеся не подключены по
    определению, их и лечим. Плюс сам heal идемпотентен: живой прокси он оставляет как
    есть, только помечает proxy_alive=1.

    warming_only=False (флаг --all): чинить надо не только прогреваемых, но и боевых —
    именно они шлют кампании, и именно их простой стоит денег.
    """
    import os
    import subprocess
    import sys
    import time
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    while True:
        time.sleep(60)
        try:
            with database.get_conn() as conn:
                if database.get_setting(conn, "proxy_heal_auto", "on") == "off":
                    continue
                every = int(database.get_setting(conn, "proxy_heal_min", "5"))
                last = float(database.get_setting(conn, "proxy_heal_last_ts", "0") or 0)
            if (time.time() - last) < max(1, every) * 60:
                continue
            with database.get_conn() as conn:
                database.set_setting(conn, "proxy_heal_last_ts", str(time.time()))
            res = subprocess.run(
                [sys.executable, "-m", "channels.proxy_pool", "--heal", "--all"],
                cwd=str(BASE_DIR.parent), timeout=600, env=env,
                capture_output=True, text=True, encoding="utf-8", errors="replace")
            _log_run("proxy_heal", res)
            # Сводку в колокольчик — только когда реально что-то переставили. Тик частый,
            # и «проверил, всё живо» каждые 5 минут превратит ленту в шум.
            # Считаем по итоговому JSON, который heal печатает последней строкой:
            # разбор человекочитаемых print'ов ломается от любой правки формулировки.
            healed = nopool = 0
            for line in reversed((res.stdout or "").strip().splitlines()):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    try:
                        import json as _json
                        d = _json.loads(line)
                        healed, nopool = int(d.get("healed", 0)), int(d.get("no_pool", 0))
                    except Exception:  # noqa: BLE001 — не JSON, значит не наша строка
                        pass
                    break
            if healed or nopool:
                with database.get_conn() as conn:
                    database.add_event(
                        conn, "proxy_heal",
                        f"🌐 Прокси: переставлено {healed}" + (f", без замены {nopool}" if nopool else ""),
                        ("Отвалившиеся прокси заменены на живые из пула автоматически."
                         if not nopool else
                         f"Заменено {healed}, но {nopool} аккаунтам живого прокси не хватило — "
                         f"пополни пул (Прокси → обновить), иначе они не выйдут в сеть."),
                        level=("good" if not nopool else "warn"))
        except Exception as e:  # noqa: BLE001 — фоновый тик не должен ронять пульт
            print(f"[proxy heal scheduler] {e}")


def _proxy_scheduler() -> None:
    """Фоновый планировщик: периодически обновляет пул прокси, если включено."""
    import os
    import subprocess
    import sys
    import time
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"   # иначе дочерний процесс падает на любом эмодзи/→ в print()
    while True:
        try:
            with database.get_conn() as conn:
                auto = database.get_setting(conn, "proxy_auto", "off")
                interval_min = int(database.get_setting(conn, "proxy_interval_min", "360"))
                last = database.get_setting(conn, "proxy_last_run_ts", "0")
            if auto == "on" and (time.time() - float(last or 0)) >= interval_min * 60:
                with database.get_conn() as conn:
                    database.set_setting(conn, "proxy_last_run_ts", str(time.time()))
                    database.set_setting(conn, "proxy_last_run", __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M"))
                res = subprocess.run([sys.executable, "-m", "channels.proxy_pool", "--refresh"],
                                     cwd=str(BASE_DIR.parent), timeout=600, env=env,
                                     capture_output=True, text=True, encoding="utf-8", errors="replace")
                _log_run("proxy_scheduler", res)
                # после обновления — подлечить прокси прогреваемых аккаунтов
                try:
                    subprocess.run([sys.executable, "-m", "channels.proxy_pool", "--heal"],
                                   cwd=str(BASE_DIR.parent), timeout=600, env=env,
                                   capture_output=True, text=True, encoding="utf-8", errors="replace")
                except Exception:  # noqa: BLE001
                    pass
        except Exception as e:  # noqa: BLE001
            print(f"[proxy scheduler] {e}")
        # --- авто-прогрев (одна ступень по расписанию) ---
        try:
            with database.get_conn() as conn:
                wauto = database.get_setting(conn, "warm_auto", "off")
                wint = int(database.get_setting(conn, "warm_interval_min", "1440"))
                wlast = database.get_setting(conn, "warm_last_run_ts", "0")
            if wauto == "on" and (time.time() - float(wlast or 0)) >= wint * 60:
                with database.get_conn() as conn:
                    database.set_setting(conn, "warm_last_run_ts", str(time.time()))
                    database.set_setting(conn, "warm_last_run", __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M"))
                res = subprocess.run([sys.executable, "-m", "channels.warmup", "--run"],
                                     cwd=str(BASE_DIR.parent), timeout=1800, env=env,
                                     capture_output=True, text=True, encoding="utf-8", errors="replace")
                _log_run("warmup_scheduler", res)
        except Exception as e:  # noqa: BLE001
            print(f"[warmup scheduler] {e}")
        # --- поддерживающий прогрев БОЕВЫХ номеров ---
        # Обычный прогрев доводит номер до 14-й стадии и забывает о нём: живость
        # обрывается ровно в день выхода в бой, дальше номер только пишет незнакомцам.
        # Telegram видит резкую смену поведения там, где риск максимален — так по
        # кампании 9407 все 13 боевых словили PeerFlood за двое суток. Поддержка
        # держит боевых «людьми»: чтение ленты, лайки и живые диалоги между своими.
        # Расписание своё: раз в сутки берётся лишь часть номеров (очередь по давности).
        try:
            with database.get_conn() as conn:
                uauto = database.get_setting(conn, "upkeep_auto", "on")
                # Раз в сутки — мало. За один прогон аккаунт берёт одну группу, а
                # дневная квота 1-2 (group_research._daily_budget), и вторая половина
                # просто не выбиралась. Плюс живость боевых при суточном шаге ложилась
                # одним всплеском вместо ровного фона. Каждые 6 часов: квота
                # выбирается, а темп вступлений по-прежнему держит сам group_research.
                uint = int(database.get_setting(conn, "upkeep_interval_min", "360"))
                ulast = database.get_setting(conn, "upkeep_last_run_ts", "0")
            if uauto == "on" and (time.time() - float(ulast or 0)) >= uint * 60:
                with database.get_conn() as conn:
                    database.set_setting(conn, "upkeep_last_run_ts", str(time.time()))
                    database.set_setting(conn, "upkeep_last_run",
                                         __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M"))
                res = subprocess.run([sys.executable, "-m", "channels.warmup", "--upkeep"],
                                     cwd=str(BASE_DIR.parent), timeout=3600, env=env,
                                     capture_output=True, text=True, encoding="utf-8", errors="replace")
                _log_run("upkeep_scheduler", res)
        except Exception as e:  # noqa: BLE001
            print(f"[upkeep scheduler] {e}")
        # --- автозащита новых аккаунтов: 2FA + запасная сессия ---
        # Ручная защита не работает как процесс: аккаунты покупаются пачками, а «зайти и
        # нажать» после каждой покупки никто не будет — в итоге 10 боевых номеров жили
        # вообще без страховки, и 8 уже потеряны навсегда. Поэтому защита должна
        # догонять аккаунт сама, без участия оператора.
        #
        # Оба модуля идемпотентны и сами выбирают, кому ещё не поставлено: account_protect
        # пропускает тех, у кого 2FA уже наша, session_spare — тех, у кого запаска есть.
        # Денег это не тратит: --country не передаём, значит смена номера (hero-sms) не
        # запускается, только бесплатный слой 2FA.
        #
        # Порядок важен: сначала 2FA, потом запаска. QR-подтверждение новой сессии при
        # включённой 2FA требует пароль, и он должен быть уже наш и записан в БД.
        try:
            with database.get_conn() as conn:
                pauto = database.get_setting(conn, "protect_auto", "off")
                pint = int(database.get_setting(conn, "protect_interval_min", "60"))
                plast = database.get_setting(conn, "protect_last_run_ts", "0")
            if pauto == "on" and (time.time() - float(plast or 0)) >= pint * 60:
                with database.get_conn() as conn:
                    database.set_setting(conn, "protect_last_run_ts", str(time.time()))
                    database.set_setting(conn, "protect_last_run",
                                         __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M"))
                for mod, tmo in (("channels.account_protect", 900), ("channels.session_spare", 1800)):
                    res = subprocess.run([sys.executable, "-m", mod],
                                         cwd=str(BASE_DIR.parent), timeout=tmo, env=env,
                                         capture_output=True, text=True, encoding="utf-8", errors="replace")
                    _log_run("protect_scheduler", res)
        except Exception as e:  # noqa: BLE001
            print(f"[protect scheduler] {e}")
        # --- авто-прослушка чатов по ключам (niches) ---
        try:
            with database.get_conn() as conn:
                kauto = database.get_setting(conn, "kw_auto", "off")
                kint = int(database.get_setting(conn, "kw_interval_min", "60"))
                klast = database.get_setting(conn, "kw_last_run_ts", "0")
            if kauto == "on" and (time.time() - float(klast or 0)) >= kint * 60:
                with database.get_conn() as conn:
                    database.set_setting(conn, "kw_last_run_ts", str(time.time()))
                    database.set_setting(conn, "kw_last_run", __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M"))
                # «--listen» у chat_keywords нет и не было: argparse молча падал с кодом 2,
                # и авто-прослушка по расписанию не отрабатывала ни разу — только копила
                # строки «код выхода 2» в kw_scheduler.log. Догоняющий проход = --limit.
                res = subprocess.run([sys.executable, "-m", "channels.chat_keywords", "--limit", "300"],
                                     cwd=str(BASE_DIR.parent), timeout=600, env=env,
                                     capture_output=True, text=True, encoding="utf-8", errors="replace")
                _log_run("kw_scheduler", res)
        except Exception as e:  # noqa: BLE001
            print(f"[kw scheduler] {e}")
        # --- дозаполнение tg_chat_id у чатов каталога (backfill) ---
        # 1637 чатов из 2477 без tg_chat_id — из-за этого рвётся связка «в каком чате
        # найден человек» в досье. Чинится одним модулем, но резолвить их разом нельзя:
        # 16.07 на ~280 резолвах подряд прилетел FloodWait на 22.8 часа. Поэтому не
        # «запустить и ждать», а капать порциями: за сутки очередь уходит сама, а
        # профиль нагрузки остаётся человеческим. Порции и паузу решает backfill —
        # у него есть пул аккаунтов, лимит на номер и отсечка по ступени прогрева.
        try:
            with database.get_conn() as conn:
                bauto = database.get_setting(conn, "backfill_auto", "off")
                bint = int(database.get_setting(conn, "backfill_interval_min", "360"))
                blast = database.get_setting(conn, "backfill_last_run_ts", "0")
                blimit = int(database.get_setting(conn, "backfill_limit", "100"))
            if bauto == "on" and (time.time() - float(blast or 0)) >= bint * 60:
                with database.get_conn() as conn:
                    database.set_setting(conn, "backfill_last_run_ts", str(time.time()))
                    database.set_setting(conn, "backfill_last_run",
                                         __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M"))
                res = subprocess.run([sys.executable, "-m", "channels.backfill", "--chats",
                                      "--limit", str(max(10, min(blimit, 500)))],
                                     cwd=str(BASE_DIR.parent), timeout=1800, env=env,
                                     capture_output=True, text=True, encoding="utf-8", errors="replace")
                _log_run("backfill_scheduler", res)
        except Exception as e:  # noqa: BLE001
            print(f"[backfill scheduler] {e}")
        # --- фоновый пробив номеров в Telegram (has_tg) ---
        # Пока номер не пробит, рассылка резолвит его ПРЯМО в момент отправки
        # (ImportContacts) — самый заметный для Telegram спам-сигнал. Отсюда правило
        # «сначала пробей, потом шли», но вручную это делать никто не будет: в
        # кампании 180 номеров и 0 пробитых. Пусть капает само — phone_resolve уже
        # умеет главное: 25 номеров на аккаунт в сутки, удаление контакта сразу после
        # пробива и уход аккаунта с дистанции при FloodWait.
        try:
            with database.get_conn() as conn:
                tauto = database.get_setting(conn, "tgcheck_auto", "off")
                tint = int(database.get_setting(conn, "tgcheck_interval_min", "720"))
                tlast = database.get_setting(conn, "tgcheck_last_run_ts", "0")
                tper = int(database.get_setting(conn, "tgcheck_per", "25"))
            if tauto == "on" and (time.time() - float(tlast or 0)) >= tint * 60:
                with database.get_conn() as conn:
                    database.set_setting(conn, "tgcheck_last_run_ts", str(time.time()))
                    database.set_setting(conn, "tgcheck_last_run",
                                         __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M"))
                res = subprocess.run([sys.executable, "-m", "channels.phone_resolve",
                                      "--per", str(max(1, min(tper, 50)))],
                                     cwd=str(BASE_DIR.parent), timeout=3600, env=env,
                                     capture_output=True, text=True, encoding="utf-8", errors="replace")
                _log_run("tgcheck_scheduler", res)
                # Сразу следом — обогащение из Telegram по тем, кого только что нашли.
                # Логика цепочки: пробив даёт tg_user_id и bio, и ровно в этот момент
                # появляется, что читать. Отдельным расписанием это делать незачем —
                # без свежепробитых людей обогащать всё равно некого.
                # Обогащение тратит модель диалогов (дорогую) — по умолчанию только по
                # кнопке «Обогатить сейчас» на странице «Парсер» (решение 03.12.2026).
                with database.get_conn() as conn:
                    enrich_on = database.get_setting(conn, "tgenrich_auto", "off") == "on"
                if enrich_on:
                    res2 = subprocess.run([sys.executable, "-m", "channels.enrich_tg",
                                           "--limit", "50"],
                                          cwd=str(BASE_DIR.parent), timeout=3600, env=env,
                                          capture_output=True, text=True, encoding="utf-8",
                                          errors="replace")
                    _log_run("tgenrich_scheduler", res2)
        except Exception as e:  # noqa: BLE001
            print(f"[tgcheck scheduler] {e}")
        # --- обогащение досье из Telegram (bio + личный канал) ---
        # Цепочка «после пробива» выше покрывает только найденных по ТЕЛЕФОНУ, и то
        # если пробив включён. Импорт из Telegram по нику (парсинг чатов/каналов) в неё
        # не попадал никогда: на 02.10.2026 из 1030 человек очереди ГГКрыма профиль
        # открывали у 156. Людей с ником enrich_tg читает с публичных страниц t.me, без
        # наших аккаунтов, поэтому капаем порциями постоянно: досье должно быть готово
        # до первого сообщения, а агент опирается на него в разговоре.
        try:
            with database.get_conn() as conn:
                # По умолчанию ВЫКЛ: каждый человек — вызов модели диалогов, а цикл
                # каждые 30 минут жёг токены без участия Василия. Включается галочкой
                # на странице «Парсер» → «Досье из Telegram» (решение 03.12.2026).
                eauto = database.get_setting(conn, "tgenrich_auto", "off")
                eint = int(database.get_setting(conn, "tgenrich_interval_min", "30"))
                elast = database.get_setting(conn, "tgenrich_last_run_ts", "0")
                elimit = int(database.get_setting(conn, "tgenrich_limit", "40"))
            if eauto == "on" and (time.time() - float(elast or 0)) >= eint * 60:
                with database.get_conn() as conn:
                    database.set_setting(conn, "tgenrich_last_run_ts", str(time.time()))
                res = subprocess.run([sys.executable, "-m", "channels.enrich_tg", "--web-only",
                                      "--limit", str(max(5, min(elimit, 200)))],
                                     cwd=str(BASE_DIR.parent), timeout=3600, env=env,
                                     capture_output=True, text=True, encoding="utf-8",
                                     errors="replace")
                _log_run("tgenrich_scheduler", res)
        except Exception as e:  # noqa: BLE001
            print(f"[tgenrich scheduler] {e}")
        # --- расписания парсинга (страница «Парсер» → «⏱ Постоянные задачи») ---
        # Несколько независимых задач, каждая со своим интервалом — не общий тумблер,
        # а таблица parse_schedules: заводится/чистится оператором, планировщик только
        # проверяет срок и гоняет _run_one_schedule. Один заход — одна задача за круг,
        # чтобы Telegram не увидел с разных «целей» пачку запросов от одних аккаунтов
        # одновременно.
        try:
            with database.get_conn() as conn:
                due = conn.execute(
                    "SELECT * FROM parse_schedules WHERE enabled=1 "
                    "AND (last_run_ts IS NULL OR ? - last_run_ts >= interval_min * 60) "
                    "ORDER BY COALESCE(last_run_ts, 0) LIMIT 1", (time.time(),)
                ).fetchone()
            if due:
                _run_one_schedule(dict(due))
        except Exception as e:  # noqa: BLE001
            print(f"[parse scheduler] {e}")
        time.sleep(60)


def _startup_account_report() -> None:
    """При старте сервера (в т.ч. после включения ПК): пересчитать готовность аккаунтов
    к прогреву БЫСТРО — по флагам из БД, без сетевых пингов — и, если есть проблемные
    (в статусе 'прогрев', но гейт warming_accounts их не пропустит), положить сводку в
    колокольчик. Так Василий сразу видит «раздай прокси / перелогинь», а не гадает,
    почему часть аккаунтов не греется. Дедуп: одинаковую сводку в течение 15 минут не
    дублируем — иначе рестарты сервера засыпали бы ленту."""
    import time
    try:
        with database.get_conn() as conn:
            rows = conn.execute(
                "SELECT tg_session, proxy, proxy_alive, protected, session_state, session_alive "
                "FROM accounts WHERE status='warming'").fetchall()
            no_sess = no_proxy = dead_proxy = dead_sess = ready = 0
            for r in rows:
                if not (r["tg_session"] or "").strip():
                    no_sess += 1; continue
                if r["protected"]:
                    continue                        # родной — прогрев его не трогает, не проблема
                if not (r["proxy"] or "").strip():
                    no_proxy += 1; continue
                if r["proxy_alive"] == 0:
                    dead_proxy += 1; continue
                if r["session_state"] == "revoked" or r["session_alive"] == 0:
                    dead_sess += 1; continue        # gate пустит (tg_session есть), но прогрев не пройдёт
                ready += 1
            problems = no_proxy + dead_proxy + no_sess + dead_sess
            sig = f"{ready}|{no_proxy}|{dead_proxy}|{no_sess}|{dead_sess}"
            prev_sig = database.get_setting(conn, "startup_report_sig", "")
            prev_ts = float(database.get_setting(conn, "startup_report_ts", "0") or 0)
            warm_auto = database.get_setting(conn, "warm_auto", "off")
            fresh = (time.time() - prev_ts) > 900   # 15 минут
            if problems and (sig != prev_sig or fresh):
                parts = []
                if no_proxy:   parts.append(f"без прокси: {no_proxy}")
                if dead_proxy: parts.append(f"прокси мёртв: {dead_proxy}")
                if dead_sess:  parts.append(f"сессия слетела: {dead_sess}")
                if no_sess:    parts.append(f"нет сессии: {no_sess}")
                if warm_auto != "on":
                    parts.append("⚠ автопрогрев ВЫКЛ")
                database.add_event(
                    conn, "warm_check",
                    f"На прогрев готовы {ready}, с проблемами {problems}",
                    "; ".join(parts) + ". Раздай прокси / перелогинь — эти аккаунты не греются.",
                    level="warn")
            database.set_setting(conn, "startup_report_sig", sig)
            database.set_setting(conn, "startup_report_ts", str(time.time()))
            print(f"[startup] прогрев готовы={ready} проблемные={problems} ({sig}) warm_auto={warm_auto}")
    except Exception as e:  # noqa: BLE001
        print(f"[startup report] {e}")


def _opener_queue_scheduler() -> None:
    """Фоновый тик очереди опенера: каждую минуту досылает следующие строки опенера
    тем, кто ещё не ответил (см. channels/opener_queue). Без этого тика вторая и
    последующие строки многострочного первого сообщения кладутся в очередь, но
    никогда не отправляются — уходит только первая строка."""
    import os
    import subprocess
    import sys
    import time
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    while True:
        time.sleep(60)
        try:
            # быстрая проверка: есть ли вообще что слать (чтобы не плодить процессы впустую)
            with database.get_conn() as conn:
                due = conn.execute(
                    "SELECT COUNT(*) c FROM opener_queue WHERE next_at <= datetime('now')"
                ).fetchone()["c"]
            if not due:
                continue
            res = subprocess.run([sys.executable, "-m", "channels.opener_queue", "--tick"],
                                 cwd=str(BASE_DIR.parent), timeout=600, env=env,
                                 capture_output=True, text=True, encoding="utf-8", errors="replace")
            _log_run("opener_queue", res)
        except Exception as e:  # noqa: BLE001
            print(f"[opener_queue scheduler] {e}")


@app.get("/api/agent/why_silent")
def agent_why_silent() -> JSONResponse:
    """«Клиент ответил, а агент молчит» — назвать причину одним запросом.

    Причин ровно пять, и живут они в пяти разных местах: тумблер авто-ответа, сам
    слушатель, статус аккаунта, «родной» флаг и деньги на API. Оператор искать их по
    закоулкам не станет — он видит только тишину в переписке и считает, что сломался
    агент. Здесь собираем всё вместе и сразу говорим, что нажать."""
    database.init_db()
    problems: list[dict] = []
    ok: list[str] = []
    with database.get_conn() as conn:
        auto = database.get_setting(conn, "tg_auto_reply", "on")
        listen_on = database.get_setting(conn, "listener_enabled", "on") != "off"
        # аккаунты, которые РЕАЛЬНО писали людям за последние сутки
        senders = [dict(r) for r in conn.execute(
            "SELECT DISTINCT a.id, a.label, a.phone, a.status, COALESCE(a.protected,0) protected, "
            "  (a.tg_session IS NOT NULL AND a.tg_session <> '') AS has_session "
            "FROM messages m JOIN accounts a ON a.id = m.account_id "
            "WHERE m.direction='out' AND m.ts >= datetime('now','-1 day')"
        ).fetchall()]
        mute = [dict(r) for r in conn.execute(
            "SELECT title, text, ts FROM events WHERE type IN ('agent_error','ban') "
            "AND ts >= datetime('now','-1 day') ORDER BY id DESC LIMIT 5"
        ).fetchall()]
    if auto != "on":
        problems.append({"что": "Выключен тумблер «авто-ответ ИИ»",
                         "делать": "Аккаунты → включить авто-ответ. Пока выключен, агент не отвечает никому."})
    else:
        ok.append("авто-ответ включён")
    if not listen_on:
        problems.append({"что": "Слушатель входящих выключен",
                         "делать": "Аккаунты → включить слушатель, иначе ответы клиентов никто не читает."})
    try:
        from channels import listener
        listening = set(listener.STATUS.get("accounts", {}).keys())
        if not listening:
            problems.append({"что": "Слушатель не подключил ни одного аккаунта",
                             "делать": "Проверь сессии и прокси в «Аккаунтах» (🔌 Подключить)."})
        else:
            ok.append(f"слушает аккаунтов: {len(listening)}")
    except Exception:  # noqa: BLE001
        listening = set()
        problems.append({"что": "Слушатель не запущен",
                         "делать": "Перезапусти пульт кнопкой «⬇ Обновить» — слушатель поднимается вместе с ним."})
    for s in senders:
        who = s["label"] or s["phone"] or f"#{s['id']}"
        if s["protected"]:
            problems.append({"что": f"«{who}» пишет людям, но помечен «родной» — слушатель такие не подключает",
                             "делать": f"Сними отметку «родной» с «{who}» в «Аккаунтах» — иначе ответы на его письма пропадают."})
        elif listening and s["id"] not in listening:
            problems.append({"что": f"«{who}» писал клиентам, но сейчас не слушается",
                             "делать": f"Переподключи «{who}» (🔌 Подключить): сессия или прокси отвалились."})
    from agent import llm
    if not llm.available(config.agent_model()):
        problems.append({"что": f"Нет ключа под модель «{config.agent_model()}»",
                         "делать": "Заполни ключ в .env на сервере — без него агент не может ответить."})
    # ДЕНЬГИ НА API. Ключ на месте и модель выбрана, но Anthropic отказывает на входе:
    # «credit balance is too low». Снаружи это выглядит как поломка агента — слушатель
    # исправно ловит входящие, пишет их в «Диалоги», и там же всё замирает. Раньше
    # причина лежала только в recent_errors одной строкой среди прочих, и «ok: true»
    # выше уверенно говорило, что всё в порядке. Теперь это ПРОБЛЕМА №1 с прямым
    # указанием, что делать: кодом она не лечится, нужен платёж.
    # Считается только отказ ТОЙ модели, что работает сейчас. Иначе вчерашний отказ
    # Anthropic сутки висел бы главной проблемой уже после перехода на DeepSeek —
    # и оператор чинил бы то, что его больше не касается.
    cur_model = config.agent_model()
    with database.get_conn() as conn:
        broke = conn.execute(
            "SELECT ts FROM events WHERE type='agent_error' "
            "AND (text LIKE '%кредит%' OR text LIKE '%credit%' OR title LIKE '%кредит%') "
            "AND ts >= datetime('now','-1 day') "
            # Отказ, случившийся ДО последнего переключения модели, уже не актуален.
            "AND ts > COALESCE((SELECT value FROM app_settings "
            "                   WHERE key='agent_model_switched_ts'), '') "
            "ORDER BY id DESC LIMIT 1").fetchone()
    if broke and llm.is_anthropic(cur_model):
        problems.insert(0, {
            "что": f"Кончились деньги на API Anthropic (последний отказ: {broke['ts']} UTC) — "
                   f"агент физически не может сгенерировать ответ",
            "делать": "console.anthropic.com → Plans & Billing → пополнить баланс. "
                      "Это НЕ подписка Claude Pro — у AXIOM отдельный API-ключ, "
                      "оплачивается отдельно. Входящие в это время не теряются: они "
                      "сохраняются в «Диалоги», и после пополнения догон ответит сам.",
        })
    # Сколько ключей в пуле: с одним ключом переключаться при исчерпании кредитов
    # некуда (agent/llm.py call() — ротация работает только при двух и более).
    n_keys = len(llm.keys())
    if not llm.is_anthropic(cur_model):
        # Диалоги ведёт чужой провайдер (DeepSeek/Gemini) — пул ключей Anthropic на
        # них не влияет вовсе. Говорим, кто сейчас отвечает: иначе оператор ищет
        # причину молчания в балансе Anthropic, к которому ответы уже не ходят.
        ok.append(f"диалоги ведёт «{cur_model}» — баланс Anthropic на них не влияет")
    elif n_keys > 1:
        ok.append(f"ключей Anthropic в пуле: {n_keys} (при исчерпании переключится сам)")
    elif n_keys == 1 and broke:
        problems.append({
            "что": "Ключ Anthropic всего один — при исчерпании кредитов переключаться не на что",
            "делать": "Можно держать запасной: ANTHROPIC_API_KEYS=sk-ant-...,sk-ant-... "
                      "в .env на сервере. Тогда при отказе по деньгам агент сам уйдёт "
                      "на второй ключ и диалоги не встанут.",
        })
    return JSONResponse({"ok": not problems, "problems": problems, "fine": ok,
                         "keys": n_keys, "recent_errors": mute})


def _meetings_scheduler() -> None:
    """Напоминания о встрече, дожим молчунов, «не дошёл», сторож молчания — раз в 15 мин.

    Ядро (scheduler.collect_due) считало это давно, но ОТПРАВЛЯЛ результат только
    channels/telegram.run_loop(), который поднимается лишь при ручном запуске из
    консоли. На сервере крутится один web.app — значит напоминания о созвонах и дожим
    не работали ВООБЩЕ: сделка назначена, а человеку за час до встречи никто не пишет
    и ссылку не присылает.

    Свой Telethon-клиент здесь заводить нельзя (одна сессия в двух местах = сгоревший
    аккаунт), поэтому шлём через соединения слушателя — см. listener.send_via_listener.
    Аккаунт берём тот, что вёл переписку с этим контактом.

    check_stuck_replies — отдельным вызовом, не через scheduler.tick(): tick() тут не
    подходит целиком, у него своя, более простая send-петля без учёта account_id, а
    сторож ничего не шлёт контакту вообще, только тревогу в колокольчик."""
    import time
    while True:
        time.sleep(900)
        try:
            from channels import antiban, listener
            from scheduler import (apply as sched_apply, check_campaigns_stalled,
                                   check_listener_down, check_stuck_replies, collect_due)
            # Сторож слушателя — ДО проверки рабочих часов и до всего остального.
            # Выключенный слушатель ломает не отправку, а приём: входящие не попадают
            # никуда. Ночью это так же верно, как днём, и ждать утра нельзя — иначе
            # выключенный вечером слушатель обнаружится только через 12 часов (26.08
            # он молчал 3.5 часа, и никто не узнал). Тревога в колокольчик человеку
            # ничего не шлёт, поэтому ночное правило «живым людям не пишем» её не
            # касается.
            alarms: list = []
            with database.get_conn() as conn:
                enabled = database.get_setting(conn, "listener_enabled", "on") != "off"
                listening = sum(1 for v in listener.STATUS.get("accounts", {}).values()
                                if v.get("ok"))
                if check_listener_down(conn, listening, enabled, alarms=alarms):
                    print(f"[сторож] слушатель молчит: enabled={enabled} listening={listening}")
            # Сторожа «не отвечено вовремя» и «кампания встала» — ЗДЕСЬ, до ночного
            # выхода ниже: раньше check_stuck_replies стоял после `continue` для ночи и
            # ночью не запускался вообще. Сами они ничего не шлют контактам (только
            # тревога в колокольчик и в личку владельцу), поэтому ночное правило
            # «живым людям не пишем» их не касается; внутри check_stuck_replies и так
            # стоит свой гейт рабочих часов, а check_campaigns_stalled смотрит окно
            # каждой кампании отдельно.
            with database.get_conn() as conn:
                stuck = check_stuck_replies(conn, alarms=alarms)
                if stuck:
                    print(f"[сторож] новых тревог «не отвечено вовремя»: {stuck}")
                stalled = check_campaigns_stalled(conn, alarms=alarms)
                if stalled:
                    print(f"[сторож] кампаний встало: {stalled}")
            # Личка — ТОЛЬКО после закрытия conn: notify пишет флаг «уже сообщили»
            # своим соединением, и внутри открытой записи это «database is locked».
            for key, title, body, contact_id, campaign_id in alarms:
                try:
                    from channels import notify
                    notify.notify_critical_sync(key, title, body,
                                                campaign_id=campaign_id,
                                                contact_id=contact_id)
                except Exception as e:  # noqa: BLE001 — тревога не роняет тик
                    print(f"[сторож] личка не ушла ({key}): {e}")
            # Дожим по задачам рабочего стола («▶ Старт»): 6 ч → сутки, Telegram и WhatsApp.
            # Рабочие часы проверяет сам (по поясу человека), поэтому стоит до ночного выхода.
            try:
                from web import desk_tasks
                n = desk_tasks.nudge_tick()
                if n:
                    print(f"[sched] дожимов по задачам рабочего стола: {n}")
            except Exception as e:  # noqa: BLE001 — дожим не роняет тик
                print(f"[sched] дожим рабочего стола упал: {e}")
            # НОЧЬЮ живым людям не пишем — но СВОИ тест-номера это правило не касается:
            # проверять сценарий приходится тогда, когда до него дошли руки, и «приходи
            # в рабочее окно» здесь просто мешает. Риска нет: тестовый контакт — свой же
            # номер, ни спама, ни потерянного лида. Тот же принцип уже действует в
            # listener._handle_private (is_test/protected отвечают круглосуточно) и в
            # campaign_send (гейт часов стоит под `not test`), так что дожим был
            # единственным местом, где тест всё ещё ждал утра.
            night = not antiban.within_work_hours()
            with database.get_conn() as conn:
                actions = collect_due(conn)
                if night:
                    test_ids = {r["id"] for r in conn.execute(
                        "SELECT id FROM contacts WHERE COALESCE(is_test,0)=1").fetchall()}
                    actions = [a for a in actions if a.contact_id in test_ids]
                    if not actions:
                        continue              # ночь и тестовых дел нет — ждём утра
                    print(f"[sched] ночь: веду только тест-контакты ({len(actions)})")
            # Потолок дожимов на ОДИН тик и на аккаунт. Без него накопившаяся очередь
            # (после простоя планировщика её было 22) уходит одной пачкой за секунды с
            # двух-трёх аккаунтов — ровно тот почерк, по которому Telegram узнаёт
            # рассылку. Напоминания о созвоне и «не дошёл» под лимит НЕ попадают: их
            # единицы, они привязаны к конкретному времени и ждать не могут.
            FOLLOWUP_PER_TICK = 3             # тик раз в 15 минут → до ~12 дожимов в час
            sent_by_acc: dict = {}
            failed: list[str] = []            # что не ушло на этом тике — сводкой в колокольчик
            for a in actions:
                if not a.tg_user_id:
                    continue
                if a.kind == "knock_nudge":
                    # Номер, который стучался, известен из campaign_contacts (см. collect_due).
                    row = {"account_id": a.account_id}
                else:
                    with database.get_conn() as conn:
                        row = conn.execute(
                            "SELECT account_id FROM messages WHERE contact_id=? AND direction='out' "
                            "AND account_id IS NOT NULL ORDER BY id DESC LIMIT 1", (a.contact_id,)
                        ).fetchone()
                if not row:
                    continue                  # не знаем, с какого аккаунта вести диалог
                # ГЛАВНОЕ ПРАВИЛО, то же самое, что у авто-ответа (см. listener._should_reply):
                # напоминание/«не дошёл»/дожим уходят ТОЛЬКО тем, кому кампания реально писала
                # ЭТИМ аккаунтом (campaign_contacts). Раньше это правило стояло только на
                # ответах на входящие — а сама эта сторожевая петля продолжала слать
                # напоминания и «не дошёл» кому угодно с deals/активным диалогом, включая
                # личных знакомых, с которыми говорил владелец лично, а не рассылка (см.
                # Роман Галанкин, инцидент 08.2026 — бот прислал «не получилось созвониться»
                # ЛИЧНОМУ знакомому спустя дни после того, как переписка вообще была не из
                # кампании). Deal тут мог создаться просто из-за детекта «договорились»
                # в личном разговоре — рассылки не было ни разу.
                with database.get_conn() as conn:
                    in_campaign = conn.execute(
                        "SELECT 1 FROM campaign_contacts WHERE contact_id=? AND account_id=? LIMIT 1",
                        (a.contact_id, row["account_id"])).fetchone()
                if not in_campaign:
                    continue                  # не рассылка — не наш собеседник, молчим
                if a.kind == "followup":
                    # ЗАЩИТА ОТ ЗАДВОЕНИЯ. collect_due считает шаг дожима по хвосту
                    # исходящих (_trailing_out_streak), а отметка о нём появляется
                    # только ПОСЛЕ подтверждённой отправки. Между сбором и записью
                    # проходят секунды-минуты (очередь, подключение слушателя), и
                    # следующий тик успевает собрать тот же самый дожим заново:
                    # 23.09 контакт #295 получил один и тот же текст дважды, в 7:30
                    # и 7:45. Смотрим на факт — если наше исходящее этому контакту
                    # ушло меньше часа назад, дожим уже сделан, второй не нужен.
                    with database.get_conn() as conn:
                        just_sent = conn.execute(
                            "SELECT 1 FROM messages WHERE contact_id=? AND direction='out' "
                            "AND ts >= datetime('now','-1 hour') LIMIT 1", (a.contact_id,)
                        ).fetchone()
                    if just_sent:
                        continue
                    acc = row["account_id"]
                    if sent_by_acc.get(acc, 0) >= FOLLOWUP_PER_TICK:
                        continue              # остальное догоним следующими тиками
                    sent_by_acc[acc] = sent_by_acc.get(acc, 0) + 1
                if a.kind == "knock_nudge":
                    acc = row["account_id"]
                    if sent_by_acc.get(acc, 0) >= FOLLOWUP_PER_TICK:
                        continue
                    sent_by_acc[acc] = sent_by_acc.get(acc, 0) + 1
                parts =[p for p in a.text.split("\n\n") if p.strip()] or [a.text]
                # ЗАБИРАЕМ id отправленных сообщений, а не просто «получилось/нет».
                # Раньше результат send_via_listener выбрасывался, а sched_apply писал
                # в messages tg_msg_ids=action.tg_msg_ids — поле, которое НИКТО никогда
                # не заполнял, то есть всегда None. Итог 09.09.2026: три дожима с
                # мёртвой сессии Василий610 легли в базу как отправленные (acc=None,
                # tg_msg_id=None), пульт показывал их в переписке, отчёт считал в
                # «отправлено», а собеседники не получили ничего. Наличие id от
                # Telegram — единственное доказательство доставки.
                sent_ids = listener.send_via_listener(row["account_id"], int(a.tg_user_id), parts)
                if not sent_ids:
                    # Отказ копим, а не логируем поштучно: причина у всех одна (нет
                    # подключения слушателя), и 340 одинаковых строк в systemd — это
                    # ровно то, что 26.08 никто не увидел. Сводка уходит ниже.
                    failed.append(f"{a.kind}→{a.name or a.contact_id}")
                    continue                  # не ушло — пробуем на следующем тике
                a.tg_msg_ids = sent_ids
                a.account_id = row["account_id"]
                with database.get_conn() as conn:
                    sched_apply(conn, a)
                    database.add_event(
                        conn, "scheduler", f"⏰ {a.kind}: {a.name or a.contact_id}",
                        a.text[:200], level="good", contact_id=a.contact_id,
                        account_id=row["account_id"])
                print(f"[sched] {a.kind} -> contact {a.contact_id}")
            # Не ушло ничего из запланированного — это видно только здесь. Отдельный
            # сторож (check_listener_down) ловит саму причину, но он молчит первые
            # LISTENER_DOWN_MIN минут; эта сводка показывает ЦЕНУ простоя — сколько
            # именно дожимов и напоминаний не доехало до людей.
            if failed:
                with database.get_conn() as conn:
                    # Не чаще раза в час: причина держится часами, а тревога каждые
                    # 15 минут превращает ленту в шум и отучает в неё смотреть.
                    recent = conn.execute(
                        "SELECT 1 FROM events WHERE type='sched_undelivered' "
                        "AND ts >= datetime('now','-1 hour') LIMIT 1").fetchone()
                    if not recent:
                        database.add_event(
                            conn, "sched_undelivered",
                            f"📵 Не отправлено по расписанию: {len(failed)}",
                            "Не ушли (слушатель не смог отправить — аккаунт не подключён или "
                            "Telegram отказал; точная причина в data/logs/listener.log, строки [sched]): "
                            + ", ".join(failed[:10])
                            + (f" и ещё {len(failed) - 10}" if len(failed) > 10 else "")
                            + ". Попробую снова на следующем тике; если слушатель "
                              "выключен — включи его, иначе дожим стоит.", level="warn")
        except Exception as e:  # noqa: BLE001 — фоновый тик не должен ронять пульт
            print(f"[meetings scheduler] {e}")


def _night_reply_scheduler() -> None:
    """Утренняя досылка ответов тем, кто написал ночью.

    Ночью агент молчит намеренно (09:00–21:30 МСК, см. channels/listener): ответ в три
    часа ночи — это и потерянный лид, и сигнал автоматики для Telegram. Но без этого
    тика такой человек остался бы без ответа НАВСЕГДА: событие Telegram давно ушло,
    переспрашивать он не обязан. Раз в 10 минут проверяем, наступило ли рабочее время,
    и отвечаем накопившимся.
    """
    import os
    import subprocess
    import sys
    import time
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    while True:
        time.sleep(600)
        try:
            # Окно рабочих часов проверяет САМ проход (telegram.catchup_reply_pass):
            # вне окна он догоняет только свои тест-номера, живых людей ночью не
            # трогает. Раньше тик отсекал всё здесь и до этой развилки не доходил —
            # 10.09.2026 тестовый прогон в 21:51 МСК остался без ответа вообще.
            res = subprocess.run([sys.executable, "-m", "channels.telegram", "--night-replies"],
                                 cwd=str(BASE_DIR.parent), timeout=900, env=env,
                                 capture_output=True, text=True, encoding="utf-8",
                                 errors="replace")
            if (res.stdout or "").strip():
                _log_run("night_replies", res)
        except Exception as e:  # noqa: BLE001 — фоновый тик не должен ронять пульт
            print(f"[night replies] {e}")


def _daily_report_scheduler() -> None:
    """Утренняя сводка по кампаниям в личку (channels/notify.send_daily_report),
    раз в сутки в 09:00 МСК. Дата последней отправки в app_settings — иначе за 10
    минут окна 09:00-09:10 тик (раз в 10 мин) выстрелил бы дважды, а после рестарта
    пульта в этом окне — ещё раз."""
    import os
    import subprocess
    import sys
    import time
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    while True:
        time.sleep(600)
        try:
            from channels.antiban import msk_now
            now = msk_now()
            # Два окна: утро (план на день) и вечер (итог дня). Вечерний отчёт нужен
            # затем же, зачем утренний, но с другим вопросом: утром — «что делать»,
            # вечером — «сработало ли». Ключ даты у каждого свой, иначе один отчёт
            # съедал бы окно другого.
            if now.hour == 9 and now.minute < 10:
                slot, key = "утро", "daily_report_sent_date"
            elif now.hour == 21 and now.minute < 10:
                slot, key = "вечер", "evening_report_sent_date"
            else:
                continue
            today = now.strftime("%Y-%m-%d")
            with database.get_conn() as conn:
                last = database.get_setting(conn, key)
                if last == today:
                    continue
                database.set_setting(conn, key, today)
            print(f"[daily report] окно {slot} {today}")
            res = subprocess.run([sys.executable, "-m", "channels.notify", "--daily-report"],
                                 cwd=str(BASE_DIR.parent), timeout=300, env=env,
                                 capture_output=True, text=True, encoding="utf-8",
                                 errors="replace")
            _log_run("daily_report", res)
        except Exception as e:  # noqa: BLE001 — фоновый тик не должен ронять пульт
            print(f"[daily report scheduler] {e}")


def _session_check_scheduler() -> None:
    """Живость TG-сессий — сама, три раза в день: утро 08:00, обед 14:00, вечер 20:00 МСК.

    ЗАЧЕМ. Проверка была только ручной, и «Живость» в пульте показывала снимок
    недельной давности. В диалоге теста у всех подряд висело «сессия не проверялась
    1 дн.», то есть подсказка не помогала выбрать отправителя: сожжённый ключ
    выглядел ровно как рабочий, тест уходил в никуда, и виноватым казался текст.

    ОСТОРОЖНО (цена ошибки — аккаунт навсегда). session_check при выключенном
    слушателе пробует достучаться НАПРЯМУЮ, мимо прокси аккаунта. Если в этот момент
    сессию держит кто-то ещё, Telegram видит один ключ с двух IP и жжёт его — так
    13.08.2026 потеряно 8 купленных лотов. Поэтому:
      • идём под _listener_released() — слушатель гасится на время прохода и
        поднимается после (тем же механизмом, что и ручная кнопка);
      • НЕ запускаем, если прямо сейчас идёт заход рассылки: его процессы держат те
        же сессии, а про них _listener_released ничего не знает.

    Три окна вместо одного: сессии слетают не по расписанию (продавец вошёл по SMS,
    Telegram разлогинил), и утренний снимок к вечеру уже врёт.
    """
    import time
    WINDOWS = {8: "утро", 14: "обед", 20: "вечер"}
    while True:
        time.sleep(600)                       # тик раз в 10 мин, окно ловим по часу
        try:
            from channels.antiban import msk_now
            now = msk_now()
            slot = WINDOWS.get(now.hour)
            if not slot or now.minute >= 10:
                continue
            # Ключ на «дата+слот»: тик раз в 10 минут попадает в окно один раз, но
            # рестарт пульта внутри окна запустил бы проверку повторно.
            stamp = f"{now.strftime('%Y-%m-%d')}:{slot}"
            with database.get_conn() as conn:
                if database.get_setting(conn, "session_check_last_slot") == stamp:
                    continue
                n = conn.execute("SELECT COUNT(*) c FROM accounts "
                                 "WHERE tg_session IS NOT NULL AND tg_session<>''"
                                 ).fetchone()["c"]
            if not n:
                continue
            # Заход рассылки держит сессии своими процессами — проверка в этот момент
            # и есть та самая «вторая точка входа», за которую жжётся ключ. Окно не
            # теряем: метку не ставим, и следующий тик через 10 минут попробует снова.
            if any((config.BASE_DIR / "data" / "locks").glob("campaign_*.lock")):
                print("[session check] идёт заход рассылки — перенесу на следующий тик")
                continue
            with database.get_conn() as conn:
                database.set_setting(conn, "session_check_last_slot", stamp)
            print(f"[session check] окно {slot} {now:%Y-%m-%d %H:%M} МСК — проверяю {n} сессий")
            with _listener_released():
                res = _run_capture(["channels.session_check"], timeout=900)
            _log_run("session_check", res)
        except Exception as e:  # noqa: BLE001 — фоновый тик не должен ронять пульт
            print(f"[session check scheduler] {e}")


def _auto_send_plan(conn, camp) -> tuple[int, str]:
    """Сколько контактов взять ПРЯМО СЕЙЧАС по кампании с дневным объёмом.

    Возвращает (сколько_взять, почему). 0 — сейчас не шлём, причина для лога.

    ЗАЧЕМ ТАК. Оператор задаёт одно понятное число — «сколько новых контактов в
    день». Раньше объём складывался из трёх параметров (интервал × размер захода,
    сверху daily_limit), и ни один не означал «за сутки»: daily_limit, вопреки
    названию, резал каждый заход по отдельности. «Каждый час по 3» давало до 45
    сообщений в день при написанном лимите 3.

    Темп РАЗМАЗЫВАЕМ по рабочим часам, а не выпускаем пачкой на старте окна: 30
    сообщений подряд в 07:30 — это почерк рассылки, за который Telegram и наказывает.
    Остаток дня делим на оставшееся время и берём ровно столько, сколько «назрело» к
    текущему часу.
    """
    import datetime as _dt

    daily = int(camp["auto_daily"] or 0)
    if daily <= 0:
        return 0, "дневной объём не задан"

    # Уже отправленное за СУТКИ (UTC — в том же виде, что пишет campaign_contacts).
    # Стук тихого номера (knock_at, sent_at пустой) — тоже касание и тоже в счёт.
    sent_today = conn.execute(
        "SELECT COUNT(*) c FROM campaign_contacts WHERE campaign_id=? "
        "AND date(COALESCE(sent_at, knock_at))=date('now')", (camp["id"],)).fetchone()["c"]
    left_today = daily - sent_today
    if left_today <= 0:
        return 0, f"дневной объём выбран: {sent_today}/{daily}"

    # Сколько рабочего времени осталось. Часы кампании заданы в её поясе, поэтому
    # «сейчас» берём там же — иначе на границе суток план съезжает.
    # У людей кампании бывают свои пояса (contacts.work_tz, Казахстан): план идёт по
    # тому, где день продвинулся дальше всего, а кому сейчас рано — отсеет заход.
    def _now_in(tz):
        try:
            from zoneinfo import ZoneInfo
            return _dt.datetime.now(ZoneInfo(tz))
        except Exception:  # noqa: BLE001 — нет tzdata: считаем по МСК, как раньше
            return _dt.datetime.utcnow() + _dt.timedelta(hours=3)

    def _hm(raw, default):
        try:
            h, m = str(raw or default).split(":")
            return int(h) * 60 + int(m)
        except Exception:  # noqa: BLE001
            h, m = default.split(":")
            return int(h) * 60 + int(m)

    start = _hm(camp["work_hours_start"], "09:00")
    end = _hm(camp["work_hours_end"], "21:00")
    curs = []
    for z in database.campaign_tzs(conn, camp):
        now_local = _now_in(z or camp["work_hours_tz"] or "Europe/Moscow")
        curs.append(now_local.hour * 60 + now_local.minute)
    open_now = [c for c in curs if start <= c <= end]
    if not open_now:
        return 0, "вне рабочих часов"
    cur = max(open_now)

    # Доля окна, которая уже прошла → сколько сообщений «должно было» уйти к этому
    # моменту. Берём разницу с фактом: отстали — досылаем, идём по плану — ждём.
    window = max(1, end - start)
    passed = max(0, min(window, cur - start))
    due_by_now = int(daily * (passed / window)) + 1      # +1 — первый уходит сразу
    take = min(left_today, max(0, due_by_now - sent_today))
    if take <= 0:
        return 0, f"по плану пока хватит: {sent_today}/{daily}, окно пройдено на {passed * 100 // window}%"
    # За раз — ОДИН контакт. Было «не больше 3», и заход слал их подряд с паузой
    # 40-130 секунд: для номера, которому незнакомцы почти не отвечают, три холодных
    # письма в пределах пяти минут — уже серия. 22.09 по 9407 все восемь отправителей
    # словили PeerFlood за три часа при лимите 2/сутки на аккаунт и отдельном прокси
    # у каждого: дело было не в суточном объёме, а в плотности.
    # Одно касание за заход растягивает тот же дневной объём по всему окну — темп
    # задаёт due_by_now, а не размер пачки.
    #
    # 25.09.2026: у 9407 норма 1 в сутки на КАЖДЫЙ номер, и заход раздаёт контакты
    # по разным номерам (campaign_send._pick) — серии с одного номера больше нет.
    # При одном контакте за 15-минутный тик 54 номера физически не успевали за
    # окно (к 17:40 ушло 3 при плане 39). Когда отстаём, берём до AUTOSEND_CATCHUP
    # — это столько же разных номеров, по одному касанию с каждого.
    per_acc_one = conn.execute(
        "SELECT COALESCE(MAX(COALESCE(ca.daily_limit, a.daily_limit)), 0) m "
        "FROM campaign_accounts ca JOIN accounts a ON a.id=ca.account_id "
        "WHERE ca.campaign_id=?", (camp["id"],)).fetchone()["m"] <= 1
    batch = min(take, AUTOSEND_CATCHUP) if per_acc_one else 1
    return batch, f"план {due_by_now}, отправлено {sent_today}/{daily}"


AUTOSEND_CATCHUP = 4   # сколько разных номеров за тик, когда кампания отстаёт


def _campaign_has_cold_sender(conn, cid: int) -> bool:
    """Есть ли хотя бы один отправитель, которого campaign_send сможет взять сейчас.

    Без этой проверки планировщик создавал процесс каждые 15 минут даже при 0/13
    доступных аккаунтах. Процесс ничего не отправлял, но в пульте это выглядело как
    работа кампании. Состояние кампании не меняем: она сама продолжит после снятия
    временной Telegram-паузы.
    """
    rows = conn.execute(
        "SELECT a.* FROM accounts a JOIN campaign_accounts ca ON ca.account_id=a.id "
        "WHERE ca.campaign_id=?", (cid,)).fetchall()
    ch = conn.execute("SELECT channel, account_id FROM campaigns WHERE id=?", (cid,)).fetchone()
    if ch and "whatsapp" in (ch["channel"] or ""):
        # Отправитель WhatsApp — привязанный номер команды (или campaigns.account_id),
        # не родной (или родной с разрешённым WA): то же правило, что в
        # campaign_send._wa_team.
        wa = conn.execute(
            "SELECT 1 FROM accounts WHERE wa_authed='yes' AND status<>'banned' "
            "AND (COALESCE(protected,0)=0 OR COALESCE(wa_cold_ok,0)=1) "
            "AND (id IN (SELECT account_id FROM campaign_accounts WHERE campaign_id=?) OR id=?) "
            "LIMIT 1", (cid, ch["account_id"] or -1)).fetchone()
        if wa:
            return True
    return any(_cold_outreach_state(dict(row))["eligible"] for row in rows)


LISTENER_STUCK_MIN = 20   # дольше этого «служебная» пауза слушателя не бывает


def _listener_off_by_operator() -> bool:
    """Слушатель выключен ЯВНЫМ решением оператора (тумблер в пульте)?
    Ручную остановку сторож не трогает — это осознанный выбор, а не сбой."""
    try:
        with database.get_conn() as conn:
            return bool((database.get_setting(conn, "listener_off_by_operator", "") or "").strip())
    except Exception:  # noqa: BLE001 — не смогли прочитать: считаем, что не оператор
        return False


def _listener_watchdog() -> None:
    """Поднять слушатель, если служебная пауза не снялась сама.

    _listener_released гасит слушатель на время операции и возвращает его в finally.
    Но finally не отработает, если процесс убит или соединение с пультом оборвалось
    на длинной операции (проверка живости идёт до 15 минут) — и система остаётся
    ГЛУХОЙ молча: входящие от клиентов не сохраняются нигде, дожим встаёт, а в
    интерфейсе написано «остановлен из пульта», то есть выглядит как осознанное
    решение оператора. Ровно так и случилось 28.08 после проверки сессий.

    Ручную остановку не трогаем: сторож смотрит только на метку
    listener_paused_by_op_ts, которую ставит именно служебная пауза.
    """
    while True:
        _t.sleep(120)
        try:
            with database.get_conn() as conn:
                ts = database.get_setting(conn, "listener_paused_by_op_ts", "") or ""
                off = database.get_setting(conn, "listener_enabled", "on") == "off"
                if not ts.strip():
                    # Метки нет, а слушатель выключен и заходов в работе НЕТ — значит
                    # его погасила служебная пауза, чью метку затёр кто-то другой
                    # (два теста подряд: первый, завершившись, стирал метку второго).
                    # Оператор в этом случае ничего не выключал, а система стоит глухая:
                    # входящие не сохраняются нигде. Поднимаем сразу, не дожидаясь
                    # LISTENER_STUCK_MIN — ждать тут нечего, держать паузу некому.
                    if off and _SENDS_ACTIVE == 0 and not _listener_off_by_operator():
                        database.set_setting(conn, "listener_enabled", "on")
                        database.add_event(
                            conn, "warn", "🔊 Слушатель поднят сторожем",
                            "остался выключенным после захода рассылки, хотя ни один "
                            "заход уже не идёт. Пока он был выключен, входящие от "
                            "клиентов не сохранялись.", level="warn")
                        print("[listener watchdog] поднял слушатель: заходов нет, "
                              "а он был выключен")
                    continue
                if not off:
                    database.set_setting(conn, "listener_paused_by_op_ts", "")
                    continue
                if (_t.time() - float(ts)) < LISTENER_STUCK_MIN * 60:
                    continue
                database.set_setting(conn, "listener_enabled", "on")
                database.set_setting(conn, "listener_paused_by_op_ts", "")
                database.add_event(
                    conn, "warn", "🔊 Слушатель поднят сторожем",
                    f"служебная пауза висела дольше {LISTENER_STUCK_MIN} мин — операция, "
                    f"которая его гасила, не завершилась штатно (обрыв связи с пультом "
                    f"или убитый процесс). Пока он был выключен, входящие не сохранялись.",
                    level="warn")
            print("[listener watchdog] слушатель поднят после зависшей служебной паузы")
        except Exception as e:  # noqa: BLE001 — сторож не должен ронять пульт
            print(f"[listener watchdog] {e}")


def _campaign_scheduler() -> None:
    """Автозапуск кампаний: сервер сам гоняет заходы рассылки по таймеру.

    ЗАЧЕМ. Статус 'running' сам по себе ничего не запускал — он лишь разрешал жать
    «▶ Запустить», и каждый заход был ручным нажатием. Прогрев, прокси, пробив
    номеров и парсинг давно ходят по расписанию сами, а рассылка оставалась
    единственным, что требовало человека: по кампании 9406 за месяц ушло 22
    сообщения при очереди в 119 — ровно столько раз вспомнили нажать кнопку.

    ЧТО СОБЛЮДАЕМ (то же, что и ручной запуск, ничего не ослабляем):
      • только кампании с auto_send=1, status='running' и не в архиве;
      • рабочие часы кампании (database.in_work_hours) — ночью живым людям не пишем;
      • свой интервал у каждой кампании (auto_interval_min);
      • одна кампания за круг: параллельные заходы с одних аккаунтов — это почерк
        рассылки, за который Telegram и наказывает;
      • дневные лимиты аккаунтов и гейт прогрева остаются на campaign_send —
        планировщик их не обходит, он только нажимает ту же кнопку.
    """
    import time
    while True:
        time.sleep(60)
        try:
            now = time.time()
            with database.get_conn() as conn:
                rows = conn.execute(
                    "SELECT * FROM campaigns WHERE COALESCE(auto_send,0)=1 "
                    "AND status='running' AND COALESCE(archived,0)=0 "
                    "ORDER BY COALESCE(auto_last_run_ts,0)"
                ).fetchall()
            for camp in rows:
                with database.get_conn() as conn:
                    open_now = database.outreach_open_anywhere(conn, camp)
                if not open_now:
                    continue          # вне окна кампании или воскресенье — молча ждём, это не сбой
                if camp["auto_daily"]:
                    # НОВЫЙ режим: одно число «сколько в день», темп считает планировщик.
                    # Свой антидубль не нужен — план сам смотрит на факт отправок за
                    # сутки, поэтому лишний заход возьмёт 0 и ничего не сделает.
                    # Минимальная пауза всё же есть: без неё тик раз в минуту дробил бы
                    # дневной объём на 15 отдельных подключений к Telegram.
                    if now - float(camp["auto_last_run_ts"] or 0) < 15 * 60:
                        continue
                    with database.get_conn() as conn:
                        batch, why = _auto_send_plan(conn, camp)
                    if batch <= 0:
                        continue      # объём выбран или ещё рано — это не сбой
                    print(f"[campaign scheduler] «{camp['name']}»: беру {batch} ({why})")
                else:
                    # СТАРЫЙ режим для кампаний без auto_daily: интервал × размер захода.
                    interval = max(5, int(camp["auto_interval_min"] or 60)) * 60
                    if now - float(camp["auto_last_run_ts"] or 0) < interval:
                        continue
                    batch = max(1, min(int(camp["auto_batch"] or 3), 50))
                with database.get_conn() as conn:
                    if not _campaign_has_cold_sender(conn, camp["id"]):
                        # Не создаём пустой дочерний процесс и не выключаем слушатель.
                        # Метка сохраняет обычную 15-минутную паузу между проверками;
                        # когда Telegram снимет ограничение, следующий заход стартует сам.
                        conn.execute("UPDATE campaigns SET auto_last_run_ts=? WHERE id=?",
                                     (now, camp["id"]))
                        print(f"[campaign scheduler] «{camp['name']}»: жду доступного отправителя")
                        continue
                with database.get_conn() as conn:
                    # Метку ставим ДО запуска: если процесс упадёт, следующий заход
                    # будет по расписанию, а не мгновенным повтором по кругу.
                    conn.execute("UPDATE campaigns SET auto_last_run_ts=? WHERE id=?",
                                 (now, camp["id"]))
                # Слушатель отпускаем на время захода: иначе он держит те же сессии,
                # что поднимает campaign_send, и Telegram жжёт ключ как «один аккаунт
                # с двух IP» (28.08 так сгорело 5 аккаунтов за один автозаход).
                _spawn_campaign_send(camp["id"], batch)
                print(f"[campaign scheduler] авто-заход по «{camp['name']}» (до {batch})")
                break                 # одна кампания за круг
        except Exception as e:  # noqa: BLE001 — фоновый тик не должен ронять пульт
            print(f"[campaign scheduler] {e}")


HOT_LEAD_RECHECK_HOURS = 6   # сколько ждём владельца, прежде чем бить тревогу


def _owner_tg_handle() -> str | None:
    """@ник владельца, которым бот представляет «нашего представителя» клиенту.

    Берём получателя уведомлений (notify_owner_target) — это тот же человек, которому
    падают лиды, то есть он и есть представитель. Телефон сюда не годится: клиенту
    даём то, что можно нажать и написать, не добавляя номер в контакты. Список из
    нескольких получателей — берём первый @ник."""
    try:
        with database.get_conn() as conn:
            raw = database.get_setting(conn, "notify_owner_target", "") or ""
    except Exception:  # noqa: BLE001
        return None
    for part in str(raw).replace(";", ",").replace("\n", ",").split(","):
        p = part.strip()
        if p.startswith("@") and len(p) > 1:
            return p
    return None


# Единственный источник правды для зелёной метки «можно слать холодное ЛС».
# «Активен», «сессия есть» и «прогрев 14/14» сами по себе НЕ означают, что
# Telegram-рассылка сейчас допустима: номер может быть слишком молодым или
# стоять на передышке после PeerFlood. Держим это рядом с API аккаунтов, чтобы
# пульт и пред-полётная проверка не обещали то, чего sender потом не сделает.
# Значение берём из самого отправщика, а не дублируем числом: 23.09.2026 порог
# снизили до 13 в campaign_send, а здесь осталась своя 14 — и пульт писал
# «дозревает 13/14» по номерам, которые sender уже был готов взять.
try:
    from channels.campaign_send import MIN_COMBAT_AGE_DAYS as _MIN_COLD_OUTREACH_AGE_DAYS
except Exception:  # noqa: BLE001 — пульт не должен падать из-за импорта канала
    _MIN_COLD_OUTREACH_AGE_DAYS = 13


def _cold_outreach_state(a: dict) -> dict:
    """Статус допуска к первому холодному сообщению, без секретов сессии."""
    from datetime import datetime

    def blocked(code: str, text: str) -> dict:
        return {"eligible": False, "code": code, "text": text}

    status = (a.get("status") or "").strip()
    if status == "archived":
        return blocked("archived", "в архиве")
    if status == "banned":
        return blocked("banned", "аккаунт забанен")
    if a.get("protected"):
        return blocked("protected", "родной/защищённый — автоматика не использует")
    if (a.get("acc_role") or "").strip() == "service":
        return blocked("service", "служебный — холодная рассылка запрещена")
    if (a.get("spam_status") or "") == "limited":
        return blocked("spamblock", "спамблок — писать первым нельзя, только ответы, чаты и комментарии")
    if not (a.get("tg_session") or "").strip():
        return blocked("no_session", "нет Telegram-сессии")
    if a.get("session_alive") != 1 or (a.get("session_state") or "") not in ("", "alive"):
        return blocked("session", "сессия не подтверждена живой")
    if not (a.get("proxy") or "").strip() or a.get("proxy_alive") == 0:
        return blocked("proxy", "нет живого прокси")
    if status == "warming":
        return blocked("warming", "ещё на прогреве")
    if status != "active":
        return blocked("inactive", "не активен для рассылки")
    age = _days_since(a.get("bought_at") or a.get("created_at"))
    if age is not None and age < _MIN_COLD_OUTREACH_AGE_DAYS:
        # Тихий номер кампании стучится и молодым (campaign_send: quiet обходит
        # возрастной порог) — пульт не должен писать «дозревает» тому, кто уже пишет.
        quiet = None
        if a.get("id"):
            with database.get_conn() as conn:
                quiet = conn.execute(
                    "SELECT MAX(quiet_until) q FROM campaign_accounts "
                    "WHERE account_id=? AND quiet_until > datetime('now')",
                    (a["id"],)).fetchone()["q"]
        if not quiet:
            return blocked("young", f"дозревает: {age}/{_MIN_COLD_OUTREACH_AGE_DAYS} дн.")
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    pause = a.get("spam_pause_until") or ""
    if pause > now:
        return blocked("peerflood", f"пауза PeerFlood до {pause[:16]}")
    flood = a.get("flood_wait_until") or ""
    if flood > now:
        return blocked("floodwait", f"FloodWait до {flood[:16]}")
    if age is not None and age < _MIN_COLD_OUTREACH_AGE_DAYS:
        return {"eligible": True, "code": "knock",
                "text": "тихий режим: только «Добрый день, Имя?», предложение — после ответа"}
    return {"eligible": True, "code": "ready", "text": "можно слать холодное ЛС"}


def _hot_lead_scheduler() -> None:
    """АНТИРИСК по горячему лиду: человек согласился, что с ним свяжется представитель,
    а владелец так и не написал. Через HOT_LEAD_RECHECK_HOURS часов:
      1) бот спрашивает, дошло ли сообщение, и просит проверить личку;
      2) владельцу уходит громкий аларм в ЛС (notify.notify_hot_stale).

    ЧТО БЫЛО РАНЬШЕ И ПОЧЕМУ ИЗМЕНИЛОСЬ. Тик ждал 10 минут и писал «спасибо, до связи)»
    — мягко закрывал разговор. Для прежнего сценария (агент сам вёл к КЭВ) это годилось,
    для нынешнего вредно: человек ждёт сообщения ОТ ВЛАДЕЛЬЦА, и бот, отпускающий его
    через 10 минут, своими руками хоронит согласившегося лида. Теперь тик не закрывает
    разговор, а вытаскивает его.

    СРАБАТЫВАЕТ ОДИН РАЗ: hot_since снимаем сразу после проверки, независимо от того,
    удалась отправка или нет. Иначе тик раз в 2 минуты долбил бы человека по кругу.

    Отправляем через уже подключённого слушателя (listener.send_via_listener), не заводя
    свой Telethon-клиент — одна сессия в двух местах уже роняла слушатель на этом
    сервере (см. 11.08.2026).
    """
    import asyncio
    import time
    while True:
        time.sleep(120)
        try:
            from channels import listener
            with database.get_conn() as conn:
                # Кампания контакта живёт в campaign_contacts (колонки contacts.campaign_id
                # нет) — берём последнюю по отправке, как database.get_contact_campaign.
                rows = conn.execute(
                    "SELECT c.id, c.tg_user_id, c.hot_since, "
                    "  (SELECT cc.campaign_id FROM campaign_contacts cc "
                    "   WHERE cc.contact_id = c.id ORDER BY cc.sent_at DESC LIMIT 1) AS campaign_id "
                    "FROM contacts c "
                    "WHERE c.hot_since IS NOT NULL AND c.hot_since <= datetime('now', ?) "
                    "AND c.tg_user_id IS NOT NULL",
                    (f"-{HOT_LEAD_RECHECK_HOURS} hours",),
                ).fetchall()
            for r in rows:
                with database.get_conn() as conn:
                    # Владелец уже написал сам? Его сообщение идёт мимо нашей базы
                    # (пишет из своего Telegram), но слушатель его видит и сохраняет
                    # как исходящее с этого же аккаунта. Любое исходящее ПОСЛЕ момента
                    # согласия означает, что лид подхвачен — тревожить некого.
                    later = conn.execute(
                        "SELECT COUNT(*) c FROM messages WHERE contact_id=? "
                        "AND direction='out' AND ts > ?", (r["id"], r["hot_since"]),
                    ).fetchone()["c"]
                    acc = conn.execute(
                        "SELECT account_id FROM messages WHERE contact_id=? AND direction='out' "
                        "AND account_id IS NOT NULL ORDER BY id DESC LIMIT 1", (r["id"],)
                    ).fetchone()
                    # Метку снимаем ДО отправки: что бы дальше ни случилось, второй
                    # раз этого человека не дёрнем.
                    conn.execute("UPDATE contacts SET hot_since=NULL WHERE id=?", (r["id"],))
                if later:
                    print(f"[hot] contact {r['id']}: владелец уже написал — тревогу не поднимаю")
                    continue
                if not acc:
                    continue
                # С РОДНОГО номера писал сам владелец, и «наш представитель уже написал
                # вам, вот его ник» от него же звучит как бред: «ИИ‑Прорыв» пишет знакомым
                # Василия с его номеров, ник в тексте — тот же самый 988. Человеку ничего
                # не шлём. Созвон уже назначен — молчим и владельцу: ждать до звонка нормально.
                with database.get_conn() as conn:
                    own = conn.execute("SELECT COALESCE(protected,0) p FROM accounts WHERE id=?",
                                       (acc["account_id"],)).fetchone()
                    booked = conn.execute(
                        "SELECT 1 FROM deals WHERE contact_id=? AND stage IN ('meeting_set','met','won')",
                        (r["id"],)).fetchone()
                if own and own["p"]:
                    if not booked:
                        try:
                            from channels import notify
                            asyncio.run(notify.notify_hot_stale(
                                r["id"], HOT_LEAD_RECHECK_HOURS, r["campaign_id"]))
                        except Exception as e:  # noqa: BLE001
                            print(f"[hot] аларм владельцу не ушёл (contact {r['id']}): {e}")
                    print(f"[hot] contact {r['id']}: родной номер — человеку не пишу")
                    continue
                # Текст на случай «сообщение не дошло»: у человека мог сработать фильтр
                # спама или закрытая личка. Поэтому не просто спрашиваем, а даём ему
                # СПОСОБ дотянуться самому — контакт представителя, и сразу говорим,
                # кто это, чтобы незнакомый ник не читался как развод.
                # Владелец пишет лиду со своего личного номера, то есть незнакомцем: такой
                # чат теряется в общем списке или уходит в «Архив» (если у человека включена
                # архивация новых чатов), и 30.09.2026 лид его так и не открыл. Папок
                # «запросы»/«спам» в Telegram нет — не отправляем человека туда. Здесь, в уже
                # открытом диалоге, подсказываем, где искать, и даём ник, чтобы он мог
                # написать первым. Текст утверждён владельцем.
                owner = (_owner_tg_handle() or "").strip()
                parts = ["Наш представитель уже написал вам в Telegram, ответ на ваш вопрос у "
                         "него. Если не видите его сообщения, посмотрите, пожалуйста, в общем "
                         "списке чатов или в папке «Архив»: чаты с новыми собеседниками иногда "
                         "уходят туда."]
                if owner:
                    parts.append(f"Чтобы точно не потерялось, можете написать ему сами: {owner}. "
                                 f"Это участник проекта, он расскажет, что нужно сделать, и "
                                 f"ответит на вопросы.")
                sent_ids = listener.send_via_listener(acc["account_id"], int(r["tg_user_id"]), parts)
                if sent_ids:
                    with database.get_conn() as conn:
                        database.add_message(conn, r["id"], "out", "\n".join(parts), intent=None,
                                             account_id=acc["account_id"], tg_msg_ids=sent_ids)
                with database.get_conn() as conn:
                    database.add_event(
                        conn, "lead", f"⚠️ Лид ждал {HOT_LEAD_RECHECK_HOURS} ч без ответа",
                        "Человек согласился на контакт с представителем, но владелец ему "
                        "так и не написал. Бот напомнил проверить личку; владельцу ушёл аларм. "
                        "Материалы бот не отправляет — их высылает только представитель вручную.",
                        level="warn", contact_id=r["id"], campaign_id=r["campaign_id"])
                try:
                    from channels import notify
                    asyncio.run(notify.notify_hot_stale(
                        r["id"], HOT_LEAD_RECHECK_HOURS, r["campaign_id"]))
                except Exception as e:  # noqa: BLE001 — аларм не должен ронять тик
                    print(f"[hot] аларм владельцу не ушёл (contact {r['id']}): {e}")
                print(f"[hot] contact {r['id']}: {HOT_LEAD_RECHECK_HOURS} ч тишины — "
                      f"напомнил клиенту, поднял тревогу владельцу")
        except Exception as e:  # noqa: BLE001 — фоновый тик не должен ронять пульт
            print(f"[hot lead scheduler] {e}")


def _read_status_scheduler() -> None:
    """Раз в 10 минут спрашивает Telegram, дочитаны ли наши сообщения.

    Прочтение — вторая половина воронки: «ушло» говорит лишь, что рассылка работает,
    а «прочитано» отличает «текст не цепляет» от «письмо вообще не открывают» (см.
    channels/read_status). Ходит через клиентов слушателя, своих сессий не поднимает,
    поэтому AuthKeyDuplicated ему не грозит; аккаунты, которых слушатель сейчас не
    держит, просто ждут следующего круга.
    """
    import time
    while True:
        time.sleep(600)
        try:
            from channels import read_status
            res = read_status.run(days=2)
            if res.get("read"):
                print(f"[read status] прочитано новых: {res['read']} "
                      f"(из {res['checked']} проверенных)")
        except Exception as e:  # noqa: BLE001 — фоновый тик не должен ронять пульт
            print(f"[read status] {e}")


def _boost_scheduler() -> None:
    """Раз в минуту: поддержка своих каналов (channels/channel_boost). Новые посты
    ищет раз в 5 минут, а расписанные реакции/комментарии исполняет по времени.
    Ходит через клиентов слушателя, своих сессий не поднимает."""
    import time
    time.sleep(90)   # дать слушателю подключить аккаунты
    while True:
        try:
            from channels import channel_boost
            channel_boost.tick()
        except Exception as e:  # noqa: BLE001 — фоновый тик не должен ронять пульт
            print(f"[boost] {e}")
        time.sleep(60)


def _content_followers_scheduler() -> None:
    """Подписчики площадок контент-завода — снимок раз в день (проверка раз в час)."""
    import time
    time.sleep(120)
    while True:
        try:
            from integrations import content_followers
            content_followers.tick()
        except Exception as e:  # noqa: BLE001 — фоновый тик не должен ронять пульт
            print(f"[content_followers] {e}")
        time.sleep(3600)


def _invite_links_scheduler() -> None:
    """Личные ссылки аккаунтов в «Прогрессивные» (channels/invite_links): новым аккаунтам —
    ссылка (раз в час), вступления по ссылкам (раз в 5 мин), книжка и просмотры сторис
    (раз в 6 ч, клиентами слушателя)."""
    import time
    time.sleep(150)   # дать слушателю подключить аккаунты
    while True:
        try:
            from channels import invite_links
            invite_links.tick()
        except Exception as e:  # noqa: BLE001 — фоновый тик не должен ронять пульт
            print(f"[invite_links] {e}")
        time.sleep(60)


def _appeal_scheduler() -> None:
    """Автоапелляция замороженных номеров (channels/appeal): если за 72 ч после заморозки
    владелец не подал сам — подаём по одной, не чаще ~раза в час и не больше 5 в сутки."""
    import time
    time.sleep(300)   # дать слушателю подключить аккаунты
    try:
        from channels import appeal
        appeal.reset_stale()
    except Exception as e:  # noqa: BLE001
        print(f"[appeal] {e}")
    while True:
        try:
            from channels import appeal
            n = appeal.ensure_emails()   # новым аккаунтам после заливки — свой адрес
            if n:
                print(f"[appeal] выдал email {n} аккаунтам")
            r = appeal.tick()
            if r:
                print(f"[appeal] авто: {r}")
            r = appeal.poll_captcha()   # оператор прошёл «я человек» — забрать ответ бота
            if r:
                print(f"[appeal] после проверки: {r}")
        except Exception as e:  # noqa: BLE001 — фоновый тик не должен ронять пульт
            print(f"[appeal] {e}")
        time.sleep(60)   # темп задаёт сам tick (зазор между номерами), тут — только частота проверки


@app.post("/api/account/{acc_id}/appeal/check")
async def account_appeal_check(acc_id: int) -> JSONResponse:
    """Оператор прошёл проверку «я человек» по ссылке — прочитать, что ответил @SpamBot."""
    import asyncio
    from channels import appeal
    r = await asyncio.to_thread(appeal.check_after_captcha, acc_id)
    return JSONResponse(r, status_code=200 if r.get("ok") else 400)


@app.get("/api/account/{acc_id}/appeal")
async def account_appeal_draft(acc_id: int) -> JSONResponse:
    """Черновик апелляции (на языке переписки) + прошлая попытка — для карточки."""
    import asyncio
    from channels import appeal
    r = await asyncio.to_thread(appeal.draft, acc_id)
    return JSONResponse(r, status_code=200 if r.get("ok") else 404)


@app.post("/api/account/{acc_id}/appeal")
async def account_appeal(acc_id: int, request: Request) -> JSONResponse:
    """Подать апелляцию через @SpamBot с серверной сессии (до ~4 мин). Тело: {text}."""
    import asyncio
    from channels import appeal
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    r = await asyncio.to_thread(appeal.appeal_account, acc_id, "вручную", False,
                                (body or {}).get("text"))
    return JSONResponse(r, status_code=200 if r.get("ok") else 400)


@app.get("/api/invite_links")
def invite_links_list() -> JSONResponse:
    """Личные ссылки аккаунтов в «Прогрессивные» и сколько по каждой вступило."""
    from channels import invite_links
    return JSONResponse(invite_links.stats_by_account())


@app.post("/api/invite_links/refresh")
def invite_links_refresh() -> JSONResponse:
    """Создать недостающие ссылки и подтянуть вступления сейчас, не дожидаясь тика."""
    from channels import invite_links
    made = invite_links.ensure_links()
    joins = invite_links.sync_joins()
    return JSONResponse({"created": made, "new_joins": joins})


@app.post("/api/invite_links/bio")
def invite_links_bio(payload: dict = Body(...)) -> JSONResponse:
    """Личная ссылка в био аккаунтов. account_ids — список, или campaign_id — все
    аккаунты кампании. text — шаблон с {ссылка} (до 70 знаков после подстановки)."""
    from channels import invite_links
    ids = [int(x) for x in (payload.get("account_ids") or []) if str(x).isdigit()]
    if payload.get("campaign_id"):
        with database.get_conn() as conn:
            ids += [r["account_id"] for r in conn.execute(
                "SELECT account_id FROM campaign_accounts WHERE campaign_id=?",
                (int(payload["campaign_id"]),))]
    if not ids:
        return JSONResponse({"error": "не выбраны аккаунты"}, status_code=400)
    return JSONResponse({"results": invite_links.set_bio(sorted(set(ids)), payload.get("text"))})


def _group_post_scheduler() -> None:
    """Раз в минуту: кампании «посты в группы» (channels/group_post) — публикация по
    одному посту с интервалом, счёт вступлений по ссылкам, проверка, жив ли пост.
    Ходит через клиентов слушателя, своих сессий не поднимает."""
    import time
    time.sleep(120)   # дать слушателю подключить аккаунты
    while True:
        try:
            from channels import group_post
            group_post.tick()
        except Exception as e:  # noqa: BLE001 — фоновый тик не должен ронять пульт
            print(f"[group_post] {e}")
        time.sleep(60)


@app.get("/api/group_posts")
def group_posts_list() -> JSONResponse:
    from channels import group_post
    return JSONResponse(group_post.overview())


@app.post("/api/group_posts/{cid}/status")
def group_posts_status(cid: int, body: dict = Body(...)) -> JSONResponse:
    from channels import group_post
    st = body.get("status")
    if st not in ("running", "paused", "draft"):
        raise HTTPException(400, "status: running | paused | draft")
    group_post.set_status(cid, st)
    return JSONResponse({"ok": True})


@app.post("/api/group_posts/{cid}/inspect")
def group_posts_inspect(cid: int) -> JSONResponse:
    from channels import group_post
    group_post.ensure_links(cid)
    return JSONResponse({"ok": True, "targets": group_post.inspect_all(cid)})


@app.post("/api/group_posts/{cid}/post_now")
def group_posts_post_now(cid: int) -> JSONResponse:
    from channels import group_post
    return JSONResponse({"ok": True, "result": group_post.post_one(cid, force=True)})


@app.post("/api/group_posts/target/{tid}")
def group_posts_target(tid: int, body: dict = Body(...)) -> JSONResponse:
    from channels import group_post
    group_post.set_target(tid, **body)
    return JSONResponse({"ok": True})


@app.on_event("startup")
def _start_scheduler() -> None:
    import threading
    database.init_db()
    _startup_account_report()   # быстрая сводка готовности → колокольчик (до запуска прогрева)
    threading.Thread(target=_proxy_scheduler, daemon=True).start()
    threading.Thread(target=_proxy_heal_scheduler, daemon=True).start()
    threading.Thread(target=_opener_queue_scheduler, daemon=True).start()
    threading.Thread(target=_night_reply_scheduler, daemon=True).start()
    threading.Thread(target=_daily_report_scheduler, daemon=True).start()
    threading.Thread(target=_meetings_scheduler, daemon=True).start()
    threading.Thread(target=_hot_lead_scheduler, daemon=True).start()
    threading.Thread(target=_campaign_scheduler, daemon=True).start()
    threading.Thread(target=_session_check_scheduler, daemon=True).start()
    threading.Thread(target=_listener_watchdog, daemon=True).start()
    threading.Thread(target=_read_status_scheduler, daemon=True).start()
    threading.Thread(target=_boost_scheduler, daemon=True).start()
    threading.Thread(target=_group_post_scheduler, daemon=True).start()
    threading.Thread(target=_invite_links_scheduler, daemon=True).start()
    threading.Thread(target=_content_followers_scheduler, daemon=True).start()
    threading.Thread(target=_appeal_scheduler, daemon=True).start()
    threading.Thread(target=_wa_supervisor, daemon=True).start()
    # многоаккаунтный слушатель входящих: держит подключёнными все боевые/прогреваемые
    # аккаунты и пишет ответы клиентов в «Диалоги» (авто-ответ — только с активных).
    try:
        from channels.listener import start_in_thread
        start_in_thread()
    except Exception as e:  # noqa: BLE001
        print(f"[listener] не удалось запустить слушатель: {e}")


@app.on_event("shutdown")
def _stop_listener() -> None:
    """Попрощаться с Telegram до того, как процесс умрёт.

    Без этого рестарт сервиса рвал сокеты молча: Telegram ещё держал сессию активной,
    новый процесс подключался (возможно, уже через другой прокси после фейловера) — и
    ключ уходил в эфир с двух IP. Ответ Telegram — AuthKeyDuplicatedError, сессия сгорает
    безвозвратно. Так потеряли #17 и #9320 за день из 12 перезапусков.
    """
    try:
        from channels import listener
        listener.shutdown()
    except Exception as e:  # noqa: BLE001
        print(f"[listener] штатная остановка не удалась: {e}")
    _wa_stop_all()


@app.get("/api/listener/status")
def listener_status() -> JSONResponse:
    """Статус слушателя входящих: сколько аккаунтов слушается, кто не подключился."""
    try:
        from channels import listener
        with database.get_conn() as conn:
            roles = {r["id"]: (r["listen_role"] or "both")
                     for r in conn.execute("SELECT id, listen_role FROM accounts")}
        accs = []
        for aid, info in sorted(listener.STATUS.get("accounts", {}).items()):
            accs.append({"id": aid, "label": info.get("label"),
                         "ok": info.get("ok"), "err": info.get("err"),
                         "role": roles.get(aid, "both")})
        with database.get_conn() as conn:
            auto_reply = database.get_setting(conn, "tg_auto_reply", "on") == "on"
            enabled = database.get_setting(conn, "listener_enabled", "on") != "off"
            niches = conn.execute("SELECT COUNT(*) c FROM niches WHERE active=1").fetchone()["c"]
        # Сколько аккаунтов реально обслуживает каждую задачу — по этому числу в
        # интерфейсе и видно, что «приём ответов» и «поиск ключей» живут отдельно.
        on_dialogs = sum(1 for a in accs if a["ok"] and a["role"] in ("both", "dialogs"))
        on_hits = sum(1 for a in accs if a["ok"] and a["role"] in ("both", "hits"))
        # «жив ли поток»: enabled берётся из БД, а listening — из памяти. Если _supervise
        # упал, пульт продолжал бы показывать бодрый последний снимок. Круг реже RECHECK*3 —
        # значит поток мёртв и нужен рестарт сервера.
        tick = listener.STATUS.get("tick")
        alive = None
        if tick:
            import datetime as _dt
            age = (_dt.datetime.now() - _dt.datetime.fromisoformat(tick)).total_seconds()
            alive = age < listener.RECHECK_SEC * 3
        return JSONResponse({"started": listener.STATUS.get("started"),
                             "listening": sum(1 for a in accs if a["ok"]),
                             "accounts": accs, "auto_reply": auto_reply, "enabled": enabled,
                             "tick": tick, "thread_alive": alive,
                             "on_dialogs": on_dialogs, "on_hits": on_hits,
                             "hits": listener.STATUS.get("hits", 0), "niches": niches})
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e)}, status_code=200)


@app.post("/api/accounts/listen_role")
def accounts_listen_role(payload: dict = Body(...)) -> JSONResponse:
    """Кто чем занят в слушателе: 'dialogs' (ответы клиентов), 'hits' (ключи в
    чатах) или 'both'/пусто (и то, и другое — поведение по умолчанию).

    Два ПРОЦЕССА слушателя завести нельзя — два подключения одной сессией сжигают
    ключ навсегда. А развести РОЛИ по разным аккаунтам можно: подключение у каждой
    сессии остаётся одно, но номер, ведущий живую переписку, перестаёт заодно
    вычитывать тысячи чатов на ключи. Для Telegram это разные профили поведения,
    и смешивать их в одном номере — лишний риск.

    Меняется на лету: слушатель перечитывает состав на своём круге (RECHECK_SEC).
    """
    ids = [int(x) for x in (payload.get("ids") or []) if str(x).strip()]
    role = (payload.get("role") or "").strip().lower() or None
    if role not in (None, "both", "dialogs", "hits"):
        return JSONResponse({"error": "роль должна быть dialogs | hits | both"}, status_code=400)
    if not ids:
        return JSONResponse({"error": "не выбран ни один аккаунт"}, status_code=400)
    with database.get_conn() as conn:
        qm = ",".join("?" * len(ids))
        conn.execute(f"UPDATE accounts SET listen_role=? WHERE id IN ({qm})",
                     (None if role in (None, "both") else role, *ids))
    return JSONResponse({"ok": True, "updated": len(ids), "role": role or "both"})


@app.post("/api/listener/toggle")
def listener_toggle(payload: dict = Body(...)) -> JSONResponse:
    """Стоп/Пуск слушателя. Слушатель сам подхватит флаг в течение POLL_SEC и либо
    отключит все аккаунты, либо подключит их заново — процесс перезапускать не нужно.

    Выключение пишем в колокольчик СРАЗУ. Раньше тумблер молча писал флаг, и 26.08.2026
    слушателя выключили в 17:01, а обратно не включили: три с половиной часа входящие
    ответы не попадали никуда, дожим не уходил (планировщик шлёт только через слушателя),
    и единственным следом были 340 строк в логе systemd. Событие в ленте даёт шанс
    заметить это в тот же вечер, а сторож (scheduler.check_listener_down) добьёт, если
    состояние затянется."""
    on = "on" if payload.get("enabled") else "off"
    with database.get_conn() as conn:
        was_on = database.get_setting(conn, "listener_enabled", "on") != "off"
        database.set_setting(conn, "listener_enabled", on)
        # Явное решение оператора. По этой метке сторож отличает «выключили руками и
        # так надо» от «остался выключенным после захода» — второе он обязан чинить
        # сам, не дожидаясь, пока кто-то заметит глухую систему.
        database.set_setting(conn, "listener_off_by_operator", "1" if on == "off" else "")
        if was_on and on == "off":
            database.add_event(
                conn, "listener_off", "🔇 Слушатель входящих выключен",
                "Выключен вручную из пульта. Пока он выключен: входящие ответы не "
                "попадают ни в «Диалоги», ни агенту, а дожим и напоминания о созвоне "
                "не отправляются. Не забудь включить обратно.", level="warn")
        elif not was_on and on == "on":
            # Снимаем «залипшую» отметку сторожа, иначе первая же тревога после
            # включения посчитается уже сообщённой и следующее падение промолчит.
            database.set_setting(conn, "listener_down_alert_ts", "")
            database.add_event(
                conn, "listener_on", "🔊 Слушатель входящих включён",
                "Приём ответов и дожим снова работают.", level="good")
    return JSONResponse({"ok": True, "enabled": on == "on"})


@app.post("/api/listener/auto_reply")
def listener_auto_reply(payload: dict = Body(...)) -> JSONResponse:
    """Тумблер авто-ответа ИИ-агентом (глобально). Слушание/запись ответов работает
    всегда; этот флаг только про то, отвечать ли автоматически с активных аккаунтов."""
    on = "on" if payload.get("auto_reply") else "off"
    with database.get_conn() as conn:
        database.set_setting(conn, "tg_auto_reply", on)
    return JSONResponse({"ok": True, "auto_reply": on == "on"})


@app.post("/api/health")
def accounts_health() -> JSONResponse:
    """Проверка всех аккаунтов через @SpamBot (фоном). Результат — в spam_status карточек."""
    _spawn("channels.health")
    return JSONResponse({"ok": True})


@app.post("/api/accounts/session_check_all")
def accounts_session_check_all() -> JSONResponse:
    """Живость TG-сессий всех подключённых аккаунтов → колонка «Живость».

    Ждём завершения под _listener_released, а не уходим в фон. Причина: пока слушатель
    держит сессии, session_check не имеет права проверять напрямую (вторая проба с
    другого IP сжигает ключ — так потеряли 8 аккаунтов 13.08) и честно отвечает
    «noconn» по всем. Фоновый запуск поэтому давал не проверку, а строку «не знаю» —
    ради которой и заводить нечего. Отпустив слушатель, получаем настоящий ответ.
    """
    database.init_db()
    with database.get_conn() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM accounts "
                         "WHERE tg_session IS NOT NULL AND tg_session<>''").fetchone()["c"]
    if not n:
        return JSONResponse({"error": "нет ни одного подключённого аккаунта"}, status_code=400)
    with _listener_released():
        res = _run_capture(["channels.session_check"], timeout=900)
    data = _last_json(res.get("output")) or {}
    data.setdefault("ok", bool(res.get("ok")))
    data["queued"] = n
    return JSONResponse(data)


# ---- Календарь (встречи / КЭВ) -------------------------------------------- #
@app.get("/api/meetings")
def meetings_list() -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT d.meeting_at, d.zoom_link, d.stage, d.notes, "
            "c.id AS cid, c.name, c.username, c.phone "
            "FROM deals d JOIN contacts c ON c.id = d.contact_id "
            "WHERE d.meeting_at IS NOT NULL ORDER BY d.meeting_at"
        ).fetchall()
    return JSONResponse([dict(r) for r in rows])


@app.get("/api/gcal")
def gcal_events() -> JSONResponse:
    """События из личного Google-календаря (показываем рядом со встречами AXIOM).

    reason различает три РАЗНЫХ состояния, которые раньше сливались в одно
    «не подключён» и не давали понять, что чинить:
      no_credentials — нет файла OAuth-клиента, класть руками на сервер;
      needs_auth     — файл есть, согласия нет (или токен отозван) → кнопка «Подключить»;
      api_error      — доступ есть, но Google не ответил (сеть/квота) → просто повторить."""
    from integrations import calendar as gcal
    if not gcal.enabled():
        return JSONResponse({"connected": False, "reason": "no_credentials"})
    try:
        evs = gcal.list_events()
    except gcal.NeedsAuth:
        return JSONResponse({"connected": False, "reason": "needs_auth"})
    if evs is None:
        return JSONResponse({"connected": False, "reason": "api_error"})
    return JSONResponse({"connected": True, "events": evs})


def _origin(request: Request) -> str:
    """Схема+хост+порт, которыми ОТКРЫТ пульт прямо сейчас. Нужен, чтобы redirect_uri
    для Google совпал с фактическим адресом захода: IP сервера эфемерный, а PUBLIC_URL
    в .env за ним не поспевает и уже разъезжался с боевым."""
    return str(request.base_url).rstrip("/")


@app.get("/api/gcal/auth")
def gcal_auth(request: Request) -> RedirectResponse:
    """Отправляем оператора на согласие Google — вход происходит в ЕГО браузере.
    Так работает и на сервере, где браузера нет вовсе (раньше попытка открыть его
    прямо в процессе пульта просто вешала запрос)."""
    from integrations import calendar as gcal
    if not gcal.enabled():
        return RedirectResponse("/#calendar?gcal=no_credentials", status_code=302)
    try:
        return RedirectResponse(gcal.auth_url(_origin(request)), status_code=302)
    except Exception as e:  # noqa: BLE001
        print(f"[gcal auth error] {e}")
        return RedirectResponse("/#calendar?gcal=error", status_code=302)


@app.get("/api/gcal/callback")
def gcal_callback(request: Request) -> RedirectResponse:
    """Google вернул оператора сюда с ?code=... — меняем код на токен и уводим
    обратно в «Календарь». Ошибку не прячем: она видна в адресе, а пульт покажет
    текст вместо молчаливого «не подключён»."""
    from integrations import calendar as gcal
    err = request.query_params.get("error")
    if err:
        if (request.query_params.get("state") or "").startswith("gcontacts"):
            return RedirectResponse("/#settings?gcontacts=denied", status_code=302)
        return RedirectResponse("/#calendar?gcal=denied", status_code=302)
    code = request.query_params.get("code")
    if (request.query_params.get("state") or "").startswith("gcontacts"):
        # Согласие на запись в Google Контакты (режим «Нетворкинг») — отдельный токен.
        from integrations import google_contacts_write as gcw
        try:
            gcw.finish_auth(code or "", _origin(request))
        except Exception as e:  # noqa: BLE001
            print(f"[gcontacts callback error] {e}")
            return RedirectResponse("/#settings?gcontacts=error", status_code=302)
        return RedirectResponse("/#settings?gcontacts=ok", status_code=302)
    if not code:
        return RedirectResponse("/#calendar?gcal=error", status_code=302)
    try:
        gcal.finish_auth(code, _origin(request))
    except Exception as e:  # noqa: BLE001
        print(f"[gcal callback error] {e}")
        return RedirectResponse("/#calendar?gcal=error", status_code=302)
    return RedirectResponse("/#calendar?gcal=ok", status_code=302)


@app.post("/api/gcal/credentials")
async def gcal_upload_credentials(file: UploadFile = File(...)) -> JSONResponse:
    """Положить google_credentials.json на сервер кнопкой из пульта.

    Файл в .gitignore (в нём client_secret), поэтому деплоем он не приезжает, а
    ручной путь — SSH, который в этом проекте запрещён: деплой делает reset --hard
    и затирает любые правки на сервере. Так что единственный штатный способ — сюда.

    Проверяем содержимое, а не только расширение: положить сюда что угодно и
    получить «подключено» с последующим падением на первом же запросе — худший
    исход, чем честная ошибка прямо в момент загрузки."""
    import json as _json

    from integrations import calendar as gcal

    raw = (await file.read())[:100_000]
    try:
        data = _json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "Это не JSON — нужен файл, скачанный кнопкой DOWNLOAD JSON"}, status_code=400)
    kind = next(iter(data), "")
    if kind not in ("web", "installed"):
        return JSONResponse({"ok": False, "error": "В файле нет секции web/installed — это не OAuth-клиент"}, status_code=400)
    if kind == "installed":
        return JSONResponse({"ok": False, "error": "Это клиент типа Desktop. Нужен Web application — иначе Google не примет возврат в пульт"}, status_code=400)
    if not data[kind].get("client_secret") or not data[kind].get("client_id"):
        return JSONResponse({"ok": False, "error": "В файле нет client_id/client_secret"}, status_code=400)

    Path(config.GOOGLE_CREDENTIALS_FILE).write_text(
        _json.dumps(data, ensure_ascii=False), encoding="utf-8")
    # Старый токен принадлежит ПРЕДЫДУЩЕМУ клиенту: оставить его — значит получить
    # invalid_client на первом же обращении и снова гадать, что сломалось.
    gcal.disconnect()
    return JSONResponse({"ok": True, "project_id": data[kind].get("project_id", ""),
                         "redirect_uris": data[kind].get("redirect_uris", [])})


@app.post("/api/gcal/token")
async def gcal_upload_token(file: UploadFile = File(...)) -> JSONResponse:
    """Залить google_token.json, полученный входом на машине оператора.

    Обычный веб-вход (/api/gcal/auth) здесь недоступен: Google принимает в
    redirect URI только https либо http://localhost, а пульт слушает http:8000
    без сертификата. Localhost сервера — не браузер оператора, поэтому согласие
    берётся локально, а результат приезжает сюда."""
    from integrations import calendar as gcal

    raw = (await file.read())[:100_000]
    try:
        gcal.import_token(raw.decode("utf-8"))
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "Это не google_token.json"}, status_code=400)
    # Сразу дёргаем Google: иначе «принято» означало бы лишь «файл записан», а
    # рабочий он или нет выяснялось бы при первой встрече, когда уже поздно.
    try:
        evs = gcal.list_events()
    except gcal.NeedsAuth:
        return JSONResponse({"ok": False, "error": "Токен не принят Google — войди заново"}, status_code=400)
    if evs is None:
        return JSONResponse({"ok": False, "error": "Google не ответил — попробуй ещё раз"}, status_code=400)
    return JSONResponse({"ok": True, "events": len(evs)})


@app.post("/api/gcal/disconnect")
def gcal_disconnect() -> JSONResponse:
    """Забыть согласие — нужно, чтобы перелогиниться в другой аккаунт Google
    или починить протухший refresh-токен, не лазая по серверу руками."""
    from integrations import calendar as gcal
    gcal.disconnect()
    return JSONResponse({"ok": True})


@app.get("/api/notifications")
def notifications() -> JSONResponse:
    """Лента событий для колокольчика: входящие ответы + ближайшие встречи."""
    database.init_db()
    with database.get_conn() as conn:
        msgs = conn.execute(
            "SELECT m.id, m.text, m.ts, m.contact_id, "
            "COALESCE(c.person_name, c.name) AS who "
            "FROM messages m JOIN contacts c ON c.id = m.contact_id "
            "WHERE m.direction='in' ORDER BY m.id DESC LIMIT 25"
        ).fetchall()
        meets = conn.execute(
            "SELECT d.id, d.meeting_at, d.contact_id, COALESCE(c.person_name, c.name) AS who "
            "FROM deals d JOIN contacts c ON c.id = d.contact_id "
            "WHERE d.meeting_at IS NOT NULL AND d.meeting_at >= datetime('now','-1 day') "
            "ORDER BY d.meeting_at LIMIT 25"
        ).fetchall()
        # account_id и метка аккаунта — чтобы в ленте было видно, КТО сделал (раньше
        # поле молча терялось, и «вступил/отправил» выглядело как действие ниоткуда).
        evs = conn.execute(
            "SELECT e.id, e.type, e.level, e.title, e.text, e.contact_id, e.campaign_id, "
            "e.account_id, e.ts, a.label AS account "
            "FROM events e LEFT JOIN accounts a ON a.id=e.account_id "
            "ORDER BY e.id DESC LIMIT 40"
        ).fetchall()
    # Входящее пишется в базу ДВАЖДЫ: строкой в messages и событием 'reply'
    # (см. channels/telegram._record_incoming) — и лента показывала каждый ответ
    # парой одинаковых строк подряд. Сырое сообщение прячем: событие несёт то же
    # самое плюс аккаунт и «глазок» с полной карточкой.
    from datetime import datetime as _dt

    def _sec(ts: str | None):
        for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return _dt.strptime((ts or "")[:19], f)
            except ValueError:
                continue
        return None

    replies = [(e["contact_id"], _sec(e["ts"])) for e in evs if e["type"] == "reply"]

    def _dup(m) -> bool:
        t = _sec(m["ts"])
        return any(cid == m["contact_id"] and t and ets and abs((t - ets).total_seconds()) <= 5
                   for cid, ets in replies)

    items = [{"type": "msg", "text": m["text"], "who": m["who"], "ts": m["ts"],
              "contact_id": m["contact_id"]} for m in msgs if not _dup(m)]
    items += [{"type": "meeting", "text": "назначена встреча", "who": m["who"],
               "ts": m["meeting_at"], "contact_id": m["contact_id"]} for m in meets]
    items += [{"type": "event", "id": e["id"], "event_type": e["type"], "level": e["level"],
               "title": e["title"], "text": e["text"], "contact_id": e["contact_id"],
               "campaign_id": e["campaign_id"], "account_id": e["account_id"],
               "account": e["account"], "ts": e["ts"]} for e in evs]
    items.sort(key=lambda x: x["ts"] or "", reverse=True)
    return JSONResponse({"items": items})


@app.get("/api/event/{eid}")
def event_detail(eid: int) -> JSONResponse:
    """Полная карточка события для «глазка» в колокольчике.

    В ленте строка обрезана до одной строки и не отвечает на главные вопросы: КТО это
    сделал, КОМУ и ЧТО именно ушло. Здесь собираем полный текст плюс контекст вокруг:
    аккаунт-исполнитель, контакт, кампания, реальная переписка и что этот аккаунт
    делал рядом по времени (вступления, отправки).
    """
    database.init_db()
    with database.get_conn() as conn:
        e = conn.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()
        if not e:
            return JSONResponse({"error": "событие не найдено"}, status_code=404)
        e = dict(e)
        out: dict = {"id": e["id"], "type": e["type"], "level": e["level"],
                     "title": e["title"], "text": e["text"], "ts": e["ts"]}

        if e.get("account_id"):
            a = conn.execute("SELECT id, label, phone, username, tg_name, status, country "
                             "FROM accounts WHERE id=?", (e["account_id"],)).fetchone()
            out["account"] = dict(a) if a else {"id": e["account_id"], "label": "аккаунт удалён"}
        if e.get("campaign_id"):
            c = conn.execute("SELECT id, name, product, status FROM campaigns WHERE id=?",
                             (e["campaign_id"],)).fetchone()
            out["campaign"] = dict(c) if c else None
        if e.get("contact_id"):
            c = conn.execute(
                "SELECT id, name, person_name, username, phone, agency, city, status, tags, "
                "segment, niche, offer FROM contacts WHERE id=?", (e["contact_id"],)).fetchone()
            out["contact"] = dict(c) if c else None
            # ЧТО именно ушло человеку и что он ответил — с указанием аккаунта-отправителя
            out["messages"] = [dict(m) for m in conn.execute(
                "SELECT m.direction, m.text, m.ts, a.label AS account "
                "FROM messages m LEFT JOIN accounts a ON a.id=m.account_id "
                "WHERE m.contact_id=? ORDER BY m.id DESC LIMIT 12", (e["contact_id"],))][::-1]

        # Чем занимался этот аккаунт вокруг события: куда вступил и кому отправил.
        if e.get("account_id"):
            out["joined"] = [dict(r) for r in conn.execute(
                "SELECT ch.title, ch.username, ac.joined_at "
                "FROM account_chats ac JOIN chats ch ON ch.id=ac.chat_id "
                "WHERE ac.account_id=? ORDER BY ac.joined_at DESC LIMIT 10",
                (e["account_id"],))]
            out["sent"] = [dict(r) for r in conn.execute(
                "SELECT l.status, l.detail, l.ts, COALESCE(c.person_name, c.name) AS who, "
                "c.id AS contact_id FROM campaign_logs l "
                "LEFT JOIN contacts c ON c.id=l.contact_id "
                "WHERE l.account_id=? ORDER BY l.id DESC LIMIT 10", (e["account_id"],))]
        elif e.get("campaign_id"):
            out["sent"] = [dict(r) for r in conn.execute(
                "SELECT l.status, l.detail, l.ts, COALESCE(c.person_name, c.name) AS who, "
                "c.id AS contact_id, a.label AS account FROM campaign_logs l "
                "LEFT JOIN contacts c ON c.id=l.contact_id "
                "LEFT JOIN accounts a ON a.id=l.account_id "
                "WHERE l.campaign_id=? ORDER BY l.id DESC LIMIT 10", (e["campaign_id"],))]
    return JSONResponse(out)


# ---- CRM / Контакты ------------------------------------------------------- #
@app.get("/api/contacts")
def contacts(trash: int = 0) -> JSONResponse:
    """trash=1 — показать КОРЗИНУ (contacts.deleted_at IS NOT NULL) вместо активной базы.
    По умолчанию удалённые не возвращаются: активные списки/таблицы их просто не видят,
    как будто их нет, хотя карточка ещё жива и её можно вернуть."""
    database.init_db()
    cond = "c.deleted_at IS NOT NULL" if trash else "c.deleted_at IS NULL"
    order = "c.deleted_at DESC" if trash else "(last_ts IS NULL), last_ts DESC, c.id DESC"
    with database.get_conn() as conn:
        rows = conn.execute(
            f"""
            SELECT c.id, c.name, c.person_name, c.person_role, c.username, c.phone, c.wa_phone,
                   c.city, c.agency, c.tags, c.notes, c.status, c.has_tg, c.has_wa,
                   c.preferred_channel, c.pipeline_id, c.company_id, c.updated_at,
                   c.specialization, c.hook, c.enriched_at, c.source, c.created_at, c.email,
                   c.deleted_at, c.site, c.parse_priority, c.tg_chat_role,
                   -- Пробив и сверка личности. Без этих полей список врал: has_tg
                   -- отдавался, а tg_user_id/tg_checked_at нет, и «пробито 0» на
                   -- экране означало лишь «колонку не выбрали», а не пустую базу.
                   -- name_match/tg_name нужны колонке «Личность» (сверка «тот ли
                   -- человек за ником», channels/name_check).
                   c.tg_user_id, c.tg_checked_at, c.tg_name, c.name_match,
                   -- Свой тест-номер: по нему кнопка «🧪 Тест» шлёт вместо клиентов, и
                   -- для него же сняты ночные ограничения. Без флага в списке отличить
                   -- свой номер от лида можно было только в карточке.
                   c.is_test,
                   co.name AS company_name,
                   (SELECT COUNT(*) FROM messages m WHERE m.contact_id = c.id) AS msg_count,
                   (SELECT MAX(ts) FROM messages m WHERE m.contact_id = c.id) AS last_ts
            FROM contacts c
            LEFT JOIN companies co ON co.id = c.company_id
            WHERE {cond}
            ORDER BY {order}
            """
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r); d["tags"] = _split_tags(d.get("tags")); out.append(d)
    return JSONResponse(out)


def _avatar_path(tg_user_id) -> Path:
    """Путь к фото человека (одно на tg_user_id). Тот же файл пишет парсер и читает vision."""
    return AVATAR_DIR / f"{tg_user_id}.jpg"


@app.get("/api/contact/{contact_id}/photo")
def contact_photo(contact_id: int):
    """Отдаёт аватар человека (скачан парсером). Нет — 404 (карточка покажет плейсхолдер)."""
    with database.get_conn() as conn:
        row = conn.execute("SELECT tg_user_id FROM contacts WHERE id=?", (contact_id,)).fetchone()
    if not row or not row["tg_user_id"]:
        return JSONResponse({"error": "нет фото"}, status_code=404)
    path = _avatar_path(row["tg_user_id"])
    if not path.exists() or path.stat().st_size == 0:
        return JSONResponse({"error": "нет фото"}, status_code=404)
    return FileResponse(path, media_type="image/jpeg")


@app.get("/api/contact/{contact_id}")
def contact_detail(contact_id: int) -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        row = conn.execute("SELECT * FROM contacts WHERE id = ?", (contact_id,)).fetchone()
        if row is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        # database.get_history() отдаёт только direction/text/intent/ts — этого хватает
        # агенту (ему НЕ нужно знать, какой именно аккаунт писал), но не оператору в
        # «Диалогах»: он смотрит на переписку и не может понять, с какого номера ушло
        # каждое сообщение, если по контакту работало несколько аккаунтов команды.
        # Отдельный запрос здесь, а не правка get_history — её читает и agent/agent.py.
        history = [dict(m) for m in conn.execute(
            "SELECT m.id, m.direction, m.text, m.intent, m.ts, m.account_id, m.tg_msg_id, "
            "m.delivered_at, m.media_path, m.media_name, m.media_mime, "
            "COALESCE(a.label, a.username, a.phone) AS account_label "
            "FROM messages m LEFT JOIN accounts a ON a.id = m.account_id "
            "WHERE m.contact_id = ? ORDER BY m.id", (contact_id,)).fetchall()]
        # Пометка «не доставлено» — только для записей ПОСЛЕ того, как id вообще стали
        # сохраняться. До этого пустой tg_msg_id стоит у каждого исходящего и ничего
        # не значит: Олег Дьяконов 21.08 ОТВЕТИЛ на три сообщения без id, то есть они
        # дошли. Считать их недоставленными — врать оператору о собственной переписке.
        first_id_ts = conn.execute(
            "SELECT MIN(ts) t FROM messages WHERE direction='out' "
            "AND COALESCE(tg_msg_id,'')<>''").fetchone()["t"]
        # delivered_at без tg_msg_id — доставка подтверждена иначе (например, питч после
        # стука, записанный до 30.09.2026 без id: человек на него ответил).
        for m in history:
            m["undelivered"] = bool(
                m["direction"] == "out" and not (m.get("tg_msg_id") or "")
                and not m.get("delivered_at")
                and first_id_ts and str(m.get("ts") or "") >= str(first_id_ts))
        deal = conn.execute("SELECT * FROM deals WHERE contact_id = ? ORDER BY id DESC LIMIT 1", (contact_id,)).fetchone()
        camp = database.get_contact_campaign(conn, contact_id)
        paused = bool(camp) and conn.execute(
            "SELECT 1 FROM campaign_paused_contacts WHERE campaign_id=? AND contact_id=?",
            (camp["id"], contact_id)).fetchone() is not None
        comp = None
        if row["company_id"]:
            comp = conn.execute("SELECT id, name FROM companies WHERE id=?", (row["company_id"],)).fetchone()
        # источник — чат, где найден (карточка человека: «в каком чате найден»).
        # NB: chat_hits.chat_id — КАТАЛОЖНЫЙ (chats.id), а tg_user_posts.chat_id — сырой
        # telegram-id (chats.tg_chat_id). JOIN'ы разные, не перепутать.
        src = conn.execute(
            "SELECT c.id AS chat_id, h.chat_title, c.username AS chat_username, c.link AS chat_link "
            "FROM chat_hits h LEFT JOIN chats c ON c.id=h.chat_id "
            "WHERE h.contact_id=? ORDER BY h.id DESC LIMIT 1", (contact_id,)
        ).fetchone()
        if not src or src["chat_id"] is None:
            src = conn.execute(
                "SELECT c.id AS chat_id, p.chat_title, c.username AS chat_username, c.link AS chat_link "
                "FROM tg_user_posts p LEFT JOIN chats c ON c.tg_chat_id=p.chat_id "
                "WHERE p.contact_id=? ORDER BY p.id DESC LIMIT 1", (contact_id,)
            ).fetchone()
    d = dict(row); d["tags"] = _split_tags(d.get("tags"))
    d["company_name"] = comp["name"] if comp else None
    d["history"] = history; d["deal"] = dict(deal) if deal else None
    d["campaign_id"] = camp["id"] if camp else None
    d["campaign_name"] = camp["name"] if camp else None
    d["bot_paused"] = paused
    # has_photo — авторитетно по файлу (флаг в БД мог отстать/файл могли удалить)
    d["has_photo"] = bool(d.get("tg_user_id")) and _avatar_path(d.get("tg_user_id")).exists()
    if src:
        d["source_chat_id"] = src["chat_id"]
        d["source_chat_title"] = src["chat_title"]
        d["source_chat_link"] = (f"https://t.me/{src['chat_username']}" if src["chat_username"]
                                  else src["chat_link"])
    return JSONResponse(d)


@app.get("/api/message-media/{message_id}")
def message_media(message_id: int, inline: int = 0) -> FileResponse:
    """Отдать только вложение, принадлежащее известному сообщению из БД."""
    database.init_db()
    with database.get_conn() as conn:
        row = conn.execute("SELECT media_path, media_name, media_mime FROM messages WHERE id=?", (message_id,)).fetchone()
    if not row or not row["media_path"]:
        raise HTTPException(status_code=404, detail="вложение не найдено")
    path = (MESSAGE_MEDIA_DIR / Path(row["media_path"]).name).resolve()
    try:
        path.relative_to(MESSAGE_MEDIA_DIR.resolve())
    except ValueError:
        raise HTTPException(status_code=404, detail="вложение не найдено")
    if not path.is_file():
        raise HTTPException(status_code=404, detail="вложение не найдено")
    return FileResponse(path, media_type=row["media_mime"] or "application/octet-stream",
                        filename=None if inline else (row["media_name"] or path.name))


@app.post("/api/contact/{contact_id}/tags")
def set_tags(contact_id: int, payload: dict = Body(...)) -> JSONResponse:
    tags = payload.get("tags", [])
    if isinstance(tags, list):
        tags = ",".join(t.strip() for t in tags if t.strip())
    with database.get_conn() as conn:
        conn.execute("UPDATE contacts SET tags = ?, updated_at = datetime('now') WHERE id = ?", (tags, contact_id))
    return JSONResponse({"ok": True, "tags": _split_tags(tags)})


@app.post("/api/contacts/bulk-tag")
def bulk_tag(payload: dict = Body(...)) -> JSONResponse:
    """Добавить тег списку контактов (выбор аудитории кампании из CRM)."""
    ids = payload.get("ids") or []
    tag = (payload.get("tag") or "").strip()
    if not ids or not tag:
        return JSONResponse({"error": "нужны ids и tag"}, status_code=400)
    updated = 0
    with database.get_conn() as conn:
        for cid in ids:
            row = conn.execute("SELECT tags FROM contacts WHERE id = ?", (cid,)).fetchone()
            if not row:
                continue
            cur = [t.strip() for t in (row["tags"] or "").split(",") if t.strip()]
            if tag not in cur:
                cur.append(tag)
            conn.execute(
                "UPDATE contacts SET tags = ?, updated_at = datetime('now') WHERE id = ?",
                (",".join(cur), cid),
            )
            updated += 1
    return JSONResponse({"ok": True, "updated": updated, "tag": tag})


@app.post("/api/contact/{contact_id}/status")
def set_status(contact_id: int, payload: dict = Body(...)) -> JSONResponse:
    status = payload.get("status", "")
    if status not in FUNNEL_KEYS:
        return JSONResponse({"error": "bad status"}, status_code=400)
    with database.get_conn() as conn:
        database.set_status(conn, contact_id, status)
    return JSONResponse({"ok": True, "status": status})


@app.post("/api/contact/{contact_id}/hot")
def contact_mark_hot(contact_id: int) -> JSONResponse:
    """Отметить контакт горячим лидом руками и отправить владельцу то же уведомление,
    что шлёт агент (notify.notify_hot).

    Нужно для лидов, которых агент упустил: 13.10.2026 «+» Владимира и просьба
    Екатерины «пришлите подробности» в 9407 не дошли до Василия из-за ошибки в
    признаке кампании со своим стуком (исправлено в 834c19e)."""
    with database.get_conn() as conn:
        if not conn.execute("SELECT 1 FROM contacts WHERE id=?", (contact_id,)).fetchone():
            return JSONResponse({"error": "контакт не найден"}, status_code=404)
        camp = database.get_contact_campaign(conn, contact_id)
        last_in = conn.execute(
            "SELECT text FROM messages WHERE contact_id=? AND direction='in' "
            "ORDER BY id DESC LIMIT 1", (contact_id,)).fetchone()
        conn.execute("UPDATE contacts SET hot_since=datetime('now'), "
                     "lead_since=COALESCE(lead_since, datetime('now')) WHERE id=?",
                     (contact_id,))
    import asyncio
    from channels import notify
    asyncio.run(notify.notify_hot(contact_id, last_in["text"] if last_in else None,
                                  camp["id"] if camp else None))
    return JSONResponse({"ok": True, "campaign_id": camp["id"] if camp else None})


# ---- Воронки (как в Битрикс) ---------------------------------------------- #
@app.get("/api/pipelines")
def pipelines_list() -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(f"SELECT * FROM pipelines ORDER BY {database.PIPELINE_ORDER}").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["stages"] = json.loads(d.get("stages") or "[]")
            except (TypeError, ValueError):
                d["stages"] = []
            d["count"] = conn.execute(
                "SELECT COUNT(*) c FROM contacts WHERE pipeline_id=? OR (pipeline_id IS NULL AND ?=1)",
                (r["id"], 1 if r["is_default"] else 0),
            ).fetchone()["c"]
            out.append(d)
    return JSONResponse(out)


@app.post("/api/pipelines")
def pipelines_create(payload: dict = Body(...)) -> JSONResponse:
    name = (payload.get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "нужно название воронки"}, status_code=400)
    stages = payload.get("stages")
    if not stages:
        # дефолтный набор стадий продаж
        stages = [
            {"key": "new", "label": "Новые"}, {"key": "messaged", "label": "Написано"},
            {"key": "in_dialog", "label": "В диалоге"}, {"key": "meeting_set", "label": "Встреча назначена"},
            {"key": "won", "label": "Сделка"}, {"key": "lost", "label": "Отказ"},
        ]
    with database.get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO pipelines (name, product, project_id, stages) VALUES (?,?,?,?)",
            (name, payload.get("product") or None, payload.get("project_id") or None,
             json.dumps(stages, ensure_ascii=False)),
        )
    return JSONResponse({"ok": True, "id": cur.lastrowid})


@app.post("/api/pipelines/order")
def pipelines_order(payload: dict = Body(...)) -> JSONResponse:
    """Новый порядок воронок: {"ids": [5, 11, 10, ...]} — сверху вниз. Воронки, не
    попавшие в список, встают в конец в прежнем порядке."""
    ids = [int(x) for x in (payload.get("ids") or []) if str(x).isdigit()]
    with database.get_conn() as conn:
        rest = [r["id"] for r in conn.execute(
            f"SELECT id FROM pipelines ORDER BY {database.PIPELINE_ORDER}") if r["id"] not in ids]
        for i, pid in enumerate(ids + rest):
            conn.execute("UPDATE pipelines SET sort_order=? WHERE id=?", (i, pid))
    return JSONResponse({"ok": True})


@app.post("/api/pipeline/{pid}/update")
def pipelines_update(pid: int, payload: dict = Body(...)) -> JSONResponse:
    """Переименовать воронку и/или переписать её этапы.

    Этапы задавались только при создании: переименовать, добавить или убрать шаг
    было нельзя — приходилось заводить воронку заново и терять привязанные сделки.

    Этап, в котором ещё стоят сделки, молча не удаляем: сначала показываем, сколько
    их и где они, — иначе сделки провалились бы в несуществующую стадию и пропали
    из доски. С `force` переносим такие сделки в первый оставшийся этап.
    """
    with database.get_conn() as conn:
        row = conn.execute("SELECT stages FROM pipelines WHERE id=?", (pid,)).fetchone()
        if not row:
            return JSONResponse({"error": "воронка не найдена"}, status_code=404)
        try:
            old = json.loads(row["stages"] or "[]")
        except Exception:  # noqa: BLE001
            old = []
        sets, vals = [], []
        if payload.get("name"):
            sets.append("name=?"); vals.append(payload["name"].strip())
        if payload.get("product") is not None:
            sets.append("product=?"); vals.append(payload.get("product") or None)

        stages = payload.get("stages")
        if stages is not None:
            clean = []
            seen = set()
            for s in stages:
                key = (s.get("key") or "").strip()
                label = (s.get("label") or "").strip()
                if not key or not label or key in seen:
                    continue
                seen.add(key)
                clean.append({"key": key, "label": label})
            if not clean:
                return JSONResponse({"error": "нужен хотя бы один этап"}, status_code=400)
            gone = [s for s in old if s.get("key") not in seen]
            if gone:
                qs = ",".join("?" for _ in gone)
                busy = conn.execute(
                    f"SELECT stage, COUNT(*) c FROM deals WHERE COALESCE(pipeline_id,"
                    f"(SELECT id FROM pipelines WHERE is_default=1))=? AND stage IN ({qs}) "
                    f"GROUP BY stage", (pid, *[s["key"] for s in gone])).fetchall()
                busy = [dict(b) for b in busy if b["c"]]
                if busy and not payload.get("force"):
                    names = {s["key"]: s.get("label", s["key"]) for s in old}
                    return JSONResponse({
                        "needs_confirm": True,
                        "warn": "В удаляемых этапах ещё есть сделки:\n"
                                + "\n".join(f"• {names.get(b['stage'], b['stage'])}: {b['c']}"
                                            for b in busy)
                                + f"\n\nОни переедут в «{clean[0]['label']}». Продолжить?"}, status_code=200)
                if busy:
                    conn.execute(
                        f"UPDATE deals SET stage=? WHERE COALESCE(pipeline_id,"
                        f"(SELECT id FROM pipelines WHERE is_default=1))=? AND stage IN ({qs})",
                        (clean[0]["key"], pid, *[s["key"] for s in gone]))
            sets.append("stages=?"); vals.append(json.dumps(clean, ensure_ascii=False))

        if not sets:
            return JSONResponse({"ok": True})
        vals.append(pid)
        conn.execute(f"UPDATE pipelines SET {', '.join(sets)} WHERE id=?", vals)
    return JSONResponse({"ok": True})


def _bulk_ids(payload: dict) -> list[int]:
    # мусор в списке пропускаем молча: один кривой id из фронта не должен ронять
    # удаление всей пачки пятисоткой, из которой в браузере видно только «SyntaxError»
    out: list[int] = []
    for x in (payload.get("ids") or []):
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            continue
    return out


@app.post("/api/deals/bulk-delete")
def deals_bulk_delete(payload: dict = Body(...)) -> JSONResponse:
    """Удалить выбранные сделки. Контакты и переписка не трогаются — уходит только
    карточка сделки, чтобы вычистить воронку от мусора."""
    ids = _bulk_ids(payload)
    if not ids:
        return JSONResponse({"error": "не выбрано ни одной сделки"}, status_code=400)
    qs = ",".join("?" for _ in ids)
    with database.get_conn() as conn:
        n = conn.execute(f"SELECT COUNT(*) c FROM deals WHERE id IN ({qs})", ids).fetchone()["c"]
        conn.execute(f"DELETE FROM deals WHERE id IN ({qs})", ids)
    return JSONResponse({"ok": True, "deleted": n})


@app.post("/api/contacts/bulk-delete")
def contacts_bulk_delete(payload: dict = Body(...)) -> JSONResponse:
    """Переносит выбранные контакты в корзину — ничего не стирает физически.

    Раньше это была необратимая операция: один клик по «выделить всё» на
    отфильтрованной таблице сносил ВСЮ базу вместе со сделками и перепиской без
    возможности передумать (заголовок отмечал галочкой все строки под текущим
    фильтром, а не только видимую страницу — на 1713 контактах это было бы 1713
    трупов одним нажатием). Теперь контакт просто помечается deleted_at и пропадает
    из активных списков и из рассылки/пробива (см. фильтр в channels/campaign_send
    ._audience и channels/phone_resolve._targets), а вернуть его можно из «Корзины»
    в один клик. Настоящее уничтожение — только через /api/contacts/purge, и только
    для того, что уже здесь."""
    ids = _bulk_ids(payload)
    if not ids:
        return JSONResponse({"error": "не выбрано ни одного контакта"}, status_code=400)
    qs = ",".join("?" for _ in ids)
    with database.get_conn() as conn:
        n = conn.execute(
            f"SELECT COUNT(*) c FROM contacts WHERE id IN ({qs}) AND deleted_at IS NULL", ids
        ).fetchone()["c"]
        conn.execute(f"UPDATE contacts SET deleted_at=datetime('now') WHERE id IN ({qs})", ids)
        # Уже поставленные в очередь первые сообщения — снимаем сразу, а не ждём
        # следующего фонового прохода: иначе контакт лежит в корзине, а письмо ему
        # всё равно уходит из ранее собранной очереди.
        conn.execute(f"DELETE FROM opener_queue WHERE contact_id IN ({qs})", ids)
    return JSONResponse({"ok": True, "deleted": n})


@app.post("/api/contacts/restore")
def contacts_restore(payload: dict = Body(...)) -> JSONResponse:
    """Возвращает контакты из корзины: снимает deleted_at, карточка снова видна и
    участвует в рассылке/пробиве на общих основаниях."""
    ids = _bulk_ids(payload)
    if not ids:
        return JSONResponse({"error": "не выбрано ни одного контакта"}, status_code=400)
    qs = ",".join("?" for _ in ids)
    with database.get_conn() as conn:
        n = conn.execute(
            f"SELECT COUNT(*) c FROM contacts WHERE id IN ({qs}) AND deleted_at IS NOT NULL", ids
        ).fetchone()["c"]
        conn.execute(f"UPDATE contacts SET deleted_at=NULL WHERE id IN ({qs})", ids)
    return JSONResponse({"ok": True, "restored": n})


@app.post("/api/contacts/purge")
def contacts_purge(payload: dict = Body(...)) -> JSONResponse:
    """Окончательно стирает контакты — ТОЛЬКО те, что уже в корзине (deleted_at не
    NULL). Позвать эту ручку напрямую по живому контакту и снести его в обход
    корзины нельзя — сначала /bulk-delete, потом уже отсюда."""
    ids = _bulk_ids(payload)
    if not ids:
        return JSONResponse({"error": "не выбрано ни одного контакта"}, status_code=400)
    qs = ",".join("?" for _ in ids)
    with database.get_conn() as conn:
        trashed = [r["id"] for r in conn.execute(
            f"SELECT id FROM contacts WHERE id IN ({qs}) AND deleted_at IS NOT NULL", ids
        ).fetchall()]
        if not trashed:
            return JSONResponse({"error": "среди выбранных нет ничего в корзине"}, status_code=400)
        qs2 = ",".join("?" for _ in trashed)
        with_deals = conn.execute(
            f"SELECT COUNT(*) c FROM deals WHERE contact_id IN ({qs2})", trashed).fetchone()["c"]
        if with_deals and not payload.get("force"):
            return JSONResponse({"needs_confirm": True,
                                 "warn": f"По контактам из корзины есть сделок: {with_deals}. "
                                         f"Они удалятся вместе с контактами БЕЗВОЗВРАТНО. Продолжить?"})
        n = len(trashed)
        conn.execute(f"DELETE FROM deals WHERE contact_id IN ({qs2})", trashed)
        conn.execute(f"DELETE FROM messages WHERE contact_id IN ({qs2})", trashed)
        conn.execute(f"DELETE FROM campaign_contacts WHERE contact_id IN ({qs2})", trashed)
        conn.execute(f"DELETE FROM opener_queue WHERE contact_id IN ({qs2})", trashed)
        for t in ("campaign_paused_contacts", "campaign_logs", "inbox_items", "tg_user_posts"):
            conn.execute(f"DELETE FROM {t} WHERE contact_id IN ({qs2})", trashed)
        conn.execute(f"UPDATE events SET contact_id=NULL WHERE contact_id IN ({qs2})", trashed)
        conn.execute(f"UPDATE chat_hits SET contact_id=NULL, status='new' "
                     f"WHERE contact_id IN ({qs2})", trashed)
        conn.execute(f"DELETE FROM contacts WHERE id IN ({qs2})", trashed)
    return JSONResponse({"ok": True, "deleted": n})


@app.post("/api/companies/bulk-delete")
def companies_bulk_delete(payload: dict = Body(...)) -> JSONResponse:
    """Удалить компании. Контакты не удаляем — только отвязываем: человек остаётся
    в базе, даже если юрлицо оказалось мусором из импорта."""
    ids = _bulk_ids(payload)
    if not ids:
        return JSONResponse({"error": "не выбрано ни одной компании"}, status_code=400)
    qs = ",".join("?" for _ in ids)
    with database.get_conn() as conn:
        n = conn.execute(f"SELECT COUNT(*) c FROM companies WHERE id IN ({qs})", ids).fetchone()["c"]
        freed = conn.execute(f"SELECT COUNT(*) c FROM contacts WHERE company_id IN ({qs})",
                             ids).fetchone()["c"]
        conn.execute(f"UPDATE contacts SET company_id=NULL WHERE company_id IN ({qs})", ids)
        conn.execute(f"UPDATE deals SET company_id=NULL WHERE company_id IN ({qs})", ids)
        conn.execute(f"DELETE FROM companies WHERE id IN ({qs})", ids)
    return JSONResponse({"ok": True, "deleted": n, "contacts_kept": freed})


@app.get("/api/chatscan/status")
def chatscan_status() -> JSONResponse:
    """Отдельный тумблер сканирования ЧАТОВ по ключам.

    Слушатель делает два разных дела: ловит ответы клиентов в личке (переписка
    кампании) и ищет ключи в чатах (лидген). Раньше их глушил один выключатель, и
    остановка мониторинга чатов заодно обрывала ответы живых людей."""
    database.init_db()
    with database.get_conn() as conn:
        return JSONResponse({
            "enabled": database.get_setting(conn, "chatscan_enabled", "on") != "off"})


@app.post("/api/chatscan/toggle")
def chatscan_toggle(payload: dict = Body(...)) -> JSONResponse:
    with database.get_conn() as conn:
        database.set_setting(conn, "chatscan_enabled",
                             "on" if payload.get("enabled") else "off")
    return JSONResponse({"ok": True, "enabled": bool(payload.get("enabled"))})


@app.post("/api/pipeline/{pid}/delete")
def pipelines_delete(pid: int) -> JSONResponse:
    with database.get_conn() as conn:
        row = conn.execute("SELECT is_default FROM pipelines WHERE id=?", (pid,)).fetchone()
        if row and row["is_default"]:
            return JSONResponse({"error": "нельзя удалить основную воронку"}, status_code=400)
        conn.execute("DELETE FROM pipelines WHERE id=?", (pid,))
        conn.execute("UPDATE contacts SET pipeline_id=NULL WHERE pipeline_id=?", (pid,))
    return JSONResponse({"ok": True})


@app.post("/api/contact/{contact_id}/move")
def contact_move(contact_id: int, payload: dict = Body(...)) -> JSONResponse:
    """Перемещение лида: смена стадии и/или воронки (продукта)."""
    stage = payload.get("stage")
    pid = payload.get("pipeline_id", "keep")
    with database.get_conn() as conn:
        if pid != "keep":
            conn.execute("UPDATE contacts SET pipeline_id=?, updated_at=datetime('now') WHERE id=?",
                         (pid or None, contact_id))
        if stage:
            conn.execute("UPDATE contacts SET status=?, updated_at=datetime('now') WHERE id=?",
                         (stage, contact_id))
    return JSONResponse({"ok": True})


# ---- Компании (юрлица) ---------------------------------------------------- #
_COMPANY_FIELDS = ("name", "company_type", "city", "phone", "site", "email", "vk",
                   "address", "inn", "ogrn", "founders", "tags", "notes", "status")


@app.get("/api/companies")
def companies_list(q: str | None = None, city: str | None = None) -> JSONResponse:
    database.init_db()
    where, params = "1=1", []
    if q:
        where += " AND (co.name LIKE ? OR co.inn LIKE ? OR co.phone LIKE ?)"
        params += [f"%{q}%", f"%{q}%", f"%{q}%"]
    if city:
        where += " AND co.city = ?"
        params.append(city)
    with database.get_conn() as conn:
        rows = conn.execute(
            f"""SELECT co.*,
                   (SELECT COUNT(*) FROM contacts c WHERE c.company_id=co.id) AS contacts_count,
                   (SELECT COUNT(*) FROM deals d WHERE d.company_id=co.id) AS deals_count
                FROM companies co WHERE {where} ORDER BY co.name""",
            params,
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r); d["tags"] = _split_tags(d.get("tags")); out.append(d)
    return JSONResponse(out)


@app.get("/api/company/{cid}")
def company_detail(cid: int) -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        row = conn.execute("SELECT * FROM companies WHERE id=?", (cid,)).fetchone()
        if not row:
            return JSONResponse({"error": "not found"}, status_code=404)
        contacts = conn.execute(
            "SELECT id, name, person_name, person_role, phone, username, status, has_tg, has_wa "
            "FROM contacts WHERE company_id=? ORDER BY id", (cid,)
        ).fetchall()
        deals = conn.execute(
            "SELECT id, title, stage, product, amount, pipeline_id FROM deals WHERE company_id=? ORDER BY id DESC",
            (cid,)
        ).fetchall()
    d = dict(row); d["tags"] = _split_tags(d.get("tags"))
    d["contacts"] = [dict(c) for c in contacts]
    d["deals"] = [dict(x) for x in deals]
    return JSONResponse(d)


@app.post("/api/companies")
def company_create(payload: dict = Body(...)) -> JSONResponse:
    f = {k: (payload.get(k) or None) for k in _COMPANY_FIELDS}
    if not f["name"]:
        return JSONResponse({"error": "нужно название компании"}, status_code=400)
    f["company_type"] = f["company_type"] or "ООО"
    f["status"] = f["status"] or "active"
    cols = ",".join(_COMPANY_FIELDS)
    ph = ",".join("?" for _ in _COMPANY_FIELDS)
    with database.get_conn() as conn:
        cur = conn.execute(f"INSERT INTO companies ({cols}) VALUES ({ph})",
                           [f[k] for k in _COMPANY_FIELDS])
    return JSONResponse({"ok": True, "id": cur.lastrowid})


@app.post("/api/company/{cid}/update")
def company_update(cid: int, payload: dict = Body(...)) -> JSONResponse:
    sets, vals = [], []
    for k in _COMPANY_FIELDS:
        if k in payload:
            sets.append(f"{k}=?"); vals.append(payload.get(k) or None)
    if not sets:
        return JSONResponse({"ok": True})
    vals.append(cid)
    with database.get_conn() as conn:
        conn.execute(f"UPDATE companies SET {', '.join(sets)} WHERE id=?", vals)
    return JSONResponse({"ok": True})


@app.post("/api/company/{cid}/delete")
def company_delete(cid: int) -> JSONResponse:
    with database.get_conn() as conn:
        conn.execute("UPDATE contacts SET company_id=NULL WHERE company_id=?", (cid,))
        conn.execute("UPDATE deals SET company_id=NULL WHERE company_id=?", (cid,))
        conn.execute("DELETE FROM companies WHERE id=?", (cid,))
    return JSONResponse({"ok": True})


# ---- Контакты (физлица): создание/правка ---------------------------------- #
_CONTACT_EDIT_FIELDS = ("name", "person_name", "person_role", "phone", "username",
                        "wa_phone", "city", "company_id", "specialization", "tags",
                        "notes", "agent_context", "preferred_channel")


@app.post("/api/contact/{contact_id}/test_flag")
def contact_test_flag(contact_id: int, payload: dict = Body(default={})) -> JSONResponse:
    """Пометить контакт «тестовым» (или снять пометку).

    Свои номера владельца попадают в базу теми же путями, что и лиды: парсингом
    чатов, импортом, ручным добавлением. Дальше их берёт боевая рассылка и
    дожим, а в статистике кампании они идут наравне с живыми людьми — портят
    конверсию и заставляют разбирать «почему бот написал мне самому».

    is_test=1 решает и то, и другое: _audience берёт такие контакты ТОЛЬКО для
    кнопки «Тест», а счётчики аудитории их не считают.
    """
    on = 1 if payload.get("is_test", True) else 0
    with database.get_conn() as conn:
        row = conn.execute("SELECT id FROM contacts WHERE id=?", (contact_id,)).fetchone()
        if not row:
            return JSONResponse({"error": "контакт не найден"}, status_code=404)
        conn.execute("UPDATE contacts SET is_test=?, updated_at=datetime('now') WHERE id=?",
                     (on, contact_id))
        # Тестовый контакт не должен оставаться в очереди боевой кампании: пока
        # он там, планировщик продолжит считать его «ждущим ответа» и дожимать.
        if on:
            conn.execute("DELETE FROM opener_queue WHERE contact_id=?", (contact_id,))
    return JSONResponse({"ok": True, "id": contact_id, "is_test": bool(on)})


@app.post("/api/contacts/create")
def contact_create(payload: dict = Body(...)) -> JSONResponse:
    name = (payload.get("person_name") or payload.get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "нужно имя контакта"}, status_code=400)
    f = {k: (payload.get(k) or None) for k in _CONTACT_EDIT_FIELDS}
    f["name"] = f["name"] or name
    cols = ["source", *(_CONTACT_EDIT_FIELDS)]
    ph = ",".join("?" for _ in cols)
    with database.get_conn() as conn:
        cur = conn.execute(f"INSERT INTO contacts ({','.join(cols)}) VALUES ({ph})",
                           ["manual", *[f[k] for k in _CONTACT_EDIT_FIELDS]])
    return JSONResponse({"ok": True, "id": cur.lastrowid})


@app.post("/api/contact/{contact_id}/update")
def contact_update(contact_id: int, payload: dict = Body(...)) -> JSONResponse:
    sets, vals = [], []
    for k in _CONTACT_EDIT_FIELDS:
        if k in payload:
            v = payload.get(k)
            if k == "company_id":
                v = v or None
            else:
                v = v if (v is not None and v != "") else None
            sets.append(f"{k}=?"); vals.append(v)
    if not sets:
        return JSONResponse({"ok": True})
    # Поправили ник или имя — прежний вердикт «не тот человек» больше не про этот
    # контакт: рассылка его отбрасывает, и без сброса он не вернулся бы в очередь никогда.
    if any(k in payload for k in ("username", "name", "person_name")):
        sets.append("name_match=NULL")
    vals.append(contact_id)
    with database.get_conn() as conn:
        conn.execute(f"UPDATE contacts SET {', '.join(sets)}, updated_at=datetime('now') WHERE id=?", vals)
    return JSONResponse({"ok": True})


# ---- Сделки (воронка Битрикс) --------------------------------------------- #
@app.get("/api/deals")
def deals_list(pipeline_id: int | None = None, archived: int = 0) -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        pid = pipeline_id or database.get_default_pipeline_id(conn)
        rows = conn.execute(
            """SELECT d.*, co.name AS company_name, c.person_name, c.name AS contact_name,
                      c.username, c.phone
               FROM deals d
               LEFT JOIN companies co ON co.id=d.company_id
               LEFT JOIN contacts c ON c.id=d.contact_id
               WHERE (d.pipeline_id=? OR (d.pipeline_id IS NULL AND ?=?))
                 AND COALESCE(d.archived,0)=?
               ORDER BY d.updated_at DESC, d.id DESC""",
            (pid, pid, database.get_default_pipeline_id(conn), 1 if archived else 0),
        ).fetchall()
    return JSONResponse([dict(r) for r in rows])


@app.get("/api/deal/{did}")
def deal_detail(did: int) -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        row = conn.execute(
            """SELECT d.*, co.name AS company_name, c.person_name, c.name AS contact_name
               FROM deals d LEFT JOIN companies co ON co.id=d.company_id
               LEFT JOIN contacts c ON c.id=d.contact_id WHERE d.id=?""",
            (did,),
        ).fetchone()
    if not row:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse(dict(row))


@app.post("/api/deals")
def deal_create(payload: dict = Body(...)) -> JSONResponse:
    title = (payload.get("title") or "").strip()
    contact_id = payload.get("contact_id") or None
    company_id = payload.get("company_id") or None
    with database.get_conn() as conn:
        if not title:
            if company_id:
                r = conn.execute("SELECT name FROM companies WHERE id=?", (company_id,)).fetchone()
                title = (r["name"] if r else None) or "Новая сделка"
            else:
                title = "Новая сделка"
        pid = payload.get("pipeline_id") or database.get_default_pipeline_id(conn)
        cur = conn.execute(
            "INSERT INTO deals (contact_id, company_id, pipeline_id, stage, title, product, amount, "
            "created_at, updated_at) VALUES (?,?,?,?,?,?,?, datetime('now'), datetime('now'))",
            (contact_id, company_id, pid, payload.get("stage") or "new", title,
             payload.get("product") or None, payload.get("amount") or None),
        )
    return JSONResponse({"ok": True, "id": cur.lastrowid})


@app.get("/api/today")
def today_tasks() -> JSONResponse:
    """Задачи на сегодня: кому напомнить о встрече, кого дожать, кто не дошёл.

    Ядро (scheduler.collect_due) считало это давно, но результат жил только внутри
    фонового цикла: увидеть «что система собирается сделать за меня» было негде.
    Здесь тот же расчёт показывается человеку — с готовым текстом, который уйдёт,
    и ссылкой на карточку, чтобы можно было вмешаться до отправки.

    Только чтение: ничего не отправляет и не помечает. Отправкой занимается
    планировщик в channels/telegram.run_loop()."""
    from channels import listener
    from scheduler import collect_due
    database.init_db()
    with database.get_conn() as conn:
        actions = collect_due(conn)
        out = []
        for a in actions:
            row = conn.execute(
                "SELECT COALESCE(person_name, name) AS who, username, phone, status, "
                "(SELECT MAX(ts) FROM messages m WHERE m.contact_id=contacts.id) AS last_ts "
                "FROM contacts WHERE id=?", (a.contact_id,)).fetchone()
            out.append({
                "kind": a.kind,                       # reminder | followup | noshow
                "contact_id": a.contact_id,
                "who": (row["who"] if row else None) or a.name or f"#{a.contact_id}",
                "username": row["username"] if row else None,
                "status": row["status"] if row else None,
                "last_ts": row["last_ts"] if row else None,
                "text": a.text,                       # что именно уйдёт человеку
                "followup_n": getattr(a, "followup_n", None),
                "deal_id": getattr(a, "deal_id", None),
                # Без tg_user_id планировщик отправить не сможет — честно помечаем,
                # иначе задача вечно висит в списке и выглядит как зависшая.
                "sendable": bool(a.tg_user_id),
                # ...и вторая, менее очевидная причина «висит с июля»: планировщик
                # пишет ТОЛЬКО участникам кампаний (`if not in_campaign: continue` в
                # tick_scheduler — защита после инцидента 08.2026, когда бот написал
                # личным знакомым). Для остальных задача корректна, но не уйдёт
                # никогда, а список обещал «планировщик сделает сам».
                "in_campaign": bool(conn.execute(
                    "SELECT 1 FROM campaign_contacts WHERE contact_id=? LIMIT 1",
                    (a.contact_id,)).fetchone()),
            })
    order = {"reminder": 0, "noshow": 1, "followup": 2}   # срочное выше
    out.sort(key=lambda x: (order.get(x["kind"], 9), x["who"] or ""))
    return JSONResponse({
        "items": out,
        "counts": {k: sum(1 for x in out if x["kind"] == k)
                   for k in ("reminder", "noshow", "followup")},
        "unsendable": sum(1 for x in out if not x["sendable"]),
        # Сколько задач планировщик не тронет: человек не в кампании. Это не поломка,
        # а следствие защиты — но оператор должен видеть, что тут нужен он сам.
        "manual_only": sum(1 for x in out if x["sendable"] and not x["in_campaign"]),
        # ГЛАВНАЯ причина «задачи висят месяцами»: планировщик пишет ЧЕРЕЗ слушателя
        # (send_via_listener переиспользует его подключения — своего клиента заводить
        # нельзя, одна сессия в двух процессах даёт AuthKeyDuplicated). Слушатель
        # выключен → CLIENTS пуст → не уходит НИЧЕГО, и список молча копится.
        # Живьём: 24 задачи с июля при enabled=false.
        "blocked_by_listener": (not listener.STATUS.get("enabled")) and bool(out),
        "listener_on": bool(listener.STATUS.get("enabled")),
    })


@app.get("/api/leads")
def leads_list() -> JSONResponse:
    """Лиды на квалификацию: контакты в диалоге/ответившие, у кого ещё НЕТ сделки."""
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            """
            SELECT c.id, c.name, c.person_name, c.person_role, c.username, c.phone,
                   c.city, c.agency, c.tags, c.status, c.source, c.hook, c.specialization,
                   (SELECT COUNT(*) FROM messages m WHERE m.contact_id=c.id AND m.direction='in') AS in_cnt,
                   (SELECT text FROM messages m WHERE m.contact_id=c.id AND m.direction='in' ORDER BY m.id DESC LIMIT 1) AS last_in,
                   (SELECT MAX(ts) FROM messages m WHERE m.contact_id=c.id) AS last_ts
            FROM contacts c
            WHERE c.status IN ('messaged','in_dialog','meeting_set')
              AND NOT EXISTS (SELECT 1 FROM deals d WHERE d.contact_id=c.id)
            ORDER BY (in_cnt>0) DESC, last_ts DESC, c.id DESC
            """
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r); d["tags"] = _split_tags(d.get("tags")); out.append(d)
    return JSONResponse(out)


@app.post("/api/contact/{contact_id}/to_deal")
def contact_to_deal(contact_id: int, payload: dict = Body(default={})) -> JSONResponse:
    """Квалифицировал → конвертирую контакт в сделку и веду по воронке."""
    database.init_db()
    with database.get_conn() as conn:
        c = conn.execute("SELECT * FROM contacts WHERE id=?", (contact_id,)).fetchone()
        if not c:
            return JSONResponse({"error": "контакт не найден"}, status_code=404)
        ex = conn.execute("SELECT id FROM deals WHERE contact_id=? ORDER BY id DESC LIMIT 1", (contact_id,)).fetchone()
        if ex:
            return JSONResponse({"ok": True, "deal_id": ex["id"], "existing": True})
        title = (payload.get("title") or c["person_name"] or c["name"] or c["agency"] or f"Лид #{contact_id}").strip()
        pid = (payload or {}).get("pipeline_id") or database.pipeline_for_contact(conn, contact_id)
        cur = conn.execute(
            "INSERT INTO deals (contact_id, company_id, pipeline_id, stage, title, created_at, updated_at) "
            "VALUES (?,?,?,?,?, datetime('now'), datetime('now'))",
            (contact_id, c["company_id"] if "company_id" in c.keys() else None, pid, "new", title),
        )
        # помечаем контакт как квалифицированный и двигаем по воронке
        database.set_status(conn, contact_id, "in_dialog")
        cur_tags = [t.strip() for t in (c["tags"] or "").split(",") if t.strip()]
        if "квал ✓" not in cur_tags:
            cur_tags.append("квал ✓")
            conn.execute("UPDATE contacts SET tags=? WHERE id=?", (",".join(cur_tags), contact_id))
        database.add_event(conn, "lead", f"✅ Квалифицирован → сделка: {title}",
                           "лид прошёл квалификацию, заведена сделка", level="good", contact_id=contact_id)
    return JSONResponse({"ok": True, "deal_id": cur.lastrowid})


@app.post("/api/deal/{did}/move")
def deal_move(did: int, payload: dict = Body(...)) -> JSONResponse:
    stage = payload.get("stage")
    pid = payload.get("pipeline_id", "keep")
    with database.get_conn() as conn:
        if pid != "keep":
            conn.execute("UPDATE deals SET pipeline_id=?, updated_at=datetime('now') WHERE id=?",
                         (pid or None, did))
        if stage:
            conn.execute("UPDATE deals SET stage=?, updated_at=datetime('now') WHERE id=?", (stage, did))
            # синхронизируем статус привязанного контакта (для дашборда/прогресса)
            row = conn.execute("SELECT contact_id FROM deals WHERE id=?", (did,)).fetchone()
            if row and row["contact_id"]:
                conn.execute("UPDATE contacts SET status=?, updated_at=datetime('now') WHERE id=?",
                             (stage, row["contact_id"]))
    return JSONResponse({"ok": True})


@app.post("/api/deal/{did}/update")
def deal_update(did: int, payload: dict = Body(...)) -> JSONResponse:
    fields = ("title", "product", "amount", "stage", "company_id", "contact_id", "pipeline_id", "notes")
    sets, vals = [], []
    for k in fields:
        if k in payload:
            sets.append(f"{k}=?"); vals.append(payload.get(k) or None)
    if not sets:
        return JSONResponse({"ok": True})
    sets.append("updated_at=datetime('now')")
    vals.append(did)
    with database.get_conn() as conn:
        conn.execute(f"UPDATE deals SET {', '.join(sets)} WHERE id=?", vals)
    return JSONResponse({"ok": True})


@app.post("/api/deal/{did}/delete")
def deal_delete(did: int) -> JSONResponse:
    with database.get_conn() as conn:
        conn.execute("DELETE FROM deals WHERE id=?", (did,))
    return JSONResponse({"ok": True})


@app.post("/api/deal/{did}/archive")
def deal_archive(did: int, payload: dict = Body(default={})) -> JSONResponse:
    """Убрать сделку из воронки не удаляя — мусорная карточка не должна виснуть
    в колонке навсегда, но и восстановимость (в отличие от delete) не теряем."""
    archived = 1 if payload.get("archived", True) else 0
    with database.get_conn() as conn:
        conn.execute("UPDATE deals SET archived=?, updated_at=datetime('now') WHERE id=?", (archived, did))
    return JSONResponse({"ok": True, "archived": bool(archived)})


def _spawn(*args: str) -> None:
    """Запускает модуль в фоне (fire-and-forget) — вывод пишем в data/logs/<модуль>.log,
    чтобы при тихом зависании/падении (напр. без интернета) было видно ПОЧЕМУ, а не
    гадать «ничего не происходит»."""
    import subprocess
    import sys
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    name = (args[0] if args else "spawn").replace(".", "_")
    log_path = LOG_DIR / f"{name}.log"
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"\n===== {__import__('datetime').datetime.now():%Y-%m-%d %H:%M:%S} запуск: {' '.join(args)} =====\n")
        f.flush()
        subprocess.Popen([sys.executable, "-m", *args], cwd=str(BASE_DIR.parent),
                         stdout=f, stderr=subprocess.STDOUT)


@app.post("/api/contacts/book_names")
def contacts_book_names(payload: dict = Body(default={})) -> JSONResponse:
    """Подтянуть имена знакомых из телефонной книжки их номера (channels.book_names):
    карточки, заведённые списком номеров, получают подпись вместо заглушки «lead».
    Лог — data/logs/channels_book_names.log."""
    args = ["channels.book_names"]
    if payload.get("account_id"):
        args += ["--account", str(int(payload["account_id"]))]
    _spawn(*args)
    return JSONResponse({"ok": True})


@app.post("/api/contact/{contact_id}/enrich")
def enrich_one(contact_id: int) -> JSONResponse:
    _spawn("agent.enrich", "--id", str(contact_id))
    return JSONResponse({"ok": True})


@app.post("/api/contact/{contact_id}/enrich_tg")
def enrich_tg_one(contact_id: int) -> JSONResponse:
    """Обогащение ИЗ TELEGRAM: описание профиля + личный канал человека (закреп и посты).

    Отдельная кнопка от обычного «Обогатить»: тот читает сайт и справочники — там про
    юрлицо, а продаёт человек, и говорит он об этом в своём канале. Ждём ответа, а не
    уходим в фон: оператор жмёт её точечно по одному лиду и хочет увидеть результат."""
    res = _run_capture(["channels.enrich_tg", "--ids", str(contact_id)], timeout=300)
    data = _last_json(res.get("output"))
    if data is None:
        tail = (res.get("output") or "").strip()[-300:]
        return JSONResponse({"ok": False, "error": "не отчитался. Лог: " + (tail or "(пусто)")})
    data["log"] = (res.get("output") or "").splitlines()[-8:]
    return JSONResponse(data)


@app.post("/api/contact/{contact_id}/read_chats")
def contact_read_chats(contact_id: int, payload: dict = Body(default={})) -> JSONResponse:
    """Прочитать человека В ЧАТАХ, где он состоит, и сразу собрать досье.

    Зачем отдельно от enrich_tg: тот читает bio и ЛИЧНЫЙ канал человека, и на
    участнике группы без описания и канала (типичный случай — их большинство)
    упирается в «в профиле пусто». Здесь источник другой: его собственные реплики
    в чатах, которые Telegram отдаёт фильтром по автору (from_user), без вычитывания
    всей истории.

    Две стадии одной кнопкой: person_posts складывает сырьё в tg_user_posts →
    enrich_person сводит его в боли/страхи/желания. Разрывать их незачем: сырьё без
    портрета оператору ничего не даёт, а портрет строится тем же модулем, что и
    раньше — второй логики не заводим.

    join=[id чатов] — вступить в эти чаты и перечитать. Отдельным шагом и только по
    явному согласию оператора: вступление видно в списке участников, а частые входы
    ведут к бану, поэтому сама кнопка чтения в чужие чаты не заходит — она лишь
    возвращает список «сюда можно войти» (joinable), а решение принимает человек."""
    join_ids = [int(x) for x in (payload or {}).get("join") or [] if str(x).strip()]
    joined_info = None
    if join_ids:
        jr = _run_capture(["channels.chat_join", "--per", "1",
                           "--chats", ",".join(str(i) for i in join_ids)], timeout=900)
        joined_info = _last_json(jr.get("output")) or {}
        # Членство пишется в account_chats/chats.joined_by — дальше обычное чтение
        # уже найдёт, кем заходить.

    res = _run_capture(["channels.person_posts", "--contact", str(contact_id)], timeout=420)
    data = _last_json(res.get("output")) or {}
    if joined_info is not None:
        data["joined"] = joined_info.get("joined")
        data["join_report"] = joined_info.get("report")
    if not data.get("ok"):
        tail = (res.get("output") or "").strip()[-300:]
        return JSONResponse({"ok": False,
                             "error": data.get("error") or ("не отчитался. Лог: " + (tail or "(пусто)"))})
    # Сырья не прибавилось и раньше ничего не было — портрет строить не из чего,
    # честно говорим об этом, а не гоняем модель впустую.
    if not data.get("total_posts"):
        data.update({"ok": True, "saved": 0, "no_data": True,
                     "error": "человек не писал в известных нам чатах — досье строить не из чего"})
        return JSONResponse(data)
    dossier = _run_capture(["agent.enrich_person", "--id", str(contact_id)], timeout=420)
    # enrich_person печатает человекочитаемый лог, а не JSON-сводку: об успехе судим
    # по его же маркеру «[ok #<id>]» (а не по коду возврата — он нулевой и когда
    # человек пропущен из-за отсутствия сообщений).
    out = dossier.get("output") or ""
    data["dossier_ok"] = f"[ok #{contact_id}]" in out
    if not data["dossier_ok"]:
        data["dossier_error"] = out.strip().splitlines()[-1][:200] if out.strip() else "нет ответа"
    data["log"] = (res.get("output") or "").splitlines()[-6:]
    return JSONResponse(data)


@app.post("/api/enrich_tg")
def enrich_tg_batch(payload: dict = Body(default={})) -> JSONResponse:
    """Пачкой — по тем, кого ещё не читали из Telegram. В фон: это десятки минут."""
    limit = int(payload.get("limit") or 50)
    args = ["--limit", str(limit)]
    if payload.get("web_only"):
        args.append("--web-only")
    _spawn("channels.enrich_tg", *args)
    return JSONResponse({"ok": True, "limit": limit,
                         "message": "запущено обогащение из Telegram в фоне"})


_FUNNEL_SIDE = {"lost", "stop", "refused", "nurture"}   # не шаги вперёд, а выходы


@app.get("/api/crm/funnels")
def crm_funnels() -> JSONResponse:
    """Сводка воронок CRM для «Рабочего стола»: сделки по этапам + конверсия.

    Воронка считается накопительно: сделка на «Встреча назначена» уже прошла
    «Написано» и «В диалоге», поэтому reached шага = все, кто сейчас на нём или
    дальше по основному пути. Конверсия шага = reached / reached предыдущего.
    Отказ/стоп/прогрев — не шаги, а выходы: показываем отдельно."""
    with database.get_conn() as conn:
        pipes = conn.execute("SELECT id, name, product, stages FROM pipelines "
                             f"ORDER BY {database.PIPELINE_ORDER}").fetchall()
        default_id = database.get_default_pipeline_id(conn)
        counts: dict[int, dict[str, int]] = {}
        for r in conn.execute(
                "SELECT COALESCE(pipeline_id, ?) pid, stage, COUNT(*) n FROM deals "
                "WHERE COALESCE(archived,0)=0 GROUP BY pid, stage", (default_id,)):
            counts.setdefault(r["pid"], {})[r["stage"] or "new"] = r["n"]
    out = []
    for p in pipes:
        try:
            stages = json.loads(p["stages"] or "[]")
        except Exception:  # noqa: BLE001
            stages = []
        c = counts.get(p["id"], {})
        main = [s for s in stages if s.get("key") not in _FUNNEL_SIDE]
        keys = [s["key"] for s in main]
        steps, reached = [], 0
        for i in range(len(main) - 1, -1, -1):          # с конца: накопительно
            reached += c.get(keys[i], 0)
            steps.append({"key": keys[i], "label": main[i].get("label") or keys[i],
                          "now": c.get(keys[i], 0), "reached": reached})
        steps.reverse()
        for i, s in enumerate(steps):
            prev = steps[i - 1]["reached"] if i else 0
            s["conv"] = round(s["reached"] / prev * 100) if i and prev else None
        side_n = sum(n for k, n in c.items() if k not in keys)
        out.append({"id": p["id"], "name": p["name"], "product": p["product"],
                    "total": sum(c.values()), "steps": steps, "out": side_n})
    # порядок — тот, что задан в «Сделках» стрелками (pipelines.sort_order)
    return JSONResponse({"funnels": out})


@app.get("/api/enrich_tg/auto")
def enrich_tg_auto_get() -> JSONResponse:
    """Состояние фонового обогащения досье (по умолчанию выключено — тратит модель)."""
    database.init_db()
    with database.get_conn() as conn:
        left = conn.execute(
            "SELECT COUNT(*) c FROM contacts WHERE tg_enriched_at IS NULL "
            "AND (tg_user_id IS NOT NULL OR COALESCE(username,'')<>'') "
            "AND deleted_at IS NULL AND COALESCE(is_test,0)=0").fetchone()["c"]
        return JSONResponse({
            "auto": database.get_setting(conn, "tgenrich_auto", "off") == "on",
            "interval_min": int(database.get_setting(conn, "tgenrich_interval_min", "30")),
            "limit": int(database.get_setting(conn, "tgenrich_limit", "40")),
            "left": left,
            "model": config.MODEL,
        })


@app.post("/api/enrich_tg/auto")
def enrich_tg_auto_set(payload: dict = Body(...)) -> JSONResponse:
    auto = "on" if payload.get("auto") else "off"
    with database.get_conn() as conn:
        database.set_setting(conn, "tgenrich_auto", auto)
    return JSONResponse({"ok": True, "auto": auto == "on"})


@app.post("/api/enrich")
def enrich_batch(payload: dict = Body(...)) -> JSONResponse:
    tag = (payload.get("tag") or "").strip()
    limit = int(payload.get("limit") or 20)
    args = ["agent.enrich", "--limit", str(limit)]
    if tag:
        args += ["--tag", tag]
    _spawn(*args)
    return JSONResponse({"ok": True, "limit": limit})


@app.post("/api/enrich/resolve-tg")
def enrich_resolve_tg(payload: dict = Body(...)) -> JSONResponse:
    """Пробив номеров контактов в Telegram (phone_resolve) — узнать tg_user_id, username, аватар, bio.

    tag — сузить до аудитории одной кампании; без него порядок ORDER BY id съедает
    дневной потолок на самых старых контактах в базе, и свежая кампания ждёт очереди."""
    limit = int(payload.get("limit") or 100)
    tag = (payload.get("tag") or "").strip()
    args = ["channels.phone_resolve", "--limit", str(limit)]
    if tag:
        args += ["--tag", tag]
    _spawn(*args)
    return JSONResponse({"ok": True, "limit": limit, "message": "запущен пробив TG в фоне. Лог в data/logs/phone_resolve.log"})


@app.post("/api/dossier/lookup")
async def dossier_lookup_api(payload: dict = Body(...)) -> JSONResponse:
    """Досье по телефону/@username в один клик: заходит в TG-профиль живым аккаунтом,
    собирает bio + аватар + личный канал, строит AI-портрет (боли/страхи/желания/крючок)
    и возвращает его. Синхронно (10-40с) — оператор ждёт результат."""
    query = (payload.get("query") or "").strip()
    if not query:
        return JSONResponse({"error": "введите телефон (+7…) или @username"}, status_code=400)
    from agent.dossier_lookup import lookup
    res = await lookup(query)
    if res.get("error"):
        return JSONResponse(res, status_code=400)
    # подтягиваем готовое досье из карточки контакта для показа
    cid = res.get("contact_id")
    if cid:
        with database.get_conn() as conn:
            row = conn.execute("SELECT * FROM contacts WHERE id=?", (cid,)).fetchone()
        if row:
            keys = row.keys()
            res["dossier"] = {k: row[k] for k in (
                "name", "username", "phone", "city", "bio", "pains", "fears", "desires",
                "interests", "psychotype", "comm_style", "best_time", "segment", "score",
                "quotes", "rec_message", "photo_analysis", "gender", "summary", "confidence",
                "niche", "offer", "web_note",
            ) if k in keys}
            # прямую ссылку на канал из lookup кладём в dossier для карточки
            if res.get("channel_link"):
                res["dossier"]["channel_link"] = res["channel_link"]
    return JSONResponse(res)


# ---- Парсинг Telegram (поиск групп / парсер / инвайты) -------------------- #
def _run_capture(args: list[str], timeout: int = 240) -> dict:
    """Запускает модуль и ВОЗВРАЩАЕТ его вывод (для веба, в отличие от _spawn)."""
    import os
    import subprocess
    import sys
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        r = subprocess.run(
            [sys.executable, "-m", *args], cwd=str(BASE_DIR.parent),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, env=env,
        )
    except subprocess.TimeoutExpired as e:
        partial = (e.stdout or "") if isinstance(e.stdout, str) else ""
        return {"ok": False, "output": partial + f"\n[таймаут {timeout}с — уменьши scan/limit]"}
    out = (r.stdout or "")
    if (r.stderr or "").strip():
        out += "\n[stderr]\n" + r.stderr
    return {"ok": r.returncode == 0, "output": out.strip() or "(пусто)"}


def _last_json(output: str | None) -> dict | None:
    """Последняя JSON-строка вывода модуля (модули печатают сводку json.dumps в конце)."""
    for line in reversed((output or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except Exception:  # noqa: BLE001
                pass
    return None


@app.post("/api/parse/run")
def parse_run(payload: dict = Body(...)) -> JSONResponse:
    target = (payload.get("target") or "").strip()
    mode = payload.get("mode") or "search"
    if not target:
        return JSONResponse({"error": "укажи @чат/ссылку или поисковый запрос"}, status_code=400)
    args = ["channels.tg_parser", "--target", target, "--mode", mode]
    # Несколько аккаунтов: работа по чату делится между ними, чтобы не ловить
    # флуд-лимит одним. Одиночный account_id оставлен для совместимости с
    # расписаниями, заведёнными до этой правки.
    acc_ids = payload.get("account_ids") or []
    acc_ids = [int(a) for a in acc_ids if str(a).strip()]
    # ЗАЩИЩЁННЫМИ (protected=1) не парсим — отказ на сервере, а не только confirm в
    # браузере: подтверждение в UI обходится перезапросом, а цена ошибки — рабочий
    # номер, которым ведут переписку. Снять защиту можно только руками в «Аккаунтах»
    # (/api/accounts protect) — намеренное действие человека, и никакой автоматики.
    if acc_ids:
        qm = ",".join("?" * len(acc_ids))
        with database.get_conn() as conn:
            guarded = conn.execute(
                f"SELECT id, label FROM accounts WHERE id IN ({qm}) AND COALESCE(protected,0)=1",
                acc_ids).fetchall()
        if guarded:
            who = ", ".join(f"#{r['id']} {r['label'] or ''}".strip() for r in guarded)
            return JSONResponse(
                {"error": f"защищённые аккаунты не парсят: {who}. Это рабочие номера. "
                          f"Снять: «Аккаунты» → отметить → «Назначение» → 🪖 Боевой (роль «🏠 Родной» держит защиту включённой)"},
                status_code=400)
    if acc_ids:
        args += ["--accounts", ",".join(str(a) for a in acc_ids)]
    elif payload.get("account_id"):
        args += ["--account", str(int(payload["account_id"]))]
    if payload.get("period_days"):
        args += ["--period-days", str(int(payload["period_days"]))]
    if payload.get("incremental"):
        args.append("--incremental")
    if payload.get("save"):
        args.append("--save")
    # Свой ярлык происхождения, чтобы в «Контактах» можно было отделить участников
    # ЭТОГО чата от всех прошлых парсингов (раньше всё падало в общий 'tg_parse').
    src = (payload.get("source") or "").strip()
    if src:
        args += ["--source", src]
    if mode == "members":
        args += ["--limit", str(int(payload.get("limit") or 500))]
    elif mode in ("active", "all"):
        args += ["--scan", str(int(payload.get("scan") or 2000)), "--top", str(int(payload.get("top") or 50))]
    elif mode == "search":
        args += ["--limit", str(int(payload.get("limit") or 30))]
    # CSV-выгрузка «на руки»: консоль парсера печатает только первые 60 строк, а
    # запись в книжку идёт лишь по save. Без этого большая выборка (тысячи авторов
    # за год-два) собиралась и тут же терялась — оператор видел верхушку списка.
    csv_name = (payload.get("csv") or "").strip()
    if csv_name:
        # С фронта принимаем только ИМЯ файла: путь оттуда — это запись куда угодно
        # правами сервиса. Каталог назначаем здесь.
        csv_name = Path(csv_name).name
        if not csv_name.lower().endswith(".csv"):
            csv_name += ".csv"
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        args += ["--csv", str(EXPORT_DIR / csv_name)]
        if payload.get("min_comments"):
            args += ["--min-comments", str(int(payload["min_comments"]))]
    if not csv_name:
        return JSONResponse(_run_capture(args))
    # С выгрузкой запускаем ФОНОМ. _run_capture ждёт ответа 240с, а сбор за год-два
    # идёт часами: синхронный запуск гарантированно обрывался бы по таймауту, и
    # оператор видел бы «таймаут» вместо файла, хотя парсер ещё работает.
    import subprocess
    import sys
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / "parse_csv.log"
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"\n===== {_dtmod.datetime.now():%Y-%m-%d %H:%M:%S} "
                f"{target} → {csv_name} =====\n")
        f.flush()
        subprocess.Popen([sys.executable, "-m", *args], cwd=str(BASE_DIR.parent),
                         stdout=f, stderr=subprocess.STDOUT)
    return JSONResponse({
        "ok": True, "csv": csv_name, "csv_url": f"/api/exports/{csv_name}",
        "output": f"Запущено в фоне: {target} → {csv_name}\n\n"
                  "Сбор за большой период идёт долго (часами при периоде в год-два) — "
                  "страницу можно закрыть.\nГотовый файл появится в «Выгрузках» внизу; "
                  "пока его там нет, сбор ещё идёт."})


@app.post("/api/exports/merge")
def exports_merge(payload: dict = Body(default={})) -> JSONResponse:
    """Слить несколько выгрузок в одну книжку по людям.

    Один человек комментирует в нескольких каналах, и по отдельным файлам этого не
    видно: в каждом он отдельная строка с частью активности. Здесь он одной строкой —
    суммарная активность и перечень каналов, где засветился. Это и есть список,
    который идёт в работу.
    """
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    names = [Path(str(n)).name for n in (payload.get("files") or [])]
    files = [EXPORT_DIR / n for n in names] if names else sorted(EXPORT_DIR.glob("*.csv"))
    out_name = Path(str(payload.get("out") or "merged.csv")).name
    if not out_name.lower().endswith(".csv"):
        out_name += ".csv"
    files = [f for f in files if f.exists() and f.name != out_name]
    if not files:
        return JSONResponse({"error": "нечего сливать"}, status_code=400)
    best: dict[str, dict] = {}
    for f in files:
        with open(f, encoding="utf-8-sig", newline="") as fh:
            for r in csv.DictReader(fh):
                k = r.get("tg_id") or ""
                if not k:
                    continue
                cnt = int(r.get("comments") or 0)
                if k in best:
                    b = best[k]
                    b["comments"] = str(int(b["comments"] or 0) + cnt)
                    if r.get("chat") and r["chat"] not in b["chat"]:
                        b["chat"] += " + " + r["chat"]
                    if not b.get("username") and r.get("username"):
                        b.update({"username": r["username"], "link": r.get("link", ""),
                                  "name": r.get("name") or b.get("name", "")})
                else:
                    best[k] = dict(r)
    rows = sorted(best.values(), key=lambda r: -int(r.get("comments") or 0))
    cols = ["chat", "role", "tg_id", "username", "name", "comments", "phone", "premium", "link"]
    with open(EXPORT_DIR / out_name, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return JSONResponse({"ok": True, "out": out_name, "url": f"/api/exports/{out_name}",
                         "people": len(rows), "sources": [f.name for f in files],
                         "with_username": len([r for r in rows if r.get("username")])})


@app.get("/api/exports")
def exports_list() -> JSONResponse:
    """Что уже выгружено парсером — файл лежит на сервере, забрать его иначе нечем."""
    import datetime as _dt
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for f in sorted(EXPORT_DIR.glob("*.csv"), key=lambda x: x.stat().st_mtime, reverse=True):
        st = f.stat()
        out.append({"name": f.name, "size": st.st_size,
                    "at": _dt.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                    "url": f"/api/exports/{f.name}"})
    return JSONResponse({"ok": True, "items": out})


@app.get("/api/exports/{name}")
def exports_download(name: str):
    """Скачать выгрузку. Path(...).name — чтобы «../» не увёл чтение за каталог."""
    safe = Path(name).name
    path = EXPORT_DIR / safe
    if not safe.lower().endswith(".csv") or not path.exists():
        return JSONResponse({"error": "файл не найден"}, status_code=404)
    return FileResponse(path, filename=safe, media_type="text/csv")


@app.post("/api/parse/invites")
def parse_invites(payload: dict = Body(...)) -> JSONResponse:
    target = (payload.get("target") or "").strip()
    dialogs = bool(payload.get("dialogs"))
    if not target and not dialogs:
        return JSONResponse({"error": "укажи @чат или включи «все диалоги»"}, status_code=400)
    args = ["channels.tg_invites"]
    if target:
        args += ["--target", target, "--limit", str(int(payload.get("limit") or 3000))]
    if dialogs:
        args += ["--dialogs", "--per", str(int(payload.get("per") or 800))]
    return JSONResponse(_run_capture(args, timeout=300))


@app.get("/api/parse/runs")
def parse_runs_list() -> JSONResponse:
    """Последние заходы парсера — чтобы вернуться к конкретной подборке контактов.

    Раньше результат ручного запуска жил только в <pre> на странице и пропадал при
    перезагрузке: какой чат, каким аккаунтом и сколько дал — восстановить было нельзя.
    """
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM parse_runs ORDER BY id DESC LIMIT 10").fetchall()
    return JSONResponse([dict(r) for r in rows])


@app.get("/api/parse/accounts")
def parse_accounts() -> JSONResponse:
    """Аккаунты для выбора «кем парсить», с пометкой боевой/прогревочный и
    списком чатов, в которых аккаунт состоит.

    Зачем отдельно от /api/accounts: оператору тут важно НЕ перепутать боевой
    аккаунт с прогревочным (боевым парсить нельзя — сожжёшь рабочий номер) и
    сразу видеть, кто из них вообще состоит в нужном чате.
    """
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, label, username, phone, kind, status, warm_stage, protected, "
            "session_alive, proxy_alive, spam_status FROM accounts "
            "WHERE tg_session IS NOT NULL AND tg_session<>'' ORDER BY id").fetchall()
        chats = conn.execute(
            "SELECT ac.account_id, c.title FROM account_chats ac "
            "JOIN chats c ON c.id=ac.chat_id").fetchall()
    by_acc: dict[int, list[str]] = {}
    for r in chats:
        by_acc.setdefault(r["account_id"], []).append(r["title"] or "")
    out = []
    for r in rows:
        d = dict(r)
        warm = (d.get("warm_stage") or 0)
        # РОДНОЙ и БОЕВОЙ — разные вещи, и путать их нельзя.
        #
        # Родной (kind own/personal) — чей это номер: личный номер владельца. Это
        # факт происхождения, он не меняется сам по себе никогда.
        # Боевой (protected=1) — РЕЖИМ: «не трогать автоматикой». Его ставит и
        # снимает только человек, руками, в разделе «Аккаунты» (/api/accounts/protect).
        #
        # Раньше здесь стояло `protected OR kind=='own'`, из-за чего родной номер
        # автоматически считался боевым и парсинг им требовал подтверждения, даже
        # когда владелец режим не включал. Признак происхождения не должен сам
        # включать режим защиты — иначе снять его из пульта нельзя в принципе.
        d["battle"] = bool(d.get("protected"))
        d["native"] = d.get("kind") in ("own", "personal")
        # ФОРМУЛИРОВКИ. «🔴 боевой (не парсить)» прямо противоречило назначению
        # «🪖 Боевой (рассылка, парсинг, прогрев)»: одно и то же слово значило и
        # «рабочая лошадка», и «трогать нельзя». Оператор читал метку как запрет от
        # системы, хотя запрет включает он сам полем «Назначение».
        d["kind_ru"] = ("🔒 защищён (парсинг запрещён)" if d["battle"]
                        else "🏠 родной (парсить можно)" if d["native"]
                        else "🟢 расходный" if d.get("kind") == "bought"
                        else "🟡 своя симка" if d.get("kind") == "sim"
                        else "⚪ не помечен")
        d["warming"] = bool(warm and warm < 14) or d.get("status") == "warming"
        d["chats"] = sorted(set(x for x in by_acc.get(d["id"], []) if x))
        out.append(d)
    return JSONResponse(out)


def _catalog_chat_by_target(conn, target: str) -> dict | None:
    """Каталожный чат по строке из «Парсера»: @username, t.me/…, инвайт или числовой id.

    Нужен, чтобы до запуска сказать, КТО из аккаунтов в этом чате уже состоит: членство
    лежит в account_chats и привязано к chats.id, а оператор вводит ссылку.
    """
    t = (target or "").strip()
    if not t:
        return None
    # числовой id (закрытый чат без публичной ссылки)
    digits = t.lstrip("-")
    if digits.isdigit():
        raw = int(digits.replace("100", "", 1)) if t.startswith("-100") else int(digits)
        row = conn.execute("SELECT * FROM chats WHERE tg_chat_id IN (?,?)",
                           (raw, -raw)).fetchone()
        return dict(row) if row else None
    # инвайт t.me/+hash или /joinchat/hash — ищем по самой ссылке
    low = t.lower()
    if "t.me/+" in low or "joinchat" in low:
        tail = low.rsplit("/", 1)[-1].lstrip("+")
        row = conn.execute("SELECT * FROM chats WHERE link LIKE ?", (f"%{tail}%",)).fetchone()
        return dict(row) if row else None
    # @username или https://t.me/username
    uname = (low.replace("https://", "").replace("http://", "")
             .replace("t.me/", "").replace("telegram.me/", "").lstrip("@").split("/")[0].split("?")[0])
    if not uname:
        return None
    row = conn.execute("SELECT * FROM chats WHERE lower(username) IN (?,?)",
                       (uname, "@" + uname)).fetchone()
    return dict(row) if row else None


@app.post("/api/parse/membership")
def parse_membership(payload: dict = Body(...)) -> JSONResponse:
    """Кто из аккаунтов состоит в целевом чате — ДО запуска парсинга.

    Зачем: список участников закрытой группы видит только тот, кто внутри. Раньше
    выбранный «не тот» аккаунт молча срывался уже в процессе, а его кусок работы
    (offset) терялся — оператор получал часть выборки и считал, что чат маленький.
    Теперь это видно заранее, вместе с ответом «кем можно вступить».
    """
    target = (payload.get("target") or "").strip()
    acc_ids = [int(a) for a in (payload.get("account_ids") or []) if str(a).strip()]
    if not target:
        return JSONResponse({"error": "укажи цель"}, status_code=400)
    database.init_db()
    with database.get_conn() as conn:
        chat = _catalog_chat_by_target(conn, target)
        if not chat:
            # Чата нет в каталоге — членство неизвестно. Это не ошибка: публичный чат
            # можно парсить и не состоя в нём, поэтому просто говорим «не знаем».
            return JSONResponse({"ok": True, "known": False,
                                 "hint": "чата нет в каталоге — членство неизвестно. "
                                         "Для публичного @чата это не помеха"})
        rows = conn.execute(
            "SELECT ac.account_id, a.label, a.protected FROM account_chats ac "
            "JOIN accounts a ON a.id=ac.account_id WHERE ac.chat_id=?", (chat["id"],)).fetchall()
    inside = {r["account_id"]: dict(r) for r in rows}
    chosen_in = [i for i in acc_ids if i in inside]
    chosen_out = [i for i in acc_ids if i not in inside]
    # Кем можно вступить: те, кто ещё не внутри и не защищён (protected никогда не
    # вступает — это рабочие номера, см. chat_join._joinable_accounts).
    with database.get_conn() as conn:
        free = conn.execute(
            "SELECT id, label FROM accounts WHERE COALESCE(protected,0)=0 "
            "AND tg_session IS NOT NULL AND tg_session<>'' "
            "AND status IN ('active','warming') AND COALESCE(session_alive,1)=1 "
            "ORDER BY id").fetchall()
    return JSONResponse({
        "ok": True, "known": True, "chat_id": chat["id"],
        "chat_title": chat.get("title"), "closed": not (chat.get("username") or ""),
        "inside": [{"id": k, "label": v.get("label"), "protected": bool(v.get("protected"))}
                   for k, v in inside.items()],
        "chosen_inside": chosen_in, "chosen_outside": chosen_out,
        "joinable": [{"id": r["id"], "label": r["label"]} for r in free
                     if r["id"] not in inside],
    })


@app.post("/api/parse/join")
def parse_join(payload: dict = Body(...)) -> JSONResponse:
    """Вступить выбранными аккаунтами в целевой чат — поверх готового channels.chat_join.

    Он сам держит антибан: паузы 35-90с между вступлениями одного аккаунта, потолок
    вступлений в сутки и пропуск защищённых. Здесь только сужаем его до ОДНОГО чата
    и заданных аккаунтов, чтобы вступление было адресным, а не веерным по каталогу.
    """
    target = (payload.get("target") or "").strip()
    acc_ids = [int(a) for a in (payload.get("account_ids") or []) if str(a).strip()]
    if not target:
        return JSONResponse({"error": "укажи цель"}, status_code=400)
    if not acc_ids:
        return JSONResponse({"error": "отметь аккаунты, которыми вступать"}, status_code=400)
    database.init_db()
    with database.get_conn() as conn:
        chat = _catalog_chat_by_target(conn, target)
        if not chat:
            return JSONResponse(
                {"error": "чата нет в каталоге — вступать вслепую нельзя. Добавь его в "
                          "«Чаты» (или вступи вручную), потом возвращайся"}, status_code=400)
        guarded = conn.execute(
            f"SELECT id, label FROM accounts WHERE id IN ({','.join('?' * len(acc_ids))}) "
            f"AND COALESCE(protected,0)=1", acc_ids).fetchall()
    if guarded:
        who = ", ".join(f"#{r['id']} {r['label'] or ''}".strip() for r in guarded)
        return JSONResponse(
            {"error": f"защищённые аккаунты не вступают: {who}. Снять: «Аккаунты» → отметить → «Назначение» → 🪖 Боевой (роль «🏠 Родной» держит защиту включённой)"}, status_code=400)
    args = ["channels.chat_join", "--per", "1", "--chats", str(chat["id"]),
            "--ids", ",".join(str(a) for a in acc_ids)]
    res = _run_capture(args, timeout=900)
    data = _last_json(res.get("output"))
    if data is None:
        tail = (res.get("output") or "").strip()[-300:]
        return JSONResponse({"ok": False, "error": "не отчитался. Лог: " + (tail or "(пусто)")})
    data["chat_title"] = chat.get("title")
    return JSONResponse(data)


# ------------------------- Обогащение КОМПАНИЙ через DaData ---------------------- #
def _dadata_to_company(dd: dict) -> dict:
    """Ответ DaData → поля таблицы companies (они уже есть в схеме, но никем не
    заполнялись: обогащение умело только контакты)."""
    out = {}
    if dd.get("inn"):
        out["inn"] = dd["inn"]
    if dd.get("ogrn"):
        out["ogrn"] = dd["ogrn"]
    if dd.get("director"):
        out["director_name"] = dd["director"]
    if dd.get("role"):
        out["director_role"] = dd["role"]
    if dd.get("okved"):
        out["main_activity"] = dd["okved"]
    if dd.get("founders"):
        out["founders"] = "; ".join(dd["founders"])
    if dd.get("address"):
        out["address"] = dd["address"]
    if dd.get("kpp"):
        out["kpp"] = dd["kpp"]
    if dd.get("registration_date"):
        out["registration_date"] = dd["registration_date"]
    if dd.get("employee_count"):
        out["employee_count"] = dd["employee_count"]
    return out


def _norm_org(x: str | None) -> set:
    """Название → набор значимых слов: сравниваем «Ромашка» и «ООО \"РОМАШКА\"» как одно."""
    import re
    junk = {"ооо", "оао", "зао", "ао", "ип", "пао", "нко", "ано", "общество", "с",
            "ограниченной", "ответственностью", "компания", "групп", "group", "llc"}
    # Дефис — разделитель, а не часть слова: «АБК-Консалтинг» и «АБК Консалтинг»
    # это одна организация, а при [\w\-]+ они давали разные наборы слов.
    words = re.findall(r"\w+", (x or "").lower().replace("ё", "е").replace("-", " "))
    return {w for w in words if w not in junk and len(w) > 2}


def _match_ok(asked: str | None, found: str | None) -> bool:
    """Похоже ли найденное в ЕГРЮЛ на то, что искали.

    DaData — ПОДСКАЗКИ: на любой запрос она возвращает ближайшее совпадение, даже
    очень отдалённое. Живьём: по карточке «Александр Альбертович Ерохин» пришло
    ООО «МОРАВИЯ» с чужим директором. В разделе «Компании» лежат не только юрлица,
    но и люди с брендами, поэтому без сверки обогащение молча наполняет базу чужими
    ИНН — хуже, чем пустые поля: по ним потом пишут людям.
    """
    a, b = _norm_org(asked), _norm_org(found)
    if not a or not b:
        return False
    return bool(a & b)


def _enrich_one_company(conn, row: dict) -> dict:
    """Один запрос в ЕГРЮЛ по «название + город». Заполняем ТОЛЬКО пустые поля:
    то, что оператор вписал руками, справочник не перетирает."""
    from agent.enrich import dadata_lookup
    dd = dadata_lookup(row.get("name"), row.get("city"))
    if not dd:
        return {"ok": False, "id": row["id"], "error": "в ЕГРЮЛ не нашлось"}
    # Сверка: ни одного общего значимого слова — это чужая организация, не пишем.
    if not _match_ok(row.get("name"), dd.get("full_name")):
        return {"ok": False, "id": row["id"],
                "error": f"нашлось «{(dd.get('full_name') or '?')[:60]}» — не похоже на "
                         f"«{(row.get('name') or '')[:40]}», не записываю",
                "suggested": dd.get("full_name"), "suggested_inn": dd.get("inn")}
    vals = _dadata_to_company(dd)
    if not vals:
        return {"ok": False, "id": row["id"], "error": "DaData не отдала полей"}
    sets, params = [], []
    for k, v in vals.items():
        # COALESCE(NULLIF(...)) — пустое заполняем, заполненное оставляем как есть
        sets.append(f"{k}=COALESCE(NULLIF({k},''),?)")
        params.append(v)
    conn.execute(f"UPDATE companies SET {', '.join(sets)} WHERE id=?", (*params, row["id"]))
    return {"ok": True, "id": row["id"], "fields": list(vals), "inn": vals.get("inn"),
            "director": vals.get("director_name"), "full_name": dd.get("full_name")}


@app.post("/api/company/{company_id}/enrich")
def company_enrich(company_id: int) -> JSONResponse:
    """Обогатить ОДНУ компанию из ЕГРЮЛ (кнопка в карточке).

    Раньше обогащения компаний не было вовсе: и «Обогатить пачку» в разделе
    «Компании», и кнопка в карточке контакта вели в agent.enrich, а он работает по
    таблице contacts. Поля ИНН/ОГРН/директор в companies существовали, но заполнить
    их было нечем — оператор видел пустую карточку и не понимал, почему.
    """
    if not config.DADATA_API_KEY:
        return JSONResponse({"ok": False,
                             "error": "не задан DADATA_API_KEY в .env — обогащение из ЕГРЮЛ "
                                      "недоступно"}, status_code=400)
    database.init_db()
    with database.get_conn() as conn:
        row = conn.execute("SELECT id, name, city FROM companies WHERE id=?",
                           (company_id,)).fetchone()
        if not row:
            return JSONResponse({"ok": False, "error": "компания не найдена"}, status_code=404)
        res = _enrich_one_company(conn, dict(row))
    return JSONResponse(res)


@app.post("/api/companies/enrich")
def companies_enrich(payload: dict = Body(default={})) -> JSONResponse:
    """Пачкой — по компаниям без ИНН. Синхронно и небольшими порциями: DaData отвечает
    быстро, а оператору важно увидеть результат, а не «запущено в фоне»."""
    if not config.DADATA_API_KEY:
        return JSONResponse({"ok": False,
                             "error": "не задан DADATA_API_KEY в .env — обогащение из ЕГРЮЛ "
                                      "недоступно"}, status_code=400)
    limit = max(1, min(int(payload.get("limit") or 10), 50))
    database.init_db()
    done = failed = 0
    details = []
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, name, city FROM companies WHERE COALESCE(inn,'')='' "
            "AND COALESCE(name,'')<>'' ORDER BY id LIMIT ?", (limit,)).fetchall()
        for r in rows:
            res = _enrich_one_company(conn, dict(r))
            if res.get("ok"):
                done += 1
            else:
                failed += 1
                details.append(f"#{r['id']} {r['name']}: {res.get('error')}")
    return JSONResponse({"ok": True, "enriched": done, "failed": failed,
                         "checked": len(rows), "details": details[:10]})


@app.post("/api/parse/run_many")
def parse_run_many(payload: dict = Body(...)) -> JSONResponse:
    """Спарсить НЕСКОЛЬКО чатов аккаунта за один запуск.

    Зачем отдельно от /api/parse/run: оператор выбирает аккаунт, видит его чаты и
    отмечает нужные — гонять их по одному руками неудобно, а главное, между чатами
    нужна пауза. Подряд идущие GetParticipants по разным чатам с одного аккаунта —
    это и есть почерк, за который прилетает флуд-лимит.

    Цель для каждого чата — tg_chat_id, а не ссылка: у закрытых групп ссылки может не
    быть вовсе, а аккаунт внутри, и Telegram отдаёт ему участников (см. _resolve_target
    в channels/tg_parser — он ищет чат в диалогах аккаунта по числовому id).
    """
    chat_ids = [int(c) for c in (payload.get("chat_ids") or []) if str(c).strip()]
    if not chat_ids:
        return JSONResponse({"error": "не выбрано ни одного чата"}, status_code=400)
    if len(chat_ids) > 20:
        return JSONResponse({"error": "за раз не больше 20 чатов — это антибан, "
                                      "а не ограничение интерфейса"}, status_code=400)
    mode = payload.get("mode") or "members"
    acc_ids = [int(a) for a in (payload.get("account_ids") or []) if str(a).strip()]
    if not acc_ids:
        return JSONResponse({"error": "не выбран аккаунт"}, status_code=400)
    database.init_db()
    with database.get_conn() as conn:
        qm = ",".join("?" * len(acc_ids))
        guarded = conn.execute(
            f"SELECT id, label FROM accounts WHERE id IN ({qm}) AND COALESCE(protected,0)=1",
            acc_ids).fetchall()
        if guarded:
            who = ", ".join(f"#{r['id']} {r['label'] or ''}".strip() for r in guarded)
            return JSONResponse(
                {"error": f"защищённые аккаунты не парсят: {who}. Снять: «Аккаунты» → "
                          f"отметить → «Назначение» → 🪖 Боевой"}, status_code=400)
        qm2 = ",".join("?" * len(chat_ids))
        chats = conn.execute(
            f"SELECT id, title, tg_chat_id, username FROM chats WHERE id IN ({qm2})",
            chat_ids).fetchall()
    if not chats:
        return JSONResponse({"error": "чаты не найдены в каталоге"}, status_code=400)

    # Запускаем ФОНОМ: 10 чатов с паузами — это десятки минут, столько браузер ждать
    # не должен. Прогресс виден в истории запусков (parse_runs) по мере готовности.
    import subprocess
    import sys
    targets = []
    for c in chats:
        t = str(c["tg_chat_id"]) if c["tg_chat_id"] else (c["username"] or "")
        if t:
            targets.append((t, c["title"] or t))
    if not targets:
        return JSONResponse({"error": "у выбранных чатов нет ни tg_chat_id, ни @username — "
                                      "обнови список чатов аккаунта"}, status_code=400)
    src_base = (payload.get("source") or "").strip()
    args = [sys.executable, "-m", "channels.parse_batch",
            "--targets", "|".join(t for t, _ in targets),
            "--mode", mode,
            "--accounts", ",".join(str(a) for a in acc_ids)]
    if src_base:
        args += ["--source", src_base]
    if payload.get("save"):
        args.append("--save")
    if payload.get("limit"):
        args += ["--limit", str(int(payload["limit"]))]
    if payload.get("scan"):
        args += ["--scan", str(int(payload["scan"]))]
    if payload.get("top"):
        args += ["--top", str(int(payload["top"]))]
    if payload.get("period_days"):
        args += ["--period-days", str(int(payload["period_days"]))]
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / "parse_batch.log"
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"\n===== {__import__('datetime').datetime.now():%Y-%m-%d %H:%M:%S} "
                f"пакетный парсинг: {len(targets)} чатов =====\n")
        f.flush()
        subprocess.Popen(args, cwd=str(BASE_DIR.parent), stdout=f, stderr=subprocess.STDOUT)
    return JSONResponse({"ok": True, "queued": len(targets),
                         "titles": [t for _, t in targets],
                         "message": f"запущено в фоне: {len(targets)} чатов. Между чатами "
                                    f"паузы — смотри «Историю парсинга» ниже"})


@app.get("/api/parse/account_chats")
def parse_account_chats(account_id: int, refresh: int = 0) -> JSONResponse:
    """Чаты, в которых состоит выбранный аккаунт — чтобы парсить БЕЗ ссылки.

    Зачем. Ссылка на чат есть не всегда: закрытые группы, инвайты с ограниченным
    сроком, чаты, куда вступили давно. При этом аккаунт внутри, и Telegram отдаёт ему
    список участников — нужен только tg_chat_id с access_hash, а они уже собираются
    инвентаризацией (channels/chat_inventory). Отсюда путь «выбрал аккаунт → вижу его
    чаты → парсю нужный», а не «найди ссылку».

    refresh=1 — пересобрать список с самого Telegram (займёт до минуты).
    """
    database.init_db()
    if refresh:
        res = _run_capture(["channels.chat_inventory", "--id", str(account_id)], timeout=240)
        if not res.get("ok"):
            tail = (res.get("output") or "").strip()[-200:]
            return JSONResponse({"ok": False, "error": "не удалось обновить список: " + tail})
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT c.id, c.title, c.username, c.tg_chat_id, c.members_count, c.kind, "
            "       c.can_write, c.parse_last_msg_id, "
            "       (SELECT COUNT(*) FROM contacts ct "
            "        WHERE ct.tags LIKE '%TG-парсинг: ' || c.title || '%') AS parsed "
            "FROM chats c JOIN account_chats ac ON ac.chat_id=c.id "
            "WHERE ac.account_id=? AND c.tg_chat_id IS NOT NULL "
            "ORDER BY COALESCE(c.members_count,0) DESC, c.title", (account_id,)).fetchall()
        # joined_by — старый способ пометить членство (до появления account_chats):
        # без него чаты, вступленные раньше, в список не попадут.
        extra = conn.execute(
            "SELECT c.id, c.title, c.username, c.tg_chat_id, c.members_count, c.kind, "
            "       c.can_write, c.parse_last_msg_id, 0 AS parsed FROM chats c "
            "WHERE c.joined_by=? AND c.tg_chat_id IS NOT NULL "
            "AND c.id NOT IN (SELECT chat_id FROM account_chats WHERE account_id=?) "
            "ORDER BY COALESCE(c.members_count,0) DESC", (account_id, account_id)).fetchall()
    items = [dict(r) for r in rows] + [dict(r) for r in extra]
    return JSONResponse({"ok": True, "count": len(items), "items": items})


# ------------------- Checko: финансы, учредители, риск-флаги --------------------- #
@app.post("/api/checko/key")
def checko_set_key(payload: dict = Body(...)) -> JSONResponse:
    """Сохранить ключ Checko прямо из пульта.

    Кладём в app_settings, а не в .env: деплой делает git reset --hard, да и доступа
    к серверу у оператора нет. В БД ключ переживает любое обновление кода.
    """
    key = (payload.get("key") or "").strip()
    if not key:
        return JSONResponse({"error": "пустой ключ"}, status_code=400)
    database.init_db()
    with database.get_conn() as conn:
        database.set_setting(conn, "checko_api_key", key)
    from channels.checko import quota
    return JSONResponse({"ok": True, **quota()})


@app.get("/api/checko/quota")
def checko_quota() -> JSONResponse:
    """Сколько запросов Checko осталось на сегодня. Лимит бесплатного тарифа — 100 в
    сутки, и он общий на весь пульт: без этой цифры оператор узнавал бы об исчерпании
    только по отказу посреди пачки."""
    from channels.checko import quota
    return JSONResponse(quota())


@app.post("/api/company/{cid}/checko")
def company_checko(cid: int, payload: dict = Body(default={})) -> JSONResponse:
    """Обогатить одну компанию: реквизиты + (по флагу) выручка и прибыль."""
    from channels.checko import run
    return JSONResponse(run(cid, 1, bool(payload.get("finances"))))


@app.post("/api/companies/checko")
def companies_checko(payload: dict = Body(default={})) -> JSONResponse:
    """Пачкой — по компаниям с ИНН, которых ещё не проверяли. Идёт синхронно: Checko
    отвечает быстро, а оператору важно увидеть остаток лимита, а не «запущено в фоне»."""
    limit = max(1, min(int(payload.get("limit") or 20), 50))
    from channels.checko import run
    return JSONResponse(run(None, limit, bool(payload.get("finances"))))


# ------------------------- Сигналы найма (hh.ru, без ключа) ---------------------- #
@app.get("/api/hh/probe")
def hh_probe() -> JSONResponse:
    """Пускает ли нас hh.ru в поиск. Отдельная ручка, потому что 403 приходит молча:
    без неё пустой результат неотличим от «ни у кого нет вакансий»."""
    from channels.hh_signals import probe
    return JSONResponse(probe())


@app.post("/api/company/{cid}/hh")
def company_hh(cid: int) -> JSONResponse:
    """Проверить одну компанию: есть ли у неё открытые вакансии на hh.ru."""
    from channels.hh_signals import run
    return JSONResponse(run(cid, 1))


@app.post("/api/companies/hh")
def companies_hh(payload: dict = Body(default={})) -> JSONResponse:
    """Пачкой — по компаниям, которых ещё не проверяли. Ключ hh.ru не нужен: чтение
    вакансий у них публичное."""
    limit = max(1, min(int(payload.get("limit") or 20), 100))
    from channels.hh_signals import run
    return JSONResponse(run(None, limit))


# --------------------------- Здоровье парка аккаунтов ---------------------------- #
@app.get("/api/park/health")
def park_health() -> JSONResponse:
    """Одним взглядом: кто реально может работать, а кто только числится.

    Зачем отдельный экран. Раньше состояние было размазано: живость сессии в одной
    колонке, прокси в другой, спам-статус в третьей — и «не проверялось» выглядело
    так же, как «в порядке». На живом парке это выливалось в «инвайтить некем» и
    рассылки, которые молча никуда не уходят: из 41 аккаунта годными оказались 10.
    """
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, label, phone, username, kind, protected, status, warm_stage, "
            "       session_alive, session_state, session_reason, session_checked_at, "
            "       proxy, proxy_alive, proxy_checked_at, spam_status, spam_checked_at, "
            "       tg_session FROM accounts ORDER BY id").fetchall()
        chats = {r["account_id"]: r["n"] for r in conn.execute(
            "SELECT account_id, COUNT(*) n FROM account_chats GROUP BY account_id")}
    park, buckets = [], {
        "ready": [], "no_session": [], "dead_session": [], "unchecked_session": [],
        "dead_proxy": [], "no_proxy": [], "protected": [], "banned": [], "unchecked_spam": [],
    }
    for r in rows:
        d = dict(r)
        d["has_session"] = bool(d.pop("tg_session", None))
        d["chats"] = chats.get(d["id"], 0)
        prot = bool(d.get("protected"))
        alive = d.get("session_alive")
        pxa = d.get("proxy_alive")
        has_px = bool((d.get("proxy") or "").strip())
        # Годен = может прямо сейчас работать: жива сессия, есть живой прокси,
        # не защищён и не забанен. Всё остальное — с причиной, что чинить.
        d["ready"] = (alive == 1 and has_px and pxa != 0 and not prot
                      and d.get("status") != "banned")
        problems = []
        if d.get("status") == "banned":
            problems.append("забанен"); buckets["banned"].append(d["id"])
        if not d["has_session"]:
            problems.append("нет сессии"); buckets["no_session"].append(d["id"])
        elif alive == 0:
            problems.append("сессия отозвана"); buckets["dead_session"].append(d["id"])
        elif alive is None:
            problems.append("сессия не проверялась"); buckets["unchecked_session"].append(d["id"])
        if not has_px:
            problems.append("нет прокси"); buckets["no_proxy"].append(d["id"])
        elif pxa == 0:
            problems.append("прокси мёртв"); buckets["dead_proxy"].append(d["id"])
        if prot:
            buckets["protected"].append(d["id"])
        if not d.get("spam_status"):
            buckets["unchecked_spam"].append(d["id"])
        d["problems"] = problems
        if d["ready"]:
            buckets["ready"].append(d["id"])
        # секреты наружу не отдаём — только факт наличия
        d.pop("proxy", None)
        park.append(d)
    return JSONResponse({
        "total": len(park),
        "counts": {k: len(v) for k, v in buckets.items()},
        "ids": buckets,
        "accounts": park,
    })


@app.post("/api/park/check")
def park_check(payload: dict = Body(default={})) -> JSONResponse:
    """Прогнать проверки по всему парку разом: прокси → сессии → спам-статус.

    Раньше это было три отдельных действия, каждое со своим выделением строк в
    таблице, поэтому у 36 из 41 аккаунта спам-статус не проверялся ни разу.
    Порядок важен: сперва прокси (через мёртвый канал сессия не ответит и будет
    ложно похоронена), потом сессии, и только у живых — @SpamBot.
    """
    what = payload.get("what") or "all"
    database.init_db()
    with database.get_conn() as conn:
        with_px = [r["id"] for r in conn.execute(
            "SELECT id FROM accounts WHERE proxy IS NOT NULL AND proxy<>''").fetchall()]
        with_sess = [r["id"] for r in conn.execute(
            "SELECT id FROM accounts WHERE tg_session IS NOT NULL AND tg_session<>''").fetchall()]
        # @SpamBot спрашиваем только у тех, кто отвечает: у мёртвой сессии это пустой
        # заход, а у защищённых лишний повод дёргать рабочий номер.
        for_spam = [r["id"] for r in conn.execute(
            "SELECT id FROM accounts WHERE tg_session IS NOT NULL AND tg_session<>'' "
            "AND COALESCE(session_alive,1)=1 AND COALESCE(protected,0)=0 "
            "AND COALESCE(status,'')<>'banned'").fetchall()]
    started = {}
    if what in ("all", "proxy") and with_px:
        _spawn("channels.proxy_check", "--ids", ",".join(str(i) for i in with_px))
        started["proxy"] = len(with_px)
    if what in ("all", "session") and with_sess:
        _spawn("channels.session_check", "--ids", ",".join(str(i) for i in with_sess))
        started["session"] = len(with_sess)
    if what in ("all", "spam") and for_spam:
        # Одним процессом: health.py без --id сам идёт по всем аккаунтам с паузами.
        # Плодить по процессу на аккаунт нельзя — это 20+ одновременных диалогов с
        # @SpamBot с разных сессий, то есть ровно тот почерк, за который и наказывают.
        _spawn("channels.health")
        started["spam"] = len(for_spam)
    if not started:
        return JSONResponse({"ok": False, "error": "нечего проверять"})
    return JSONResponse({"ok": True, "started": started,
                         "note": "идёт в фоне, результат подтянется в таблицу по мере готовности"})


# --------------------------- Инвайтинг (раздел «Ресурсы») ------------------------ #
@app.get("/api/invite/overview")
def invite_overview() -> JSONResponse:
    """Сводка раздела: наши группы (куда можно звать) и остаток суточных лимитов.

    «Наша группа» здесь — та, где состоит хотя бы один НЕзащищённый аккаунт: только
    из-под такого можно кого-то пригласить.
    """
    database.init_db()
    with database.get_conn() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS invite_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL,
                contact_id INTEGER, tg_user_id INTEGER, account_id INTEGER,
                result TEXT, detail TEXT, created_at TEXT DEFAULT (datetime('now')))""")
        chats = conn.execute(
            "SELECT c.id, c.title, c.username, COUNT(DISTINCT ac.account_id) accs "
            "FROM chats c JOIN account_chats ac ON ac.chat_id=c.id "
            "JOIN accounts a ON a.id=ac.account_id "
            "WHERE COALESCE(a.protected,0)=0 AND COALESCE(a.session_alive,1)=1 "
            "GROUP BY c.id ORDER BY accs DESC, c.title LIMIT 100").fetchall()
        today = {r["account_id"]: r["n"] for r in conn.execute(
            "SELECT account_id, COUNT(*) n FROM invite_log "
            "WHERE date(created_at)=date('now') AND result='ok' GROUP BY account_id")}
        stats = conn.execute(
            "SELECT result, COUNT(*) n FROM invite_log GROUP BY result").fetchall()
        recent = conn.execute(
            "SELECT il.created_at, il.result, il.detail, c.title chat, a.label acc, "
            "       ct.name person FROM invite_log il "
            "LEFT JOIN chats c ON c.id=il.chat_id "
            "LEFT JOIN accounts a ON a.id=il.account_id "
            "LEFT JOIN contacts ct ON ct.id=il.contact_id "
            "ORDER BY il.id DESC LIMIT 20").fetchall()
    from channels.invite_users import DAILY_CAP
    blocker = None
    if not chats:
        # Пустой список читается как «раздел сломан». Объясняем настоящую причину:
        # чаще всего аккаунты в группах есть, но их сессии мертвы (приглашать нечем),
        # либо живые аккаунты просто никуда не вступили.
        with database.get_conn() as conn:
            dead_in_chats = conn.execute(
                "SELECT COUNT(DISTINCT a.id) n FROM accounts a "
                "JOIN account_chats ac ON ac.account_id=a.id "
                "WHERE COALESCE(a.protected,0)=0 AND COALESCE(a.session_alive,1)<>1").fetchone()["n"]
            live_no_chats = conn.execute(
                "SELECT COUNT(*) n FROM accounts a WHERE COALESCE(a.protected,0)=0 "
                "AND COALESCE(a.session_alive,1)=1 AND a.tg_session IS NOT NULL AND a.tg_session<>'' "
                "AND a.id NOT IN (SELECT account_id FROM account_chats)").fetchone()["n"]
            prot_in_chats = conn.execute(
                "SELECT COUNT(DISTINCT a.id) n FROM accounts a "
                "JOIN account_chats ac ON ac.account_id=a.id "
                "WHERE COALESCE(a.protected,0)=1").fetchone()["n"]
        parts = []
        if dead_in_chats:
            parts.append(f"{dead_in_chats} аккаунт(ов) состоят в группах, но их сессии мертвы "
                         f"— перелогиньте их в «Аккаунтах» (🔌 Подключить)")
        if live_no_chats:
            parts.append(f"{live_no_chats} живых аккаунтов пока никуда не вступили "
                         f"— вступите ими выше или в «Парсинге»")
        if prot_in_chats:
            parts.append(f"{prot_in_chats} защищённых в группах не в счёт: рабочими номерами "
                         f"не приглашаем")
        blocker = "; ".join(parts) or "нет групп, где состоит хоть один наш незащищённый аккаунт"
    return JSONResponse({
        "daily_cap": DAILY_CAP,
        "chats": [dict(r) for r in chats],
        "used_today": sum(today.values()),
        "stats": {r["result"]: r["n"] for r in stats},
        "recent": [dict(r) for r in recent],
        "blocker": blocker,
    })


@app.get("/api/invite/audience")
def invite_audience(chat_id: int, source: str = "", tag: str = "") -> JSONResponse:
    """Сколько людей можно позвать в эту группу (ещё не звали, есть Telegram-id)."""
    database.init_db()
    with database.get_conn() as conn:
        sql = ("SELECT COUNT(*) n FROM contacts WHERE tg_user_id IS NOT NULL "
               "AND deleted_at IS NULL AND id NOT IN "
               "(SELECT contact_id FROM invite_log WHERE chat_id=? AND contact_id IS NOT NULL)")
        params: list = [chat_id]
        if source:
            sql += " AND source=?"
            params.append(source)
        if tag:
            sql += " AND COALESCE(tags,'') LIKE ?"
            params.append(f"%{tag}%")
        try:
            n = conn.execute(sql, params).fetchone()["n"]
        except Exception:  # noqa: BLE001 — журнала ещё нет
            n = 0
        srcs = [r["source"] for r in conn.execute(
            "SELECT source, COUNT(*) n FROM contacts WHERE source IS NOT NULL "
            "AND tg_user_id IS NOT NULL AND deleted_at IS NULL "
            "GROUP BY source ORDER BY n DESC LIMIT 30").fetchall()]
    return JSONResponse({"count": n, "sources": srcs})


@app.post("/api/invite/run")
def invite_run(payload: dict = Body(...)) -> JSONResponse:
    """Пригласить пачку. Лимиты и паузы держит channels.invite_users — здесь только
    передаём параметры и ждём его JSON-сводку."""
    chat_id = int(payload.get("chat_id") or 0)
    if not chat_id:
        return JSONResponse({"error": "выбери группу"}, status_code=400)
    args = ["channels.invite_users", "--chat", str(chat_id),
            "--limit", str(max(1, min(int(payload.get("limit") or 10), 30)))]
    if payload.get("source"):
        args += ["--source", str(payload["source"])]
    if payload.get("tag"):
        args += ["--tag", str(payload["tag"])]
    if payload.get("account_ids"):
        ids = [str(int(a)) for a in payload["account_ids"]]
        if ids:
            args += ["--accounts", ",".join(ids)]
    if payload.get("dry"):
        args.append("--dry")
    # Приглашения идут с паузами 45-110с — заход из 10 человек это до 20 минут.
    res = _run_capture(args, timeout=2400)
    data = _last_json(res.get("output"))
    if data is None:
        tail = (res.get("output") or "").strip()[-300:]
        return JSONResponse({"ok": False, "error": "не отчитался. Лог: " + (tail or "(пусто)")})
    return JSONResponse(data)


# ---- Расписания парсинга: те же цели, что и ручной запуск, но по таймеру ---- #
@app.get("/api/parse/schedules")
def parse_schedules_list() -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute("SELECT * FROM parse_schedules ORDER BY id DESC").fetchall()
    return JSONResponse([dict(r) for r in rows])


@app.post("/api/parse/schedules")
def parse_schedules_create(payload: dict = Body(...)) -> JSONResponse:
    target = (payload.get("target") or "").strip()
    if not target:
        return JSONResponse({"error": "укажи @чат/ссылку или поисковый запрос"}, status_code=400)
    # Без выбранного рабочего аккаунта расписание уйдёт на главный номер из .env —
    # его массово гонять нельзя (см. channels/tg_parser.run: ResolveUsername ловит
    # FloodWait на сутки), а сам номер часто и не авторизован вовсе, что рушит заход
    # на первой строке (get_me() -> None -> AttributeError). Разовый ручной запуск
    # («Запустить» без сохранения в расписание) может себе это позволить — там
    # оператор рядом и видит результат сразу; постоянная задача — нет.
    if not payload.get("account_id"):
        return JSONResponse({"error": "для постоянной задачи обязательно выбери рабочий аккаунт "
                                      "(«Каким аккаунтом парсить») — на главном номере из .env "
                                      "автоматический цикл гонять нельзя"}, status_code=400)
    mode = payload.get("mode") or "search"
    interval_min = max(15, int(payload.get("interval_min") or 1440))
    with database.get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO parse_schedules (label, target, mode, account_id, source, scan, top, "
            "save, interval_min, enabled) VALUES (?,?,?,?,?,?,?,?,?,1)",
            ((payload.get("label") or "").strip() or None, target, mode,
             int(payload["account_id"]) if payload.get("account_id") else None,
             (payload.get("source") or "").strip() or None,
             int(payload.get("scan") or 2000), int(payload.get("top") or 50),
             1 if payload.get("save", True) else 0, interval_min),
        )
    return JSONResponse({"ok": True, "id": cur.lastrowid})


@app.post("/api/parse/schedules/{sid}/toggle")
def parse_schedules_toggle(sid: int, payload: dict = Body(...)) -> JSONResponse:
    with database.get_conn() as conn:
        conn.execute("UPDATE parse_schedules SET enabled=? WHERE id=?",
                     (1 if payload.get("enabled") else 0, sid))
    return JSONResponse({"ok": True})


@app.post("/api/parse/schedules/{sid}/run_now")
def parse_schedules_run_now(sid: int) -> JSONResponse:
    """Запустить эту задачу немедленно, вне очереди таймера — тот же путь, что и
    фоновый планировщик (_run_one_schedule), чтобы поведение не расходилось."""
    with database.get_conn() as conn:
        row = conn.execute("SELECT * FROM parse_schedules WHERE id=?", (sid,)).fetchone()
    if not row:
        return JSONResponse({"error": "расписание не найдено"}, status_code=404)
    result = _run_one_schedule(dict(row))
    return JSONResponse(result)


@app.delete("/api/parse/schedules/{sid}")
def parse_schedules_delete(sid: int) -> JSONResponse:
    with database.get_conn() as conn:
        conn.execute("DELETE FROM parse_schedules WHERE id=?", (sid,))
    return JSONResponse({"ok": True})


def _run_one_schedule(row: dict) -> dict:
    """Один заход расписания парсинга: те же аргументы, что у ручного /api/parse/run,
    результат — короткая сводка в parse_schedules.last_result и событие в колокольчик."""
    import time
    args = ["channels.tg_parser", "--target", row["target"], "--mode", row["mode"]]
    if row.get("account_id"):
        args += ["--account", str(int(row["account_id"]))]
    if row.get("save"):
        args.append("--save")
    if row.get("source"):
        args += ["--source", row["source"]]
    mode = row["mode"]
    if mode == "members":
        args += ["--limit", str(int(row.get("top") or 500))]
    elif mode in ("active", "all"):
        args += ["--scan", str(int(row.get("scan") or 2000)), "--top", str(int(row.get("top") or 50))]
        # Расписание по определению повторяется на ОДНОМ и том же чате — второй и
        # каждый следующий заход должен смотреть только новое, а не пересканировать
        # --scan сообщений с начала ленты заново. Ручной разовый /api/parse/run
        # инкрементальность не включает сам — там оператор чаще ищет один раз и
        # смотрит результат, а не гоняет постоянный процесс.
        args.append("--incremental")
    elif mode == "search":
        args += ["--limit", str(int(row.get("top") or 30))]
    res = _run_capture(args, timeout=600)
    js = _last_json(res.get("output"))
    who = row.get("label") or row["target"]
    if res.get("ok") and js:
        summary = ", ".join(f"{k}: {v}" for k, v in js.items() if isinstance(v, (int, float, str)))
        level = "good"
    else:
        summary = (res.get("output") or "")[-300:]
        level = "warn"
    with database.get_conn() as conn:
        conn.execute(
            "UPDATE parse_schedules SET last_run_ts=?, last_result=? WHERE id=?",
            (time.time(), summary[:500], row["id"]),
        )
        database.add_event(conn, "parse_schedule", f"🛰️ Расписание парсинга: «{who}»",
                           summary[:500] or "(пусто)", level=level)
    return {"ok": res.get("ok", False), "summary": summary}


# ---- Каталог чатов (Волна C, фаза 1: анализ + админы) --------------------- #
@app.get("/api/chatcat")
def chatcat_list() -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT c.*, (SELECT COUNT(*) FROM chat_admins a WHERE a.chat_id=c.id) AS admins_count, "
            # откуда чат приехал: «похож на Хартманна» должно читаться в карточке,
            # а не восстанавливаться из прозы в notes
            "(SELECT p.title FROM chats p WHERE p.id=c.parent_chat_id) AS parent_title, "
            "(SELECT COUNT(*) FROM channel_posts cp WHERE cp.chat_id=c.id) AS posts_count "
            "FROM chats c ORDER BY c.members_count DESC, c.id DESC"
        ).fetchall()
    return JSONResponse([dict(r) for r in rows])


@app.get("/api/chatcat/scan_progress")
def chatcat_scan_progress() -> JSONResponse:
    """Прогресс массового скана для пульта.

    ВАЖНО: объявлен ДО /api/chatcat/{chat_id} — FastAPI матчит роуты по порядку, и
    динамический {chat_id} проглотил бы «scan_progress», пытаясь привести его к int.
    """
    with database.get_conn() as conn:
        raw = database.get_setting(conn, "chatscan_progress", None)
    if not raw:
        return JSONResponse({"running": False})
    try:
        return JSONResponse(json.loads(raw))
    except ValueError:
        return JSONResponse({"running": False})


@app.get("/api/chatcat/research/summary")
def chatcat_research_summary() -> JSONResponse:
    """Очередь и журнал read-only исследования групп.

    Этот endpoint намеренно не запускает Telegram-клиент: исследовательский
    слот исполняется только внутри обычного прогрева на стадиях 5--7.
    """
    database.init_db()
    with database.get_conn() as conn:
        totals = conn.execute(
            "SELECT COALESCE(research_status,'new') status, COUNT(*) count "
            "FROM chats GROUP BY COALESCE(research_status,'new')"
        ).fetchall()
        recent = conn.execute(
            "SELECT r.id, r.chat_id, r.account_id, r.status, r.error, r.created_at, r.finished_at, "
            "c.title chat_title, COALESCE(a.label,a.username,a.phone,'#'||r.account_id) account_label "
            "FROM chat_research_runs r JOIN chats c ON c.id=r.chat_id "
            "LEFT JOIN accounts a ON a.id=r.account_id ORDER BY r.id DESC LIMIT 12"
        ).fetchall()
        assigned = conn.execute(
            "SELECT c.id, c.title, c.username, c.research_assigned_at, "
            "COALESCE(a.label,a.username,a.phone,'#'||c.research_account_id) account_label "
            "FROM chats c LEFT JOIN accounts a ON a.id=c.research_account_id "
            "WHERE c.research_status='assigned' ORDER BY c.research_assigned_at LIMIT 20"
        ).fetchall()
    return JSONResponse({
        "totals": {r["status"]: r["count"] for r in totals},
        "assigned": [dict(r) for r in assigned],
        "recent": [dict(r) for r in recent],
    })


@app.get("/api/chatcat/quality")
def chatcat_quality_status() -> JSONResponse:
    """Сколько чатов разобрано и какой расклад по вердиктам."""
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT COALESCE(verdict,'—') v, COALESCE(verdict_src,'') src, COUNT(*) c "
            "FROM chats GROUP BY v, src").fetchall()
        left = conn.execute(
            "SELECT COUNT(*) c FROM chats WHERE COALESCE(verdict,'')='' "
            "AND ((username IS NOT NULL AND username<>'') "
            "OR (in_account='yes' AND tg_chat_id IS NOT NULL))").fetchone()["c"]
    by: dict = {}
    for r in rows:
        by.setdefault(r["v"], {"ai": 0, "человек": 0})
        by[r["v"]][r["src"] if r["src"] in ("ai", "человек") else "ai"] += r["c"]
    return JSONResponse({"left": left, "by_verdict": by})


@app.post("/api/chatcat/quality")
def chatcat_quality_run(payload: dict = Body(default={})) -> JSONResponse:
    """Разобрать порцию чатов: прочитать выборку сообщений и поставить
    предварительный вердикт (channels/chat_quality). Решения человека не трогает."""
    limit = max(1, min(int(payload.get("limit") or 50), 300))
    args = ["channels.chat_quality", "--all", "--limit", str(limit)]
    if payload.get("only_new", True):
        args.append("--only-new")
    res = _run_capture(args, timeout=1800)
    data = _last_json(res.get("output"))
    if data is None:
        tail = (res.get("output") or "").strip()[-400:]
        return JSONResponse({"ok": False, "error": "разбор не отчитался. Лог: " + (tail or "(пусто)")})
    data["log"] = (res.get("output") or "").splitlines()[-25:]
    return JSONResponse(data)


@app.get("/api/chatcat/backfill")
def chatcat_backfill_status() -> JSONResponse:
    """Сколько чатов ещё без tg_chat_id + настройки авто-дозаполнения.

    Без tg_chat_id рвётся связка «в каком чате найден человек» (досье джойнит
    tg_user_posts.chat_id → chats.tg_chat_id), и в карточке лида пропадает источник."""
    database.init_db()
    with database.get_conn() as conn:
        left = conn.execute(
            "SELECT COUNT(*) c FROM chats WHERE tg_chat_id IS NULL "
            "AND username IS NOT NULL AND username<>''").fetchone()["c"]
        done = conn.execute("SELECT COUNT(*) c FROM chats WHERE tg_chat_id IS NOT NULL").fetchone()["c"]
        return JSONResponse({
            "left": left, "done": done,
            "auto": database.get_setting(conn, "backfill_auto", "off") == "on",
            "interval_h": int(database.get_setting(conn, "backfill_interval_min", "360")) // 60,
            "limit": int(database.get_setting(conn, "backfill_limit", "100")),
            "last_run": database.get_setting(conn, "backfill_last_run", None),
        })


@app.post("/api/chatcat/backfill")
def chatcat_backfill_set(payload: dict = Body(default={})) -> JSONResponse:
    """Включить/настроить авто-дозаполнение. run=true — прогнать одну порцию сейчас."""
    with database.get_conn() as conn:
        if "auto" in payload:
            database.set_setting(conn, "backfill_auto", "on" if payload.get("auto") else "off")
        if payload.get("interval_h"):
            database.set_setting(conn, "backfill_interval_min",
                                 str(max(1, int(payload["interval_h"])) * 60))
        if payload.get("limit"):
            database.set_setting(conn, "backfill_limit",
                                 str(max(10, min(int(payload["limit"]), 500))))
    if payload.get("run"):
        return JSONResponse(_run_capture(
            ["channels.backfill", "--chats", "--limit", str(payload.get("limit") or 100)],
            timeout=1800))
    return JSONResponse({"ok": True})


@app.post("/api/chatcat/tgstat")
def chatcat_tgstat(payload: dict = Body(...)) -> JSONResponse:
    """Пополнить каталог из TGStat по фильтрам (категория/страна/размер).

    ВАЖНО: объявлен ДО /api/chatcat/{chat_id} — иначе FastAPI попытается привести
    «tgstat» к int (та же ловушка, что со scan_progress выше)."""
    q = (payload.get("q") or "").strip()
    if not q:
        return JSONResponse({"error": "нужен поисковый запрос"}, status_code=400)
    args = ["channels.tgstat", "--search", q, "--save",
            "--limit", str(max(1, min(int(payload.get("limit") or 100), 500))),
            "--country", (payload.get("country") or "ru")]
    if payload.get("category"):
        args += ["--category", str(payload["category"])]
    if payload.get("min_members"):
        args += ["--min-members", str(int(payload["min_members"]))]
    if payload.get("groups_only"):
        args.append("--groups-only")
    elif payload.get("channels_only"):
        args.append("--channels-only")
    return JSONResponse(_run_capture(args, timeout=300))


@app.get("/api/chatcat/{chat_id}")
def chatcat_detail(chat_id: int) -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        row = conn.execute("SELECT * FROM chats WHERE id=?", (chat_id,)).fetchone()
        if not row:
            return JSONResponse({"error": "not found"}, status_code=404)
        admins = conn.execute(
            "SELECT id, tg_user_id, username, name FROM chat_admins WHERE chat_id=? ORDER BY id",
            (chat_id,),
        ).fetchall()
        # мои агенты в этом чате: tg-ссылка на агента + ссылка на его карточку в AXIOM
        agents = conn.execute(
            "SELECT a.id, a.label, a.username, a.status FROM account_chats ac "
            "JOIN accounts a ON a.id=ac.account_id WHERE ac.chat_id=? ORDER BY a.id",
            (chat_id,),
        ).fetchall()
    d = dict(row); d["admins"] = [dict(a) for a in admins]
    d["agents"] = [dict(a) for a in agents]
    return JSONResponse(d)


@app.post("/api/chatcat")
def chatcat_create(payload: dict = Body(...)) -> JSONResponse:
    target = (payload.get("target") or payload.get("username") or "").strip()
    if not target:
        return JSONResponse({"error": "укажи @username или ссылку чата"}, status_code=400)
    username = target.lstrip("@") if not target.startswith("http") and "t.me/" not in target else None
    link = target if (target.startswith("http") or "t.me/" in target) else None
    with database.get_conn() as conn:
        if username:
            ex = conn.execute("SELECT id FROM chats WHERE username=?", (username,)).fetchone()
            if ex:
                return JSONResponse({"ok": True, "id": ex["id"], "existing": True})
        cur = conn.execute(
            "INSERT INTO chats (title, username, link, topic, status) VALUES (?,?,?,?, 'new')",
            (payload.get("title") or username or link, username, link, payload.get("topic") or None),
        )
    return JSONResponse({"ok": True, "id": cur.lastrowid})


@app.post("/api/chatcat/{chat_id}/update")
def chatcat_update(chat_id: int, payload: dict = Body(...)) -> JSONResponse:
    sets, vals = [], []
    for k in ("title", "topic", "city", "notes", "status", "link", "can_write", "favorite", "verdict"):
        if k in payload:
            v = (1 if payload.get(k) else 0) if k == "favorite" else (payload.get(k) or None)
            sets.append(f"{k}=?"); vals.append(v)
    if not sets:
        return JSONResponse({"ok": True})
    if "verdict" in payload:   # вердикт из карточки ставит человек — метим источник
        sets += ["verdict_src='человек'", "verdict_at=datetime('now')"]
    vals.append(chat_id)
    with database.get_conn() as conn:
        conn.execute(f"UPDATE chats SET {', '.join(sets)} WHERE id=?", vals)
    return JSONResponse({"ok": True})


@app.post("/api/chatcat/scan_all")
def chatcat_scan_all(payload: dict = Body(...)) -> JSONResponse:
    """Массовый скан каталога рабочими аккаунтами (фоном). Заполняет участников,
    активность, «могу писать», админов; несуществующие чаты помечает вердиктом «мёртвый»."""
    database.init_db()
    favorites = bool(payload.get("favorites"))
    rescan = bool(payload.get("rescan"))
    limit = payload.get("limit")
    args = ["channels.chat_scan_all"]
    if favorites:
        args.append("--favorites")
    if rescan:
        args.append("--rescan")
    if limit:
        args += ["--limit", str(int(limit))]
    # source — сканировать только один импорт (напр. 2gis_realty_rf), не весь каталог
    source = (payload.get("source") or "").strip()
    if source:
        args += ["--source", source]
    if payload.get("accounts"):   # только эти рабочие аккаунты
        args += ["--accounts", ",".join(str(int(a)) for a in payload["accounts"])]
    with database.get_conn() as conn:
        where = "last_scanned_at IS NULL AND " if not rescan else ""
        fav = "AND COALESCE(favorite,0)=1" if favorites else ""
        src = "AND source=?" if source else ""
        n = conn.execute(
            f"SELECT COUNT(*) c FROM chats WHERE {where}"
            f"(username IS NOT NULL AND username<>'' OR link IS NOT NULL AND link<>'') "
            f"AND (verdict IS NULL OR verdict<>'мёртвый') {fav} {src}",
            ((source,) if source else ())
        ).fetchone()["c"]
        workers = conn.execute(
            "SELECT COUNT(*) c FROM accounts WHERE tg_session IS NOT NULL AND tg_session<>'' "
            "AND COALESCE(protected,0)=0 AND session_alive=1 AND frozen_at IS NULL "
            "AND COALESCE(status,'')<>'banned'"
        ).fetchone()["c"]
        database.set_setting(conn, "chatscan_stop", "0")
    if not n:
        return JSONResponse({"error": "нечего сканировать — всё уже просканировано"}, status_code=400)
    _spawn(*args)
    return JSONResponse({"ok": True, "queued": n, "workers": workers})


@app.post("/api/chatcat/scan_stop")
def chatcat_scan_stop() -> JSONResponse:
    """Мягкая остановка: воркеры дочитывают текущий чат и выходят."""
    with database.get_conn() as conn:
        database.set_setting(conn, "chatscan_stop", "1")
    return JSONResponse({"ok": True, "stopped": True})


@app.post("/api/chatcat/verdict")
def chatcat_verdict(payload: dict = Body(...)) -> JSONResponse:
    """Массовый аппрув: пометить выбранные чаты годными/негодными. Решение человека
    приоритетнее ИИ — помечаем verdict_src='человек', чтобы ИИ его потом не перетёр."""
    ids = []
    for x in (payload.get("ids") or []):
        try:
            ids.append(int(x))
        except (TypeError, ValueError):
            continue
    verdict = (payload.get("verdict") or "").strip()
    if not ids:
        return JSONResponse({"error": "не выбран ни один чат"}, status_code=400)
    if verdict not in ("годен", "не годен", "на проверку", "мёртвый", ""):
        return JSONResponse({"error": "плохой вердикт"}, status_code=400)
    qm = ",".join("?" * len(ids))
    with database.get_conn() as conn:
        if verdict == "":     # снять вердикт
            conn.execute(f"UPDATE chats SET verdict=NULL, verdict_src=NULL, verdict_at=NULL "
                         f"WHERE id IN ({qm})", ids)
        else:
            conn.execute(f"UPDATE chats SET verdict=?, verdict_src='человек', "
                         f"verdict_at=datetime('now') WHERE id IN ({qm})", (verdict, *ids))
    return JSONResponse({"ok": True, "updated": len(ids), "verdict": verdict})


@app.post("/api/chatcat/{chat_id}/enrich")
def chatcat_enrich(chat_id: int) -> JSONResponse:
    """Переобогатить чат ИИ (тема/город/описание/предварительный вердикт) без полного
    пересканирования. Раньше этот роут был обещан в докстроке agent/enrich_chat.py,
    но его не существовало — обогатить можно было только полным ре-сканом."""
    with database.get_conn() as conn:
        row = conn.execute("SELECT username, link FROM chats WHERE id=?", (chat_id,)).fetchone()
    if not row:
        return JSONResponse({"error": "чат не найден"}, status_code=404)
    target = row["username"] or row["link"]
    if not target:
        return JSONResponse({"error": "у чата нет ни @username, ни ссылки"}, status_code=400)
    res = _run_capture(["channels.chat_scan", "--target", target, "--id", str(chat_id)], timeout=180)
    return JSONResponse(res)


@app.get("/api/chatcat/{chat_id}/report")
def chatcat_report(chat_id: int, days: int = 30) -> JSONResponse:
    """Отчёт по каналу: объём, ритм, охват, о чём пишут, что зашло.

    Только чтение базы — Telegram не трогаем. Поэтому периоды можно перебирать
    сколько угодно: сбор постов делается отдельной кнопкой (см. /report/collect)."""
    from channels.channel_report import analyze
    return JSONResponse(analyze(chat_id, max(1, min(int(days or 30), 365))))


@app.post("/api/chatcat/{chat_id}/report/collect")
def chatcat_report_collect(chat_id: int, payload: dict = Body(default={})) -> JSONResponse:
    """Сходить в Telegram за свежими постами канала (долго — отдельным процессом)."""
    days = max(1, min(int(payload.get("days") or 30), 365))
    limit = max(10, min(int(payload.get("limit") or 500), 3000))
    with database.get_conn() as conn:
        row = conn.execute("SELECT title, username, tg_chat_id FROM chats WHERE id=?",
                           (chat_id,)).fetchone()
    if not row:
        return JSONResponse({"error": "чат не найден"}, status_code=404)
    if not row["username"] and not row["tg_chat_id"]:
        return JSONResponse({"error": "у чата нет ни @username, ни telegram-id — "
                                      "нечем адресовать. Сначала «Просканировать»."},
                            status_code=400)
    res = _run_capture(["channels.channel_report", "--chat", str(chat_id),
                        "--collect", "--days", str(days), "--limit", str(limit)],
                       timeout=600)
    # Модуль печатает сводку JSON последней строкой. Без разбора наружу уходило
    # только {ok, output}, и фронт показывал «готово» даже когда сбор упал (нет
    # сессии у аккаунта прослушки, канал недоступен, FloodWait) — кнопка молчала,
    # а постов не прибавлялось. Отдаём разобранный результат и причину.
    data = _last_json(res.get("output"))
    if data is None:
        tail = (res.get("output") or "").strip()[-400:]
        return JSONResponse({"ok": False,
                             "error": "модуль не вернул результат. Лог: " + (tail or "(пусто)")},
                            status_code=200)
    if not data.get("ok"):
        data.setdefault("error", "сбор не удался")
    return JSONResponse(data)


@app.post("/api/chatcat/inventory")
def chatcat_inventory() -> JSONResponse:
    """Инвентаризация: занести чаты личного аккаунта в каталог (только чтение)."""
    res = _run_capture(["channels.chat_inventory"], timeout=240)
    return JSONResponse({"ok": res.get("ok"), "output": res.get("output")})


@app.post("/api/chats/join")
def chats_join(payload: dict = Body(default={})) -> JSONResponse:
    """Разослать армию по чатам каталога (авто-вступление). per — сколько новых чатов
    на аккаунт за заход; favorites — только ⭐ избранные. Возвращает отчёт куда получилось."""
    per = max(1, min(int(payload.get("per") or 3), 15))
    args = ["channels.chat_join", "--per", str(per)]
    if payload.get("favorites"):
        args.append("--favorites")
    res = _run_capture(args, timeout=1500)
    info = {}
    try:
        info = json.loads((res.get("output") or "").strip().split("\n")[-1])
    except Exception:  # noqa: BLE001
        pass
    return JSONResponse({"ok": res.get("ok") and info.get("ok", True),
                         "joined": info.get("joined"), "failed": info.get("failed"),
                         "pending": info.get("pending"),
                         "accounts": info.get("accounts"), "report": info.get("report"),
                         "daily_cap": info.get("daily_cap"), "capped": info.get("capped") or [],
                         "error": info.get("error"), "output": res.get("output")})


@app.get("/api/coverage")
def coverage() -> JSONResponse:
    """Отчёт покрытия: сколько агентов в скольких чатах, разбивка по аккаунтам и чатам."""
    database.init_db()
    with database.get_conn() as conn:
        per_acc = [dict(r) for r in conn.execute(
            "SELECT ac.account_id AS id, a.label, a.status, COUNT(*) AS chats "
            "FROM account_chats ac JOIN accounts a ON a.id=ac.account_id "
            "GROUP BY ac.account_id ORDER BY chats DESC")]
        chats_covered = conn.execute("SELECT COUNT(DISTINCT chat_id) c FROM account_chats").fetchone()["c"]
        memberships = conn.execute("SELECT COUNT(*) c FROM account_chats").fetchone()["c"]
        joinable = conn.execute(
            "SELECT COUNT(*) c FROM accounts WHERE tg_session IS NOT NULL AND tg_session<>'' "
            "AND status IN ('active','warming') AND COALESCE(protected,0)=0").fetchone()["c"]
        catalog = conn.execute(
            "SELECT COUNT(*) c FROM chats WHERE (username IS NOT NULL AND username<>'') "
            "OR link LIKE '%t.me/+%' OR link LIKE '%joinchat%'").fetchone()["c"]
        chats = [dict(r) for r in conn.execute(
            "SELECT c.id, c.title, c.username, c.members_count, COUNT(ac.account_id) AS agents "
            "FROM account_chats ac JOIN chats c ON c.id=ac.chat_id "
            "GROUP BY ac.chat_id ORDER BY agents DESC, c.members_count DESC LIMIT 200")]
    return JSONResponse({"joinable_accounts": joinable, "chats_covered": chats_covered,
                         "memberships": memberships, "catalog_joinable": catalog,
                         "per_account": per_acc, "chats": chats})


@app.post("/api/chatcat/{chat_id}/delete")
def chatcat_delete(chat_id: int) -> JSONResponse:
    with database.get_conn() as conn:
        conn.execute("DELETE FROM chat_admins WHERE chat_id=?", (chat_id,))
        # account_chats тоже чистим: раньше связки «аккаунт↔чат» оставались сиротами
        # после удаления чата и завышали «покрытие» (/api/coverage) несуществующими чатами.
        conn.execute("DELETE FROM account_chats WHERE chat_id=?", (chat_id,))
        conn.execute("DELETE FROM chats WHERE id=?", (chat_id,))
    return JSONResponse({"ok": True})


@app.post("/api/chatcat/{chat_id}/scan")
def chatcat_scan(chat_id: int) -> JSONResponse:
    """Анализ чата (чтение): участники + активность + админы. Без вступления."""
    with database.get_conn() as conn:
        row = conn.execute("SELECT username, link FROM chats WHERE id=?", (chat_id,)).fetchone()
    if not row:
        return JSONResponse({"error": "чат не найден"}, status_code=404)
    target = ("@" + row["username"]) if row["username"] else (row["link"] or "")
    if not target:
        return JSONResponse({"error": "у чата нет @username/ссылки для анализа"}, status_code=400)
    res = _run_capture(["channels.chat_scan", "--target", target, "--id", str(chat_id)], timeout=180)
    return JSONResponse({"ok": res.get("ok"), "output": res.get("output")})


@app.post("/api/chatcat/import")
def chatcat_import(payload: dict = Body(...)) -> JSONResponse:
    """Импорт списка чатов из текста (по одной ссылке/username в строке)."""
    try:
        database.init_db()  # инициализируй БД перед импортом
        text = (payload.get("text") or "").strip()
        city = (payload.get("city") or "").strip() or None
        topic = (payload.get("topic") or "").strip() or None
        source = (payload.get("source") or "manual").strip()[:80] or "manual"

        if not text:
            return JSONResponse({"error": "укажи список ссылок или username'ов"}, status_code=400)

        lines = [line.strip() for line in text.split("\n") if line.strip()]
        added, skipped, errors = 0, 0, []

        with database.get_conn() as conn:
            for line in lines:
                try:
                    target = line.strip()
                    if not target:
                        continue

                    username = None
                    link = None
                    title = target

                    if target.startswith("@"):
                        username = target.lstrip("@").split("?")[0].split("/")[0]
                        title = username
                    elif target.startswith("http") or "t.me/" in target:
                        link = target
                        if "t.me/" in target:
                            parts = target.split("t.me/")
                            if len(parts) > 1:
                                extracted = parts[1].split("?")[0].split("/")[0].strip()
                                if extracted and not extracted.startswith("-"):
                                    username = extracted
                        title = username or link
                    else:
                        username = target.split("?")[0].split("/")[0].strip()
                        title = username

                    if not username and not link:
                        skipped += 1
                        continue

                    ex = None
                    if username:
                        ex = conn.execute("SELECT id FROM chats WHERE username=?", (username,)).fetchone()
                    if not ex and link:
                        ex = conn.execute("SELECT id FROM chats WHERE link=?", (link,)).fetchone()

                    if ex:
                        # Повторная загрузка того же списка не создаёт дубль, но
                        # достраивает происхождение старой строки каталога.
                        conn.execute("UPDATE chats SET source=COALESCE(source, ?) WHERE id=?",
                                     (source, ex["id"]))
                        skipped += 1
                        continue

                    conn.execute(
                        "INSERT INTO chats (title, username, link, city, topic, source, status) VALUES (?,?,?,?,?,?,'new')",
                        (title, username, link, city, topic, source),
                    )
                    added += 1
                except Exception as e:
                    if "UNIQUE constraint failed" in str(e):
                        skipped += 1
                    else:
                        errors.append(f"{line}: {str(e)[:80]}")

        return JSONResponse({
            "ok": True,
            "added": added,
            "skipped": skipped,
            "errors": errors[:10],  # только первые 10 ошибок
            "total": added + skipped + len(errors),
        })
    except Exception as e:
        import traceback
        return JSONResponse({
            "ok": False,
            "error": f"Ошибка импорта: {str(e)}",
            "debug": traceback.format_exc()[:500],
        }, status_code=500)


def _join_arg(payload: dict) -> list[str]:
    """Общий флаг «сразу вступить в найденное» для discover/bio_scan/similar.
    Клампим как в /api/chats/join — вступления это самый банируемый шаг."""
    n = int(payload.get("join") or 0)
    return ["--join", str(min(n, 15))] if n > 0 else []


@app.post("/api/chatcat/discover")
def chatcat_discover(payload: dict = Body(default={})) -> JSONResponse:
    """Авто-поиск чатов по нише/запросу (channels.chat_discover) → в каталог со статусом 'new'.
    Синхронно (несколько поисковых запросов с паузами ~1-2 мин), возвращает сводку."""
    niche_id = payload.get("niche_id")
    query = (payload.get("query") or "").strip()
    if not niche_id and not query:
        return JSONResponse({"error": "нужна ниша или поисковый запрос"}, status_code=400)
    args = ["channels.chat_discover"]
    if query:
        args += ["--query", query]
    else:
        args += ["--niche", str(int(niche_id))]
    if payload.get("min_members"):
        args += ["--min-members", str(int(payload["min_members"]))]
    if payload.get("groups_only"):
        args += ["--groups-only"]
    join = _join_arg(payload)
    args += join
    res = _run_capture(args, timeout=1500 if join else 300)
    return JSONResponse({"ok": res.get("ok"), "summary": _last_json(res.get("output")),
                         "output": res.get("output")})


@app.post("/api/chatcat/bio_scan")
def chatcat_bio_scan(payload: dict = Body(default={})) -> JSONResponse:
    """Bio-скан ссылок (channels.bio_links): достаёт из bio лидов ссылки на другие/закрытые
    чаты и заносит их в каталог. Синхронно (резолвы с паузами), возвращает сводку."""
    limit = int(payload.get("limit") or 500)
    join = _join_arg(payload)
    res = _run_capture(["channels.bio_links", "--limit", str(limit), *join],
                       timeout=1500 if join else 300)
    return JSONResponse({"ok": res.get("ok"), "summary": _last_json(res.get("output")),
                         "output": res.get("output")})


@app.post("/api/chatcat/similar")
def chatcat_similar(payload: dict = Body(default={})) -> JSONResponse:
    """Размножение каталога по похожим чатам (channels.chat_similar): рекомендации TG от
    уже найденных чатов. Синхронно; глубже 1 круга — заметно дольше, отсюда большой таймаут."""
    args = ["channels.chat_similar"]
    if payload.get("chat_id"):
        args += ["--chat", str(int(payload["chat_id"]))]
    elif payload.get("favorites"):
        args += ["--favorites"]
    elif payload.get("niche_id"):
        args += ["--niche", str(int(payload["niche_id"]))]
    depth = max(1, min(int(payload.get("depth") or 1), 4))
    args += ["--depth", str(depth)]
    if payload.get("min_members"):
        args += ["--min-members", str(int(payload["min_members"]))]
    if payload.get("groups_only"):
        args += ["--groups-only"]
    if payload.get("max_new"):
        args += ["--max-new", str(int(payload["max_new"]))]
    # Без явного аккаунта модуль уходит в главный из .env, которого на сервере нет,
    # и падает, спрашивая телефон в консоли (EOFError).
    if payload.get("account_id"):
        args += ["--account", str(int(payload["account_id"]))]
    args += _join_arg(payload)
    res = _run_capture(args, timeout=1800 if payload.get("join") else 900)
    return JSONResponse({"ok": res.get("ok"), "summary": _last_json(res.get("output")),
                         "output": res.get("output")})


@app.post("/api/leads/segment")
def leads_segment(payload: dict = Body(default={})) -> JSONResponse:
    """Сегментация базы по сферам (agent.segment): правила по тегам бесплатно,
    остаток — дешёвой моделью. Трогает только контакты без сегмента."""
    args = ["agent.segment", "--limit", str(max(1, min(int(payload.get("limit") or 300), 2000)))]
    if payload.get("rules_only"):
        args += ["--rules-only"]
    if payload.get("renorm"):
        args += ["--renorm"]
    res = _run_capture(args, timeout=1800)
    return JSONResponse({"ok": res.get("ok"), "summary": _last_json(res.get("output")),
                         "output": res.get("output")})


@app.post("/api/maintenance/spam_reset")
def maintenance_spam_reset(payload: dict = Body(default={})) -> JSONResponse:
    """Снять НЕЗАСЛУЖЕННЫЕ автопаузы PeerFlood с номеров, которые ни разу не отправляли.

    ЗАЧЕМ. До 18.09.2026 резолв контакта (_resolve_entity: поиск человека по @нику)
    стоял в одном try с самой отправкой. Telegram лимитирует ПОИСК отдельно и отвечает
    на него тем же PeerFlood — код считал это «слишком много ЛС незнакомцам», крутил
    spam_flood_count, вешал растущую паузу (1→7 дней), а на третьем флуде удалял номер
    из команд всех кампаний. Номера наказывались за письма, которых не отправляли:
    #9324 набрал 7 флудов при НУЛЕ отправок, #9335/#9337/#9340/#9341 — по 4-5. Кампания
    9407 показывала «отправлено 0», потому что система сама выбила собственную команду.

    Причина устранена в channels/campaign_send.py (резолв в своём try + счётчик не
    растёт у номера без отправок), но накопленные метки надо снять — иначе номера
    остаются придержанными за несуществующий проступок.

    Трогаем ТОЛЬКО тех, у кого в campaign_contacts нет ни одной отправки: у кого
    отправки были, флуд мог быть настоящим — их метки не трогаем, это защита от бана.
    """
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, label, COALESCE(spam_flood_count,0) fl FROM accounts "
            "WHERE COALESCE(spam_flood_count,0)>0 "
            "AND (SELECT COUNT(*) FROM campaign_contacts cc WHERE cc.account_id=accounts.id)=0"
        ).fetchall()
        if not rows:
            return JSONResponse({"ok": True, "cleared": 0,
                                 "note": "незаслуженных автопауз нет"})
        if payload.get("dry"):
            return JSONResponse({"ok": True, "dry": True, "would_clear": len(rows),
                                 "accounts": [{"id": r["id"], "label": r["label"],
                                               "floods": r["fl"]} for r in rows]})
        ids = [r["id"] for r in rows]
        marks = ",".join("?" for _ in ids)
        conn.execute(f"UPDATE accounts SET spam_flood_count=0, spam_pause_until=NULL "
                     f"WHERE id IN ({marks})", ids)
        database.add_event(
            conn, "maintenance", f"♻ Снято {len(rows)} незаслуженных автопауз PeerFlood",
            "Номера были придержаны за флуд на ПОИСКЕ контактов, хотя не отправили ни "
            "одного сообщения (баг: резолв и отправка в одном try). Причина исправлена, "
            "метки сняты: " + ", ".join(f"{r['label']} ({r['fl']})" for r in rows),
            level="ok")
    return JSONResponse({"ok": True, "cleared": len(rows),
                         "accounts": [{"id": r["id"], "label": r["label"],
                                       "floods": r["fl"]} for r in rows]})


@app.post("/api/maintenance/pause_recalc")
def maintenance_pause_recalc(payload: dict = Body(default={})) -> JSONResponse:
    """Пересчитать висящие автопаузы PeerFlood по действующей формуле (часы, не сутки).

    ЗАЧЕМ. Паузы ставились как min(n, 7) ДНЕЙ от момента флуда: второй PeerFlood
    выключал номер на двое суток, третий — на трое. 19.09 из-за этого стояла вся
    живая команда 9407: четыре номера не отправляли с 17 сентября, а паузы висели
    до вечера 19-го и до 20-го — шесть боевых аккаунтов, ноль отправок.

    Формула исправлена на 4 → 8 → 12 … часов (потолок сутки), но УЖЕ ЗАПИСАННЫЕ в
    базу даты от этого не меняются: номер продолжает стоять по старому расчёту.
    Здесь пересчитываем их от времени последней отправки аккаунта — то есть от
    события, за которое пауза и была назначена.

    Счётчик spam_flood_count НЕ трогаем: это память о настоящих флудах, она нужна
    для роста паузы и для вывода номера из команды на третьем.
    """
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, label, COALESCE(spam_flood_count,1) fl, spam_pause_until, "
            "  datetime((SELECT MAX(sent_at) FROM campaign_contacts cc "
            "            WHERE cc.account_id=accounts.id), "
            "           '+' || MIN(4*COALESCE(spam_flood_count,1),24) || ' hour') AS new_until "
            "FROM accounts WHERE spam_pause_until IS NOT NULL "
            "AND spam_pause_until > datetime('now')"
        ).fetchall()
        # Оставляем только те, кому новая формула даёт более раннее снятие.
        fix = [r for r in rows if r["new_until"] and r["new_until"] < r["spam_pause_until"]]
        if not fix:
            return JSONResponse({"ok": True, "updated": 0,
                                 "note": "висящих пауз по старой формуле нет"})
        if payload.get("dry"):
            return JSONResponse({"ok": True, "dry": True, "would_update": len(fix),
                                 "accounts": [{"id": r["id"], "label": r["label"],
                                               "was": r["spam_pause_until"],
                                               "now": r["new_until"]} for r in fix]})
        freed = 0
        for r in fix:
            # Пауза уже истекла по новой формуле — снимаем совсем; иначе переносим.
            if r["new_until"] <= _dtmod.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"):
                conn.execute("UPDATE accounts SET spam_pause_until=NULL WHERE id=?", (r["id"],))
                freed += 1
            else:
                conn.execute("UPDATE accounts SET spam_pause_until=? WHERE id=?",
                             (r["new_until"], r["id"]))
        database.add_event(
            conn, "maintenance", f"♻ Пересчитано {len(fix)} автопауз PeerFlood",
            f"Паузы стояли в сутках по старой формуле (до 7 дней) — номера простаивали "
            f"днями при живой команде. Пересчитаны в часы (4→8→12, потолок сутки) от "
            f"времени последней отправки; снято совсем: {freed}. Затронуты: "
            + ", ".join(r["label"] or f"#{r['id']}" for r in fix), level="ok")
    return JSONResponse({"ok": True, "updated": len(fix), "freed": freed,
                         "accounts": [{"id": r["id"], "label": r["label"],
                                       "was": r["spam_pause_until"],
                                       "now": r["new_until"]} for r in fix]})


@app.post("/api/maintenance/backfill")
def maintenance_backfill(payload: dict = Body(default={})) -> JSONResponse:
    """Бэкфилл старых записей (channels.backfill): tg_chat_id у чатов (чинит связку
    «в каком чате найден» в досье) и аватары лидов. Идемпотентно — трогает только пустое."""
    args = ["channels.backfill"]
    if payload.get("chats"):
        args += ["--chats"]
    if payload.get("photos"):
        args += ["--photos"]
    if len(args) == 1:
        return JSONResponse({"error": "нечего дозаполнять: укажи chats и/или photos"}, status_code=400)
    args += ["--limit", str(max(1, min(int(payload.get("limit") or 200), 1000)))]
    res = _run_capture(args, timeout=1800)
    return JSONResponse({"ok": res.get("ok"), "summary": _last_json(res.get("output")),
                         "output": res.get("output")})


# ---- Ниши и прослушка чатов по ключам (лиды по нишам) --------------------- #
@app.get("/api/niches")
def niches_list() -> JSONResponse:
    """Ниши + КАЧЕСТВО их улова.

    Ниша, набранная из названий услуг («нужен сайт», «разработка лендинга»), ловит
    не заказчиков, а конкурентов: этими же словами исполнитель описывает себя в
    рекламе. На живой базе это дало 275 конкурентов на 3 клиента — и понять причину
    по интерфейсу было нельзя, находки просто «не появлялись» в фильтре «клиенты».
    Теперь доля видна прямо на карточке ниши, а при явном перекосе пульт говорит,
    что менять."""
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute("SELECT * FROM niches ORDER BY id").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            st = conn.execute(
                "SELECT COUNT(*) AS total, "
                "SUM(CASE WHEN intent='client' THEN 1 ELSE 0 END) AS client, "
                "SUM(CASE WHEN intent='vendor' THEN 1 ELSE 0 END) AS vendor "
                "FROM chat_hits WHERE niche_id=?", (r["id"],)
            ).fetchone()
            total = st["total"] or 0
            client = st["client"] or 0
            d["hits"] = {"total": total, "client": client, "vendor": st["vendor"] or 0,
                         "client_share": round(100.0 * client / total, 1) if total else None}
            # Совет даём только когда выборки хватает, чтобы не пугать на пяти находках.
            d["advice"] = ("Ключи ловят рекламу, а не заказчиков: почти все находки — "
                           "конкуренты. Так бывает, когда ключи это названия услуг "
                           "(«нужен сайт», «разработка бота») — ими исполнитель "
                           "описывает себя. Замени на то, КАК просит клиент: "
                           "«посоветуйте», «кто может сделать», «ищу подрядчика»."
                           ) if total >= 30 and client / total < 0.05 else None
            out.append(d)
    return JSONResponse(out)


@app.post("/api/niches")
def niche_create(payload: dict = Body(...)) -> JSONResponse:
    name = (payload.get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "нужно название ниши"}, status_code=400)
    with database.get_conn() as conn:
        # hunt_mode — кого эта ниша складывает в «Запросы»: clients (по умолчанию),
        # vendors (изучать рынок/продавать исполнителям) или all.
        mode = (payload.get("hunt_mode") or "clients").strip()
        if mode not in ("clients", "vendors", "all"):
            mode = "clients"
        cur = conn.execute(
            "INSERT INTO niches (name, keywords, active, hunt_mode) VALUES (?,?,1,?)",
            (name, payload.get("keywords") or "", mode))
    return JSONResponse({"ok": True, "id": cur.lastrowid})


@app.post("/api/niche/{nid}/update")
def niche_update(nid: int, payload: dict = Body(...)) -> JSONResponse:
    sets, vals = [], []
    for k in ("name", "keywords", "active", "hunt_mode"):
        if k in payload:
            if k == "active":
                v = int(bool(payload[k]))
            elif k == "hunt_mode":
                v = (payload.get(k) or "clients").strip()
                if v not in ("clients", "vendors", "all"):
                    v = "clients"
            else:
                v = payload.get(k) or ""
            sets.append(f"{k}=?"); vals.append(v)
    if not sets:
        return JSONResponse({"ok": True})
    vals.append(nid)
    with database.get_conn() as conn:
        conn.execute(f"UPDATE niches SET {', '.join(sets)} WHERE id=?", vals)
    return JSONResponse({"ok": True})


@app.post("/api/niche/{nid}/delete")
def niche_delete(nid: int) -> JSONResponse:
    with database.get_conn() as conn:
        conn.execute("DELETE FROM niches WHERE id=?", (nid,))
    return JSONResponse({"ok": True})


@app.post("/api/niche/{nid}/enrich")
def niche_enrich(nid: int) -> JSONResponse:
    """Обогатить ключевые слова ниши моделью из config.MODEL (генерирует новые ключи)."""
    from agent import llm
    if not llm.available(config.MODEL):
        return JSONResponse({"error": f"нет ключа под модель «{config.MODEL}» в .env"},
                            status_code=400)

    with database.get_conn() as conn:
        niche = conn.execute("SELECT * FROM niches WHERE id=?", (nid,)).fetchone()
        if not niche:
            return JSONResponse({"error": "ниша не найдена"}, status_code=404)

    current_keys = (niche["keywords"] or "").split(",")
    current_keys = [k.strip() for k in current_keys if k.strip()]

    prompt = f"""Ты эксперт по B2B лидогенерации. Текущие ключевые слова для ниши "{niche['name']}":
{', '.join(current_keys) if current_keys else '(пусто)'}

Сгенерируй 10-15 НОВЫХ релевантных ключевых слов/фраз для поиска лидов в этой нише.
Ключи — реальные поисковые запросы, которые ищут люди в чатах.

Ответ: просто список через запятую, без нумерации."""

    try:
        new_keys_raw = llm.text(config.MODEL, system=None,
                                messages=[{"role": "user", "content": prompt}], max_tokens=400)
        new_keys = [k.strip() for k in new_keys_raw.split(",") if k.strip()][:15]

        all_keys = set(current_keys + new_keys)
        updated = ", ".join(sorted(all_keys))

        with database.get_conn() as conn:
            conn.execute("UPDATE niches SET keywords=? WHERE id=?", (updated, nid))

        return JSONResponse({
            "ok": True,
            "niche_id": nid,
            "new_keys": new_keys,
            "total": len(all_keys),
            "keywords": updated,
        })
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


@app.get("/api/hits")
def hits_list(status: str = "new", intent: str = "") -> JSONResponse:
    """Находки по ключам. intent — кого показывать: client (ищет услугу),
    vendor (сам предлагает), unknown (не разобрали), пусто — всех.

    Классификация лежит в chat_hits.intent, её ставит channels/hit_intent при записи.
    У находок, сделанных до появления фильтра, поле пустое — они попадают в «не
    разобрано», а не теряются."""
    database.init_db()
    where, args = "h.status=?", [status]
    if intent == "unknown":
        where += " AND COALESCE(h.intent,'unknown')='unknown'"
    elif intent in ("client", "vendor"):
        where += " AND h.intent=?"
        args.append(intent)
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT h.*, n.name AS niche_name, c.username AS chat_username, c.link AS chat_link "
            "FROM chat_hits h "
            "LEFT JOIN niches n ON n.id=h.niche_id "
            "LEFT JOIN chats c ON c.id=h.chat_id "
            f"WHERE {where} ORDER BY h.id DESC LIMIT 500", args
        ).fetchall()
        counts = {r["status"]: r["c"] for r in conn.execute(
            "SELECT status, COUNT(*) c FROM chat_hits GROUP BY status")}
        # счётчики по типу — для вкладок «клиенты / конкуренты / не разобрано»
        by_intent = {r["i"]: r["c"] for r in conn.execute(
            "SELECT COALESCE(intent,'unknown') i, COUNT(*) c FROM chat_hits "
            "WHERE status=? GROUP BY i", (status,))}
    items = []
    for r in rows:
        d = dict(r)
        # ссылка прямо на сообщение в чате (перейти, увидеть контекст, продолжить переписку)
        if d.get("chat_username") and d.get("source_msg_id"):
            d["msg_link"] = f"https://t.me/{d['chat_username']}/{d['source_msg_id']}"
        else:
            d["msg_link"] = d.get("chat_link") or None    # приватный чат — хотя бы ссылка на сам чат
        items.append(d)
    return JSONResponse({"items": items, "counts": counts, "by_intent": by_intent})


@app.post("/api/hit/{hid}/lead")
def hit_to_lead(hid: int, payload: dict = Body(default={})) -> JSONResponse:
    """Занести находку в CRM как контакт (лид) + сразу AI-скоринг (как «Целевые лиды» у OPUS):
    сеем реальную цитату из чата в tg_user_posts (хоть какое-то сырьё уже есть — само
    сообщение-триггер) и запускаем психо-портрет (score/сфера/визитка/рекомендация подхода).
    auto_enrich=false в payload — пропустить AI (напр. при массовом переносе, чтобы не тратить
    токены на каждый разом — тогда доскорить можно позже отдельной кнопкой)."""
    with database.get_conn() as conn:
        h = conn.execute("SELECT * FROM chat_hits WHERE id=?", (hid,)).fetchone()
        if not h:
            return JSONResponse({"error": "не найдено"}, status_code=404)
        niche = conn.execute("SELECT name FROM niches WHERE id=?", (h["niche_id"],)).fetchone()
        niche_name = (niche["name"] or "").strip() if niche else ""
        tag = f"Ниша: {niche_name}" if niche_name else (f"Ключ: {h['keyword']}")
        # Источник должен различать запуски парсинга. Раньше все находки, вне
        # зависимости от ниши, попадали в CRM как `tg_keyword`, и в конструкторе
        # кампании невозможно было выбрать только Крым, а не весь TG-парсинг.
        source = f"tg_keyword: {niche_name}" if niche_name else "tg_keyword"
        note = f"[{h['chat_title']}] «{h['keyword']}»: {h['text']}"
        from channels.ru_names import gender_of
        cid = database.upsert_contact(
            conn, source=source, username=h["username"], tg_user_id=h["tg_user_id"],
            name=h["name"], tags=tag, notes=note, gender=gender_of(h["name"]),
        )
        conn.execute("UPDATE contacts SET has_tg='yes' WHERE id=?", (cid,))
        conn.execute("UPDATE chat_hits SET status='lead', contact_id=? WHERE id=?", (cid, hid))
        if h["tg_user_id"] and h["text"]:
            # chat_hits.chat_id — КАТАЛОЖНЫЙ chats.id, а tg_user_posts.chat_id — СЫРОЙ
            # telegram-id (по нему джойнят chats.tg_chat_id, см. карточку досье и
            # agent/segment). Класть сюда каталожный — значит потерять «в каком чате
            # найден» у лида, заведённого из находки.
            raw = conn.execute("SELECT tg_chat_id FROM chats WHERE id=?", (h["chat_id"],)).fetchone()
            conn.execute(
                "INSERT OR IGNORE INTO tg_user_posts (tg_user_id, contact_id, chat_id, chat_title, "
                "text, msg_id, ts) VALUES (?,?,?,?,?,?,?)",
                (h["tg_user_id"], cid, (raw["tg_chat_id"] if raw else None), h["chat_title"],
                 h["text"], h["source_msg_id"], h["ts"]),
            )
    from agent import llm
    score = None
    # Почему скоринга нет — обязательно наружу. Раньше ошибка модели (протухший ключ,
    # лимит, нет сырья) уходила только в лог сервера, а оператор видел карточку с
    # прочерком и решал, что перенос не сработал вообще.
    score_error = None
    if not payload.get("auto_enrich", True):
        score_error = "скоринг пропущен (auto_enrich=false)"
    elif not llm.available(config.MODEL):
        score_error = f"нет рабочего ключа под модель {config.MODEL} — скоринг не считался"
    else:
        try:
            from agent.enrich_person import _posts_for, _save, enrich_person
            with database.get_conn() as conn:
                contact = dict(conn.execute("SELECT * FROM contacts WHERE id=?", (cid,)).fetchone())
                posts = _posts_for(conn, contact["tg_user_id"]) if contact.get("tg_user_id") else []
            if not posts:
                score_error = "нечего скорить: у контакта нет ни одного собранного сообщения"
            else:
                profile = enrich_person(contact, posts)
                _save(cid, profile)
                score = profile.score
        except Exception as e:  # noqa: BLE001 — скоринг best-effort, лид всё равно заведён
            print(f"[hit_to_lead enrich] contact {cid}: {e}")
            score_error = f"скоринг не посчитался: {str(e)[:160]}"
    return JSONResponse({"ok": True, "contact_id": cid, "score": score,
                         "score_error": score_error})


@app.get("/api/target_leads")
def target_leads() -> JSONResponse:
    """«Целевые лиды» (как у OPUS): контакты из чат-мониторинга с AI-скорингом.
    Счётчики + карточки со score/сферой/визиткой-цитатой/рекомендацией подхода."""
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            """
            SELECT c.id, c.name, c.username, c.tags, c.status, c.score, c.segment,
                   c.quotes, c.rec_message, c.pains, c.desires, c.psychotype, c.confidence,
                   c.has_photo,
                   (SELECT h.chat_title FROM chat_hits h WHERE h.contact_id=c.id
                      ORDER BY h.id DESC LIMIT 1) AS source_chat,
                   (SELECT COUNT(*) FROM messages m WHERE m.contact_id=c.id AND m.direction='out') AS sent_cnt,
                   (SELECT COUNT(*) FROM messages m WHERE m.contact_id=c.id AND m.direction='in') AS reply_cnt
            FROM contacts c
            WHERE c.id IN (SELECT DISTINCT contact_id FROM chat_hits WHERE contact_id IS NOT NULL)
            ORDER BY COALESCE(c.score,-1) DESC, c.id DESC
            """
        ).fetchall()
        segments = conn.execute(
            "SELECT segment, COUNT(*) c FROM contacts WHERE id IN "
            "(SELECT DISTINCT contact_id FROM chat_hits WHERE contact_id IS NOT NULL) "
            "AND segment IS NOT NULL AND segment<>'' GROUP BY segment ORDER BY c DESC"
        ).fetchall()
    items = [dict(r) for r in rows]
    for d in items:
        d["tags"] = _split_tags(d.get("tags"))
    counts = {
        "processed": sum(1 for d in items if d.get("score") is not None),
        "qualified": sum(1 for d in items if (d.get("score") or 0) >= 0.5),
        "sent": sum(1 for d in items if (d.get("sent_cnt") or 0) > 0),
        "replied": sum(1 for d in items if (d.get("reply_cnt") or 0) > 0),
    }
    return JSONResponse({"items": items, "counts": counts,
                         "segments": [dict(r) for r in segments]})


@app.post("/api/contact/{cid}/enrich_now")
def contact_enrich_now(cid: int) -> JSONResponse:
    """Досчитать/пересчитать AI-скоринг для конкретного контакта прямо сейчас (синхронно)."""
    from agent import llm
    if not llm.available(config.MODEL):
        return JSONResponse({"error": f"нет ключа под модель «{config.MODEL}» в .env"},
                            status_code=400)
    from agent.enrich_person import _posts_for, _save, enrich_person
    with database.get_conn() as conn:
        row = conn.execute("SELECT * FROM contacts WHERE id=?", (cid,)).fetchone()
        if not row:
            return JSONResponse({"error": "контакт не найден"}, status_code=404)
        contact = dict(row)
        posts = _posts_for(conn, contact["tg_user_id"]) if contact.get("tg_user_id") else []
    if not posts:
        return JSONResponse({"error": "нет сырья (сообщений) для скоринга"}, status_code=400)
    try:
        profile = enrich_person(contact, posts)
        _save(cid, profile)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e)}, status_code=500)
    return JSONResponse({"ok": True, "score": profile.score, "segment": profile.segment,
                         "rec_message": profile.rec_message})


@app.post("/api/hit/{hid}/ignore")
def hit_ignore(hid: int) -> JSONResponse:
    with database.get_conn() as conn:
        conn.execute("UPDATE chat_hits SET status='ignored' WHERE id=?", (hid,))
    return JSONResponse({"ok": True})


@app.get("/api/keywords/status")
def keywords_status() -> JSONResponse:
    """Прозрачность слушателя: кто слушает, по скольким чатам, сколько ниш активно."""
    database.init_db()
    with database.get_conn() as conn:
        niches = conn.execute("SELECT COUNT(*) c FROM niches WHERE active=1").fetchone()["c"]
        chats = conn.execute("SELECT COUNT(*) c FROM chats WHERE (username IS NOT NULL AND username<>'') "
                             "OR in_account='yes'").fetchone()["c"]
        fav = conn.execute("SELECT COUNT(*) c FROM chats WHERE COALESCE(favorite,0)=1").fetchone()["c"]
        sample = [dict(r) for r in conn.execute(
            "SELECT title, username FROM chats WHERE (username IS NOT NULL AND username<>'') "
            "OR in_account='yes' ORDER BY COALESCE(favorite,0) DESC, id LIMIT 12")]
    return JSONResponse({"account": "основной аккаунт (.env)" if config.TG_STRING_SESSION else "основной (.env)",
                         "chats": chats, "favorite": fav, "niches": niches, "sample": sample})


@app.post("/api/keywords/run")
def keywords_run(payload: dict = Body(default={})) -> JSONResponse:
    """Прослушать чаты каталога по ключам активных ниш (поллинг, на обзор)."""
    limit = int((payload or {}).get("limit") or 300)
    args = ["channels.chat_keywords", "--limit", str(limit)]
    if (payload or {}).get("favorites"):
        args.append("--favorites")    # слушать только ⭐ избранные
    res = _run_capture(args, timeout=300)
    return JSONResponse({"ok": res.get("ok"), "output": res.get("output")})


# ---- Визард запуска кампании: копайлот + загрузка телефонов ЦА ------------- #
@app.post("/api/copilot")
def copilot(payload: dict = Body(...)) -> JSONResponse:
    """Подсказка по шагу визарда от config.MODEL (по умолчанию Haiku, дёшево)."""
    from agent import llm
    if not llm.available(config.MODEL):
        return JSONResponse({"error": f"нет ключа под модель «{config.MODEL}» в .env"},
                            status_code=400)
    step = (payload.get("step") or "").strip()
    context = payload.get("context") or ""
    try:
        from agent.copilot import suggest
        text = suggest(step, context)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e)}, status_code=500)
    return JSONResponse({"ok": True, "text": text})


@app.post("/api/import/phones")
def import_phones(payload: dict = Body(...)) -> JSONResponse:
    """Загрузка списка телефонов ЦА (вставка текстом). Создаёт контакты для проверки мессенджеров."""
    raw = payload.get("text") or ""
    tag = (payload.get("tag") or "Телефоны ЦА").strip()
    source = (payload.get("source") or "phones").strip() or "phones"
    import re as _re
    nums = set()
    # выдёргиваем телефоноподобные последовательности (с пробелами/скобками/дефисами внутри)
    for cand in _re.findall(r"\+?[\d][\d\s\-()]{8,}\d", raw):
        p = norm_phone(cand)
        if p:
            nums.add(p)
    if not nums:
        return JSONResponse({"error": "не нашёл валидных номеров"}, status_code=400)
    added = 0
    with database.get_conn() as conn:
        for p in nums:
            database.upsert_contact(conn, source=source, phone=p, name=p, tags=tag)
            added += 1
        total = conn.execute("SELECT COUNT(*) c FROM contacts").fetchone()["c"]
    return JSONResponse({"ok": True, "imported": added, "total": total})


# ---- Источники импорта (автокомплит) ------------------------------------- #
@app.get("/api/import/sources")
def import_sources() -> JSONResponse:
    """Список source из contacts + companies со счётчиками — сколько строк на каждом,
    чтобы в выпадайке было видно, что стоит на кону перед переименованием/очисткой."""
    database.init_db()
    with database.get_conn() as conn:
        cs = {r["source"]: r["n"] for r in conn.execute(
            "SELECT source, COUNT(*) n FROM contacts WHERE source IS NOT NULL AND source<>'' "
            "GROUP BY source"
        ).fetchall()}
        cos = {r["source"]: r["n"] for r in conn.execute(
            "SELECT source, COUNT(*) n FROM companies WHERE source IS NOT NULL AND source<>'' "
            "GROUP BY source"
        ).fetchall()}
    names = sorted(set(cs) | set(cos))
    return JSONResponse([{"name": n, "contacts": cs.get(n, 0), "companies": cos.get(n, 0)}
                        for n in names])


@app.post("/api/import/sources/rename")
def import_sources_rename(payload: dict = Body(...)) -> JSONResponse:
    """Переименовать source сразу в contacts и companies — исправить опечатку или
    привести к общему виду задним числом, без пересборки импорта."""
    old = (payload.get("old") or "").strip()
    new = (payload.get("new") or "").strip()
    if not old or not new:
        return JSONResponse({"error": "нужны старое и новое имя источника"}, status_code=400)
    if old == new:
        return JSONResponse({"ok": True, "contacts": 0, "companies": 0})
    with database.get_conn() as conn:
        n1 = conn.execute("UPDATE contacts SET source=? WHERE source=?", (new, old)).rowcount
        n2 = conn.execute("UPDATE companies SET source=? WHERE source=?", (new, old)).rowcount
    return JSONResponse({"ok": True, "contacts": n1, "companies": n2})


@app.post("/api/import/sources/clear")
def import_sources_clear(payload: dict = Body(...)) -> JSONResponse:
    """«Удалить источник» — снимает метку source (ставит NULL) у всех, кто ей помечен.
    Сами контакты/компании остаются: это чистка названия в выпадайке, а не снос базы.
    На заметной пачке просим подтверждение — превратить источник в пусто у полутысячи
    контактов одним кликом можно и по ошибке."""
    src = (payload.get("source") or "").strip()
    if not src:
        return JSONResponse({"error": "не указан источник"}, status_code=400)
    with database.get_conn() as conn:
        n1 = conn.execute("SELECT COUNT(*) c FROM contacts WHERE source=?", (src,)).fetchone()["c"]
        n2 = conn.execute("SELECT COUNT(*) c FROM companies WHERE source=?", (src,)).fetchone()["c"]
        if (n1 + n2) > 20 and not payload.get("force"):
            return JSONResponse({"needs_confirm": True,
                                 "warn": f"У источника «{src}» помечено контактов: {n1}, "
                                         f"компаний: {n2}. Снять метку у всех? Сами записи "
                                         f"останутся, source станет пустым."})
        conn.execute("UPDATE contacts SET source=NULL WHERE source=?", (src,))
        conn.execute("UPDATE companies SET source=NULL WHERE source=?", (src,))
    return JSONResponse({"ok": True, "contacts": n1, "companies": n2})


def _sniff_delimiter(text: str) -> str:
    """Разделитель CSV по строке заголовка. Русский Excel пишет «;», выгрузки из CRM и
    Google Sheets — «,», часть панелей — таб. Жёстко зашитая «;» роняла импорт любого
    файла с запятыми в «не нашёл колонку» ещё до разбора данных."""
    head = (text.splitlines() or [""])[0]
    return max((";", ",", "\t"), key=head.count) if head else ";"


def _parse_people(text: str, tag: str, source: str = "import") -> tuple[int, int]:
    """Обычный список ЛЮДЕЙ: Имя / Телефон / Telegram / Город / Чем занимается.

    Зачем отдельно от _parse_universal: тот заточен под выгрузки ЮРЛИЦ (требует колонку
    «Наименование», знает ИНН и ОГРН) и колонку с @username не понимает вовсе. Из-за
    этого простейший файл клиентов на «Имя;Телефон;Telegram» пульт отбивал ошибкой, а
    единственный импортёр, который его понимал, жил в консоли (importer/import_contacts)
    и до веба подключён не был.

    Заголовки берём из того же словаря ALIASES, что и консольный импорт, — один список
    синонимов на оба входа. Колонка со специализацией важна отдельно: на ней держится
    заход «вы тоже по этой теме? — тогда мы коллеги» ({спец} в шаблоне рассылки).
    """
    import csv
    import io
    from importer.import_contacts import ALIASES, normalize_phone, normalize_username

    reader = csv.reader(io.StringIO(text), delimiter=_sniff_delimiter(text))
    rows = list(reader)
    if not rows:
        return 0, 0
    colmap = {i: ALIASES[h] for i, h in
              ((i, (h or "").strip().lower()) for i, h in enumerate(rows[0])) if h in ALIASES}
    if not colmap or not ({"phone", "username"} & set(colmap.values())):
        raise ValueError("не нашёл ни колонки с телефоном, ни с Telegram — "
                         "нужен заголовок вида «Телефон» / «Username» / «Телеграм»")

    added = skipped = 0
    database.init_db()
    with database.get_conn() as conn:
        for row in rows[1:]:
            r = {f: (row[i].strip() if i < len(row) and row[i] else "") for i, f in colmap.items()}
            phone = normalize_phone(r.get("phone", ""))
            username = normalize_username(r.get("username", ""))
            if not phone and not username:
                skipped += 1                  # строка без единого способа связи
                continue
            # Колонка «Имя» в списке людей часто держит полное ФИО. Кладём его ещё и в
            # person_name — тогда рассылка обращается «Пётр Сергеевич, добрый день»
            # (campaign_send._greeting), а не «Иванов Пётр Сергеевич», что читается
            # автоматикой из госуслуг с первой секунды.
            nm = (r.get("name") or "").strip()
            # Колонка «Описание» в ALIASES тоже ведёт в specialization, но в выгрузках
            # экспертов это простыня на 400–1000 знаков. В шаблоне {спец} подставляется
            # одной строкой («вы всё так же работаете как {спец}?»), поэтому длинный текст
            # уводим в niche, а короткий оставляем специализацией.
            spec, long_desc = _person_topics(
                r.get("specialization") or "", r.get("person_role") or "", "", "", "")
            if len(r.get("specialization") or "") > 120:
                spec, long_desc = _person_topics(
                    "", r.get("person_role") or "", r.get("specialization") or "", "", "")
            cid = database.upsert_contact(
                conn, source=source, phone=phone, username=username,
                name=nm or None, person_name=nm if len(nm.split()) == 3 else None,
                city=r.get("city") or None, agency=r.get("agency") or None,
                tags=", ".join(t for t in (tag, r.get("tags")) if t) or None,
                notes=r.get("notes") or None,
                specialization=spec, niche=long_desc,
                person_role=r.get("person_role") or None,
                email=r.get("email") or None,
                match_name=True,
            )
            # @username — это «достанем без ImportContacts» (см. TG_REACHABLE_SQL):
            # такой контакт идёт в рассылку сразу, без дозированного пробива номера.
            if username:
                conn.execute("UPDATE contacts SET has_tg='yes' WHERE id=? AND "
                             "COALESCE(has_tg,'unknown')='unknown'", (cid,))
            added += 1
    return added, skipped


# ---- Универсальный CSV-импорт (компании + контакты) ----------------------- #
# Маппинг русских заголовков → поля БД (компании)
_COL_MAP = {
    "наименование": "name",
    "инн": "inn",
    "кпп": "kpp",
    "огрн": "ogrn",
    "фио руководителя": "director_name",
    "иннфл руководителя": "director_inn",
    "телефон директора": "director_phone",
    "email директора": "director_email",
    "должность руководителя": "director_role",
    "номер телефона": "phone",
    "адрес": "address",
    "ссылка на сайт": "site",
    "статус": "status",
    "дата регистрации": "registration_date",
    "количество сотрудников": "employee_count",
    "выручка": "revenue",
    "чистая прибыль": "profit",
    "прибыль": "profit",
    "баланс": "balance",
    "арбитраж": "arbitration",
    "полученные лицензии": "licenses",
    "основной вид деятельности": "main_activity",
    "другие виды деятельности": "other_activities",
    "предметы закупок": "procurement_codes",
    "регион регистрации": "region",
    "категория мсп": "sme_category",
    "лизингополучатель": "lessee",
    "город": "city",
    "сайт": "site",
    "email": "email",
    "e-mail": "email",
    # Колонки «про человека». В компанию они не пишутся (co_vals собирается по отдельному
    # белому списку ниже) — нужны только для карточки контакта. Без них выгрузка экспертов
    # приезжала как «ФИО + телефон и всё»: у 216 контактов из vsetreningi специализация
    # пустая, и холодный заход «вы всё так же по теме {спец}?» разваливался на первом шаге.
    # Порядок важен: словарь обходится сверху вниз с проверкой «pat in h», поэтому
    # «должность» стоит ПОСЛЕ «должность руководителя», иначе перехватило бы её заголовок.
    "описание": "description",
    "навыки": "skills",
    "основные направления": "directions",
    "категории": "categories",
    "категория": "categories",
    "должность": "director_role",
    "специализация": "categories",
    "чем занимается": "description",
}

# «Все консультанты», «Все компании» и т.п. — это не тема эксперта, а название раздела
# каталога, откуда сделана выгрузка. В {спец} такое подставлять нельзя: получается
# «вы всё так же работаете как все консультанты?».
_JUNK_CATEGORIES = {"все консультанты", "все компании", "все тренеры", "все эксперты",
                    "все специалисты", "прочее", "другое", "-"}


def _person_topics(*values: str | None) -> tuple[str | None, str | None]:
    """Из колонок «Категории/Должность/Описание/Навыки» собирает пару
    (короткая специализация, развёрнутое описание).

    Разделение принципиальное. specialization уходит в шаблон одной строкой
    («вы всё так же работаете как {спец}?») — туда годится только короткая тема вроде
    «увеличение продаж». Полный текст «Описания» в выгрузках — медиана 450 символов,
    максимум под 10 000; подставленный в реплику, он превращает первое касание в простыню.
    Поэтому длинный текст кладём в niche — агент читает его как контекст, но в реплику
    целиком не тащит.
    """
    cats, role, desc, skills, dirs = ([v or "" for v in values] + [""] * 5)[:5]
    topics = [t.strip() for t in cats.replace("|", ";").split(";") if t.strip()]
    topics = [t for t in topics if t.lower() not in _JUNK_CATEGORIES]
    spec = ", ".join(topics[:2]) or (role or "").strip() or None
    if spec and len(spec) > 120:
        spec = spec[:117].rstrip(" ,.;") + "…"
    long = " · ".join(x.strip() for x in (desc, dirs, skills) if x and x.strip())
    # Неразрывный пробел из html-выгрузок ломает и поиск, и перенос строк в переписке.
    long = long.replace("\xa0", " ").replace("\r", " ").strip() or None
    if long and len(long) > 1200:
        long = long[:1197].rstrip() + "…"
    return spec, long

# Поля для contacts, если они есть в шапке
_CONTACT_COL_MAP = {
    "фио руководителя": "person_name",
    "должность руководителя": "person_role",
    "телефон директора": "phone",
    "номер телефона": "phone",
    "email директора": "email",
}


def _parse_universal(text: str, tag: str, source: str = "import") -> tuple[int, int]:
    """Парсит CSV с произвольными столбцами — создаёт компании и привязывает контакты."""
    import csv
    import io
    reader = csv.reader(io.StringIO(text), delimiter=_sniff_delimiter(text))
    rows = list(reader)
    if not rows:
        return 0, 0
    header = [h.strip().lower() for h in rows[0]]
    # Сопоставляем заголовки с полями
    col_idx = {}
    for i, h in enumerate(header):
        for pat, field in _COL_MAP.items():
            if pat in h:
                col_idx[field] = i
                break
    if "name" not in col_idx:
        raise ValueError("не нашёл колонку «Наименование» — проверь заголовки CSV")

    def cell(row, field):
        i = col_idx.get(field)
        return row[i].strip() if i is not None and i < len(row) else ""

    def norm(r, field):
        v = cell(r, field)
        if field in ("phone", "director_phone"):
            # Телефон приводим к +7XXXXXXXXXX. Без этого в книжку ложилось «8 (913) 000-11-22»
            # как есть: дедуп у нас идёт сравнением строк, и тот же человек из соседнего
            # файла («+7913…») заводил вторую карточку и получал второе первое сообщение.
            return norm_phone(v) or (v or None)
        if field in ("director_email", "email"):
            return v or None
        if field in ("employee_count",):
            try:
                return int("".join(c for c in v if c.isdigit())) if v else None
            except ValueError:
                return None
        if field in ("revenue", "profit", "balance", "arbitration"):
            try:
                return float(v.replace(" ", "").replace(",", ".")) if v else None
            except (ValueError, AttributeError):
                return None
        if field == "lessee":
            return 1 if "да" in v.lower() or v == "1" else 0
        return v or None

    # Один и тот же номер у нескольких РАЗНЫХ людей — это не личный телефон, а номер
    # агентства/организатора, который каталог показывает во всех профилях сразу.
    # В выгрузке vsetreningi таких 12 номеров, за одним стоит до пяти «экспертов».
    # Брать его как контактный нельзя вдвойне: писать будем не тому человеку, а дедуп по
    # телефону (upsert_contact) склеит всех пятерых в одну карточку с чужим именем.
    _by_phone: dict[str, set] = {}
    for r in rows[1:]:
        p = norm(r, "director_phone") or norm(r, "phone")
        if p:
            _by_phone.setdefault(p, set()).add(cell(r, "name").strip().lower())
    shared_phones = {p for p, names in _by_phone.items() if len(names) > 1}

    added = skipped = 0
    database.init_db()
    with database.get_conn() as conn:
        for row in rows[1:]:
            cname = cell(row, "name")
            if not cname:
                skipped += 1
                continue
            # Параметры компании
            co_vals = {f: norm(row, f) for f in [
                "name", "inn", "kpp", "ogrn", "director_name", "director_inn",
                "director_phone", "director_email", "director_role",
                "phone", "address", "site", "city", "email",
                "status", "registration_date", "employee_count",
                "revenue", "profit", "balance", "arbitration",
                "licenses", "main_activity", "other_activities",
                "procurement_codes", "region", "sme_category", "lessee",
            ] if col_idx.get(f) is not None}
            co_vals["source"] = source

            # Upsert компании
            existing = conn.execute(
                "SELECT id FROM companies WHERE inn=? AND inn IS NOT NULL AND inn<>''",
                (co_vals.get("inn") or "",)
            ).fetchone()
            if not existing and co_vals.get("name"):
                existing = conn.execute(
                    "SELECT id FROM companies WHERE name=?", (co_vals["name"],)
                ).fetchone()

            if existing:
                co_id = existing["id"]
                # source не трогаем при обновлении — это ОТКУДА компания появилась
                # первый раз, а не откуда её видели в последний. Без этого повторный
                # импорт другого файла, где та же компания совпала по ИНН/названию,
                # тихо переписывал историю: попал в новую выгрузку с тем же именем и
                # без единого нового поля — source вчерашней выгрузки затирал вчерашний.
                up_vals = {**co_vals, "source": None}
                sets = ", ".join(f"{k}=COALESCE(?,{k})" for k in up_vals)
                conn.execute(
                    f"UPDATE companies SET {sets} WHERE id=?",
                    [*up_vals.values(), co_id]
                )
            else:
                cur = conn.execute(
                    f"INSERT INTO companies ({', '.join(co_vals.keys())}) "
                    f"VALUES ({', '.join('?' for _ in co_vals)})",
                    list(co_vals.values())
                )
                co_id = cur.lastrowid

            # Создаём/обновляем контакт (директор/телефон компании)
            director_phone = norm(row, "director_phone") or norm(row, "phone") or norm(row, "email")
            if director_phone:
                contact_name = norm(row, "director_name") or cname
                contact_role = norm(row, "director_role") or None
                spec, long_desc = _person_topics(
                    cell(row, "categories"), contact_role or "", cell(row, "description"),
                    cell(row, "skills"), cell(row, "directions"))
                pers_phone = norm(row, "director_phone") or norm(row, "phone")
                note = f"импорт из {source}"
                if pers_phone in shared_phones:
                    note += (f" · общий номер каталога {pers_phone} — в карточку не пишем, "
                             f"он указан ещё у других людей из этой же выгрузки")
                    pers_phone = None
                cid = database.upsert_contact(
                    conn, source=source, phone=pers_phone,
                    email=norm(row, "director_email") or norm(row, "email"),
                    name=contact_name, person_name=contact_name,
                    person_role=contact_role,
                    specialization=spec, niche=long_desc,
                    agency=cname, tags=tag or None,
                    notes=note,
                    # см. upsert_contact: файл людей — единственный случай, где имя можно
                    # считать ключом, иначе строка без телефона плодит по карточке за импорт
                    match_name=True,
                )
                conn.execute(
                    "UPDATE contacts SET company_id=? WHERE id=?",
                    (co_id, cid)
                )
            added += 1
    return added, skipped


def _find_cols(header: list[str]) -> dict:
    """Сопоставляет колонки по названию заголовка. Возвращает {role: [индексы]}."""
    idx = {"name": [], "desc": [], "address": [], "city": [], "phone": [], "email": [],
           "web": [], "vk": [], "wa": [], "tg": []}
    for i, h in enumerate(header):
        h = (h or "").strip().lower()
        if h == "наименование": idx["name"].append(i)
        elif h == "описание": idx["desc"].append(i)
        elif h == "адрес": idx["address"].append(i)
        elif h == "город": idx["city"].append(i)
        elif h.startswith("телефон"): idx["phone"].append(i)
        elif h == "e-mail": idx["email"].append(i)
        elif h.startswith("веб-сайт"): idx["web"].append(i)
        elif h == "вконтакте": idx["vk"].append(i)
        elif h.startswith("whatsapp"): idx["wa"].append(i)
        elif h.startswith("telegram"): idx["tg"].append(i)
    return idx


def _parse_2gis(text: str, tag: str, source: str = "2gis") -> tuple[int, int]:
    reader = csv.reader(io.StringIO(text), delimiter=_sniff_delimiter(text))
    rows = list(reader)
    if not rows:
        return 0, 0
    cols = _find_cols(rows[0])
    if not cols["name"]:
        raise ValueError("не нашёл колонку «Наименование» — это точно выгрузка 2ГИС?")

    def cell(row, i):
        return row[i].strip() if i < len(row) else ""

    def first(row, key):
        for i in cols[key]:
            v = cell(row, i)
            if v:
                return v
        return ""

    def all_vals(row, key):
        return [cell(row, i) for i in cols[key] if cell(row, i)]

    added = skipped = 0
    database.init_db()
    with database.get_conn() as conn:
        for row in rows[1:]:
            name = first(row, "name")
            if not name:
                skipped += 1
                continue
            phones = all_vals(row, "phone")
            was = all_vals(row, "wa")
            tgs = all_vals(row, "tg")
            phone = next((p for p in (norm_phone(x) for x in phones) if p), None) \
                or next((p for p in (phone_from_link(x) for x in was + tgs) if p), None)
            wa_phone = next((p for p in (phone_from_link(x) for x in was) if p), None)
            username = tg_username(*tgs)
            has_wa = "yes" if was else "unknown"
            has_tg = "yes" if any("t.me/" in t for t in tgs) else "unknown"
            preferred = "telegram" if has_tg == "yes" else ("whatsapp" if has_wa == "yes" else "telegram")
            notes = " | ".join(p for p in [first(row, "email"), first(row, "web"),
                                           first(row, "vk"), first(row, "address")] if p)
            cid = database.upsert_contact(
                conn, source=source, phone=phone, username=username, name=name,
                city=first(row, "city") or None, agency=name,
                tags=tag or first(row, "desc") or None, notes=notes or None,
            )
            conn.execute(
                "UPDATE contacts SET wa_phone=COALESCE(?,wa_phone), has_wa=?, has_tg=?, "
                "preferred_channel=?, checked_at=datetime('now') WHERE id=?",
                (wa_phone, has_wa, has_tg, preferred, cid),
            )
            added += 1
    return added, skipped


# Поля, в которые можно разложить колонки файла. Показываются оператору в шаге
# сопоставления, поэтому подписи человеческие, а не имена столбцов БД.
_IMPORT_FIELDS = {
    "contacts": [
        ("name", "Имя / ФИО"), ("phone", "Телефон"), ("username", "Telegram (@ник)"),
        ("email", "Email"), ("city", "Город"), ("agency", "Компания / агентство"),
        ("person_role", "Должность"), ("specialization", "Чем занимается"),
        ("niche", "Описание (подробно)"), ("site", "Ссылка / профиль"),
        ("tags", "Теги"), ("notes", "Заметки"),
    ],
    "companies": [
        ("name", "Наименование"), ("inn", "ИНН"), ("kpp", "КПП"), ("ogrn", "ОГРН"),
        ("director_name", "ФИО руководителя"), ("director_phone", "Телефон директора"),
        ("director_email", "Email директора"), ("director_role", "Должность руководителя"),
        ("phone", "Телефон компании"), ("email", "Email компании"),
        ("address", "Адрес"), ("site", "Сайт"), ("city", "Город"), ("region", "Регион"),
        ("main_activity", "Основной вид деятельности"), ("employee_count", "Сотрудников"),
        ("revenue", "Выручка"), ("profit", "Прибыль"),
    ],
}


def _guess_mapping(headers: list[str], target: str) -> dict:
    """Угадать «колонка файла → поле AXIOM» по тем же словарям, что и обычный импорт.

    Один словарь синонимов на автоугадывание и на сам разбор: иначе подсказка в шаге
    сопоставления начнёт расходиться с тем, что импорт делает на самом деле."""
    from importer.import_contacts import ALIASES
    allowed = {f for f, _ in _IMPORT_FIELDS.get(target, [])}
    out: dict[str, str] = {}
    for i, h in enumerate(headers):
        key = (h or "").strip().lower()
        if not key:
            continue
        field = None
        if target == "contacts":
            field = ALIASES.get(key)
        else:
            for pat, f in _COL_MAP.items():
                if pat in key:
                    field = f
                    break
        if field and field in allowed and field not in out.values():
            out[str(i)] = field
    return out


def _decode_table(raw: bytes) -> str | None:
    """Байты CSV → текст. Порядок кодировок здесь — не мелочь, а источник битых импортов.

    Раньше первым пробовался cp1251, и это молча ломало КАЖДЫЙ utf-8 файл: cp1251
    отображает почти любой байт, поэтому русский utf-8 «успешно» декодировался в
    «РќР°РёРјРµРЅРѕРІР°РЅРёРµ» вместо «Наименование». Исключения не было — значит,
    и фолбэка не случалось. Наружу это выглядело так: заголовки в предпросмотре
    превращались в кашу, ни одна колонка не угадывалась, и файл приходилось
    раскладывать руками (а если не заметить — импортировать мусор).

    Правильный порядок: BOM (однозначная метка) → строгий utf-8 → cp1251. Валидный
    utf-8 почти никогда не является осмысленным cp1251-текстом, поэтому «сначала utf-8»
    безопасно: настоящий cp1251-файл на строгом utf-8 упадёт и уйдёт в фолбэк.
    """
    if raw.startswith(codecs.BOM_UTF8):
        return raw.decode("utf-8-sig", errors="replace")
    for enc in ("utf-8", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


def _read_table(raw: bytes, filename: str) -> tuple[list[str], list[list[str]]]:
    """Файл → (заголовки, строки). Понимает .xlsx и CSV в трёх кодировках."""
    import csv
    import io
    if (filename or "").endswith(".xlsx"):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        ws = wb.active
        rows = [["" if c is None else str(c) for c in r] for r in ws.iter_rows(values_only=True)]
    else:
        text = _decode_table(raw)
        if text is None:
            raise ValueError("не удалось распознать кодировку файла")
        rows = list(csv.reader(io.StringIO(text), delimiter=_sniff_delimiter(text)))
    if not rows:
        raise ValueError("файл пустой")
    return [str(h or "").strip() for h in rows[0]], rows[1:]


def _import_by_mapping(headers: list[str], rows: list[list[str]], mapping: dict,
                       target: str, tag: str, source: str) -> tuple[int, int]:
    """Импорт ПО ЯВНОМУ сопоставлению колонок, которое подтвердил оператор.

    Отдельно от парсеров-угадаек: те решают по заголовкам и молча пропускают колонку,
    которую не узнали, — а здесь состав полей задан человеком, и «не понял заголовок»
    невозможно по определению. Файл без заголовков или с чужими названиями колонок
    («Column1», «поле 3») импортируется только так."""
    from importer.import_contacts import normalize_phone, normalize_username
    idx = {int(i): f for i, f in (mapping or {}).items() if str(i).isdigit()}
    if not idx:
        raise ValueError("не задано ни одно поле")
    added = skipped = no_contact = 0
    database.init_db()
    with database.get_conn() as conn:
        for row in rows:
            r = {f: (row[i].strip() if i < len(row) and row[i] else "") for i, f in idx.items()}
            if target == "contacts":
                phone = normalize_phone(r.get("phone", ""))
                username = normalize_username(r.get("username", ""))
                nm = (r.get("name") or "").strip()
                # Раньше строка без телефона И без @ника молча выбрасывалась. На выгрузках
                # каталогов (hrtime, vsetreningi) контактов в файле нет почти никогда —
                # получалось «в файле 100 строк» → «импортировано 0», и человек делал
                # вывод, что импорт сломан. Он не сломан: писать таким ДЕЙСТВИТЕЛЬНО
                # нечем, но выбрасывать их нельзя — по ссылке на профиль и описанию их
                # дообогащают позже, а до тех пор они просто лежат в базе.
                # Безопасно: _audience() (channels/campaign_send) требует phone или
                # username, поэтому в рассылку такие карточки не попадут ни при каких
                # настройках — они не «мусор в очереди», а сырьё для обогащения.
                if not nm and not phone and not username:
                    skipped += 1          # пустая строка — ни имени, ни контактов
                    continue
                if not phone and not username:
                    no_contact += 1       # импортируем, но помечаем в отчёте
                cid = database.upsert_contact(
                    conn, source=source, phone=phone or None, username=username or None,
                    name=nm or phone or username, person_name=nm or None,
                    city=r.get("city") or None, agency=r.get("agency") or None,
                    tags=r.get("tags") or tag, notes=r.get("notes") or None,
                    specialization=r.get("specialization") or None,
                    niche=r.get("niche") or None,
                    person_role=r.get("person_role") or None, email=r.get("email") or None,
                    site=r.get("site") or None,
                    # выгрузка людей — единственный случай, где имя годится как ключ
                    # дедупа: без него строка без телефона плодит карточку за импорт
                    match_name=True,
                )
                # Импорт ВОЗВРАЩАЕТ карточку из корзины. Дедуп находит и удалённые
                # (корзина — это метка deleted_at, а не удаление), и без этой строки
                # повторный импорт молча обновлял их прямо в корзине: отчёт «загружено
                # 100», а в разделе «Контакты» пусто — ровно то, что выглядит как
                # сломанный импорт. Раз человека грузят заново, он нужен активным.
                if cid:
                    conn.execute("UPDATE contacts SET deleted_at=NULL "
                                 "WHERE id=? AND deleted_at IS NOT NULL", (cid,))
                    added += 1
            else:
                cname = (r.get("name") or "").strip()
                if not cname:
                    skipped += 1          # компания без названия — не компания
                    continue
                vals = {k: (v or None) for k, v in r.items() if k != "name"}
                vals["name"] = cname
                vals["source"] = source
                ex = conn.execute(
                    "SELECT id FROM companies WHERE (inn=? AND inn IS NOT NULL AND inn<>'') "
                    "OR name=?", (vals.get("inn") or "", cname)).fetchone()
                if ex:
                    up = {**vals, "source": None}   # откуда появилась впервые — не переписываем
                    conn.execute(f"UPDATE companies SET {', '.join(f'{k}=COALESCE(?,{k})' for k in up)} "
                                 f"WHERE id=?", [*up.values(), ex["id"]])
                else:
                    conn.execute(f"INSERT INTO companies ({', '.join(vals)}) "
                                 f"VALUES ({', '.join('?' for _ in vals)})", list(vals.values()))
                added += 1
    return added, skipped, no_contact


@app.post("/api/import/preview")
async def import_preview(file: UploadFile = File(...), target: str = Form("contacts")) -> JSONResponse:
    """Что в файле и как его понял AXIOM — ДО того, как что-то создано.

    Оператор жал «Загрузить» вслепую: сколько строк, какие колонки распознались и что
    из них станет полями — было видно только по результату, задним числом. Теперь
    сначала показываем разбор и даём поправить сопоставление руками."""
    raw = await file.read()
    tgt = (target or "contacts").strip().lower()
    if tgt not in _IMPORT_FIELDS:
        return JSONResponse({"error": "неизвестный раздел"}, status_code=400)
    try:
        headers, rows = _read_table(raw, file.filename or "")
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"не смог прочитать файл: {e}"}, status_code=400)
    mapping = _guess_mapping(headers, tgt)
    return JSONResponse({
        "ok": True, "target": tgt, "headers": headers,
        "rows_total": len(rows),
        "sample": [r[:len(headers)] for r in rows[:5]],
        "mapping": mapping,
        "fields": [{"key": k, "label": l} for k, l in _IMPORT_FIELDS[tgt]],
        # Предупреждение, а НЕ запрет: карточки без телефона грузятся и живут в базе как
        # сырьё для обогащения. Формулировка это отражает — иначе оператор читает
        # «писать некуда» как «импорт не сработает» и не жмёт кнопку.
        "warn": ("В файле нет ни телефона, ни Telegram. Контакты загрузятся, но писать им "
                 "сразу будет нечем — в рассылку они не попадут, пока не появится номер "
                 "или @ник. Если есть колонка со ссылкой на профиль — укажи её, по ней "
                 "человека можно дообогатить позже."
                 if tgt == "contacts" and not ({"phone", "username"} & set(mapping.values()))
                 else ("Не нашёл колонку с наименованием — для компании она обязательна."
                       if tgt == "companies" and "name" not in mapping.values() else "")),
    })


@app.post("/api/import")
async def import_2gis(file: UploadFile = File(...), tag: str = Form("Агентства недвижимости"),
                      source: str = Form("2gis"), target: str = Form(""),
                      mapping: str = Form("")) -> JSONResponse:
    """target — КУДА грузить, задаёт раздел, из которого нажали: contacts | companies.

    Раньше разбор выбирался только по колонкам файла, и раздел не значил ничего: файл,
    загруженный в «Контактах», мог уехать в «Компании» (так «пропали» 51 запись источника
    190826hrtime). Правило простое и без угадывания: контакты — это физлица, компании —
    юрлица, и раздел решает. Пустой target — старое поведение (автоопределение), чтобы не
    ломать сторонние вызовы."""
    raw = await file.read()

    # Если Excel (.xlsx) — читаем через openpyxl, конвертируем в CSV-текст для парсера
    if (file.filename or "").endswith(".xlsx"):
        try:
            import openpyxl
            import io
            import csv
            wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            ws = wb.active
            buf = io.StringIO()
            w = csv.writer(buf, delimiter=";")
            for row in ws.iter_rows(values_only=True):
                w.writerow(["" if v is None else str(v) for v in row])
            text = buf.getvalue()
            wb.close()
        except Exception as e:
            return JSONResponse({"error": f"ошибка чтения Excel: {e}"}, status_code=400)
    else:
        text = _decode_table(raw)
        if text is None:
            return JSONResponse({"error": "не удалось распознать кодировку файла"}, status_code=400)

    src = (source or "import").strip() or "import"
    tag_clean = tag.strip() or "Импорт"
    # Три формата подряд, от узкого к общему: выгрузка юрлиц (Наименование/ИНН) →
    # выгрузка 2ГИС → обычный список людей (Имя/Телефон/Telegram). Последний нужен чаще
    # всего и раньше не поддерживался вовсе: пульт отвечал «не нашёл колонку
    # «Наименование»» на файл, где её и не должно быть.
    errors = []
    added = skipped = None
    # kind — В КАКОЙ раздел легли записи. Без него импорт молчал о выборе разбора, и файл
    # юрлиц уезжал в «Компании», пока оператор искал его в «Контактах» и видел пустой
    # список: 51 запись источника «190826hrtime» именно так и «пропала».
    kind = None
    tgt_pre = (target or "").strip().lower()
    # Оператор подтвердил сопоставление на шаге предпросмотра — идём строго по нему,
    # без угадывания по заголовкам.
    if mapping and tgt_pre in _IMPORT_FIELDS:
        try:
            mp = json.loads(mapping)
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "не разобрал сопоставление полей"}, status_code=400)
        try:
            headers, rows_all = _read_table(raw, file.filename or "")
            added, skipped, no_contact = _import_by_mapping(
                headers, rows_all, mp, tgt_pre, tag_clean, src)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        with database.get_conn() as conn:
            total = conn.execute("SELECT COUNT(*) c FROM contacts").fetchone()["c"]
            co_total = conn.execute("SELECT COUNT(*) c FROM companies").fetchone()["c"]
            src_contacts = conn.execute("SELECT COUNT(*) c FROM contacts WHERE source=?", (src,)).fetchone()["c"]
            src_companies = conn.execute("SELECT COUNT(*) c FROM companies WHERE source=?", (src,)).fetchone()["c"]
        # Сразу догоняем пробивом тех, у кого телефон есть, но личность в TG ещё не
        # известна. Отдельной кнопки для этого больше не нужно: технология уже есть
        # (phone_resolve, 25 номеров на аккаунт в сутки, контакт удаляется сразу),
        # просто её приходилось звать руками и про это забывали.
        tg_queued = _kick_tgcheck_tag(tag_clean) if tgt_pre == "contacts" else 0
        return JSONResponse({"ok": True, "imported": added, "skipped": skipped, "total": total,
                             "companies": co_total, "kind": tgt_pre, "by_mapping": True,
                             "rows_total": len(rows_all), "no_contact": no_contact,
                             "tg_queued": tg_queued,
                             "src_contacts": src_contacts, "src_companies": src_companies})
    # Раздел решает, какие разборы вообще допустимы. В «Контактах» юрлицевый разбор
    # (_parse_universal) не предлагается совсем — иначе он снова уведёт файл в компании.
    tgt = (target or "").strip().lower()
    if tgt == "contacts":
        chain = (("contacts", _parse_people), ("contacts", _parse_2gis))
    elif tgt == "companies":
        chain = (("companies", _parse_universal),)
    else:
        chain = (("companies", _parse_universal), ("contacts", _parse_2gis),
                 ("contacts", _parse_people))
    for kind, parser in chain:
        try:
            added, skipped = parser(text, tag_clean, src)
            break
        except ValueError as e:
            errors.append(str(e))
        except Exception as e:
            return JSONResponse({"error": str(e)}, status_code=400)
    if added is None:
        if tgt == "contacts":
            return JSONResponse({"error": "В файле нет ни телефона, ни @username — по такому "
                                          "человеку невозможно завести контакт: писать будет "
                                          "некуда. Нужна колонка «Телефон» или «Telegram». "
                                          "Если это выгрузка ЮРЛИЦ (Наименование/ИНН) — грузи "
                                          "её в разделе «Компании». Подробно: "
                                          + " / ".join(errors)}, status_code=400)
        if tgt == "companies":
            return JSONResponse({"error": "Не нашёл колонку «Наименование» — для компаний она "
                                          "обязательна. Если это список ЛЮДЕЙ (Имя/Телефон/"
                                          "Telegram) — грузи его в разделе «Контакты». Подробно: "
                                          + " / ".join(errors)}, status_code=400)
        return JSONResponse({"error": "не понял формат файла. " + " / ".join(errors)},
                            status_code=400)
    with database.get_conn() as conn:
        total = conn.execute("SELECT COUNT(*) c FROM contacts").fetchone()["c"]
        co_total = conn.execute("SELECT COUNT(*) c FROM companies").fetchone()["c"]
        # сколько именно этот источник дал в каждом разделе — чтобы ответ был проверяемым,
        # а не «загружено 51» без указания места
        src_contacts = conn.execute("SELECT COUNT(*) c FROM contacts WHERE source=?", (src,)).fetchone()["c"]
        src_companies = conn.execute("SELECT COUNT(*) c FROM companies WHERE source=?", (src,)).fetchone()["c"]
    return JSONResponse({"ok": True, "imported": added, "skipped": skipped, "total": total,
                         "companies": co_total, "kind": kind,
                         "src_contacts": src_contacts, "src_companies": src_companies})


# ---- Чаты ----------------------------------------------------------------- #
# Короче этого наша реплика — ещё стук или эмодзи-пинок, длиннее — питч с оффером.
# По нему отличаем «да» на предложение от «да» на вопрос-знакомство: ответ на стук
# («живу в Крыму») — не согласие с офертой, человек о проекте ещё не слышал.
# Замерено на 9407: стуки 110-126 знаков, питчи >200 (между 141 и 200 — 48 реплик из
# 1387, это дожимы-напоминания, их тоже не считаем оффером).
OFFER_MIN_LEN = 200


@app.get("/api/chats")
def chats() -> JSONResponse:
    """Список диалогов + аккаунт, с которого ведётся каждый.

    Аккаунт берём из ПОСЛЕДНЕГО сообщения (messages.account_id) — того же источника,
    что и подписи под пузырями в самой переписке (contact_detail). Раньше брали из
    campaign_contacts, и это было ненадёжно ДВОЯКО: такой записи вовсе нет, если
    контакт написал первым сам (не через рассылку), а «🔄 Обнулить тест» её ещё и
    удаляет намеренно. В обоих случаях аккаунт пропадал из фильтра «любой аккаунт» и
    из подписи в списке слева — оператор не мог понять, с какого номера идёт диалог,
    хотя сама переписка (и подписи в ней) были на месте."""
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            """
            SELECT c.id, c.name, c.username, c.status, c.tags, COALESCE(c.is_test,0) AS is_test,
                   (SELECT COUNT(*) FROM messages m WHERE m.contact_id = c.id) AS msg_count,
                   (SELECT COUNT(*) FROM messages m WHERE m.contact_id = c.id AND m.direction='in') AS in_cnt,
                   (SELECT text FROM messages m WHERE m.contact_id = c.id ORDER BY m.id DESC LIMIT 1) AS last_text,
                   (SELECT direction FROM messages m WHERE m.contact_id = c.id ORDER BY m.id DESC LIMIT 1) AS last_dir,
                   (SELECT MAX(ts) FROM messages m WHERE m.contact_id = c.id) AS last_ts,
                   (SELECT COALESCE(a.label, a.username, a.phone) FROM messages m
                      LEFT JOIN accounts a ON a.id=m.account_id
                      WHERE m.contact_id=c.id AND m.account_id IS NOT NULL
                      ORDER BY m.id DESC LIMIT 1) AS account_label,
                   (SELECT m.account_id FROM messages m
                      WHERE m.contact_id=c.id AND m.account_id IS NOT NULL
                      ORDER BY m.id DESC LIMIT 1) AS account_id,
                   -- кампания: контакт мог участвовать в нескольких по очереди
                   -- (ретаргет), берём последнюю по sent_at — у campaign_contacts
                   -- нет автоинкрементного id, только UNIQUE(campaign_id, contact_id)
                   (SELECT cc.campaign_id FROM campaign_contacts cc
                      WHERE cc.contact_id=c.id ORDER BY cc.sent_at DESC LIMIT 1) AS campaign_id,
                   (SELECT camp.name FROM campaign_contacts cc
                      JOIN campaigns camp ON camp.id=cc.campaign_id
                      WHERE cc.contact_id=c.id ORDER BY cc.sent_at DESC LIMIT 1) AS campaign_name,
                   -- Сказал «да» УЖЕ ПОСЛЕ оффера: положительный интент, перед которым
                   -- была наша длинная реплика с питчем. Ответ на стук («живу в Крыму»)
                   -- сюда не попадает — человек о проекте ещё не слышал. Это тот самый
                   -- признак, по которому оператор ищет реально тёплых: статусы его не
                   -- дают, они все про факт переписки, а не про этап воронки.
                   EXISTS (SELECT 1 FROM messages m WHERE m.contact_id=c.id
                             AND m.direction='in' AND m.intent IN ('agreed','positive')
                             AND EXISTS (SELECT 1 FROM messages o WHERE o.contact_id=c.id
                                         AND o.direction='out' AND o.id<m.id
                                         AND LENGTH(o.text)>=""" + str(OFFER_MIN_LEN) + """)) AS qualified
            FROM contacts c
            WHERE EXISTS (SELECT 1 FROM messages m WHERE m.contact_id = c.id)
            ORDER BY last_ts DESC
            """
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r); d["tags"] = _split_tags(d.get("tags")); out.append(d)
    return JSONResponse(out)


# ---- Проекты (верхний уровень: проект → кампании) ------------------------- #
@app.get("/api/projects")
def projects_list(archived: int = 0) -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            """SELECT p.*, co.name AS client_company_name, c.person_name AS client_contact_name,
                      c.name AS client_contact_display
               FROM projects p
               LEFT JOIN companies co ON co.id=p.client_company_id
               LEFT JOIN contacts c ON c.id=p.client_contact_id
               WHERE (?=1 AND p.status='archived') OR (?=0 AND IFNULL(p.status,'')<>'archived')
               ORDER BY p.id DESC""",
            (1 if archived else 0, 1 if archived else 0),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["campaigns"] = conn.execute("SELECT COUNT(*) c FROM campaigns WHERE project_id=?", (r["id"],)).fetchone()["c"]
            # клиент — компания ИЛИ человек, никогда оба: фронту проще один готовый ярлык
            d["client_name"] = d.get("client_company_name") or d.get("client_contact_name") or d.get("client_contact_display")
            out.append(d)
    return JSONResponse(out)


@app.post("/api/projects")
def projects_create(payload: dict = Body(...)) -> JSONResponse:
    name = (payload.get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "нужно название проекта"}, status_code=400)
    with database.get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO projects (name, entity, description, client_company_id, client_contact_id, "
            "goal, ideal_result, deadline) VALUES (?,?,?,?,?,?,?,?)",
            (name, payload.get("entity") or None, payload.get("description") or None,
             payload.get("client_company_id") or None, payload.get("client_contact_id") or None,
             payload.get("goal") or None, payload.get("ideal_result") or None,
             payload.get("deadline") or None),
        )
    return JSONResponse({"ok": True, "id": cur.lastrowid})


@app.post("/api/project/{pid}/update")
def projects_update(pid: int, payload: dict = Body(...)) -> JSONResponse:
    with database.get_conn() as conn:
        conn.execute(
            "UPDATE projects SET name=?, entity=?, description=?, status=?, client_company_id=?, "
            "client_contact_id=?, goal=?, ideal_result=?, deadline=? WHERE id=?",
            (payload.get("name"), payload.get("entity") or None, payload.get("description") or None,
             payload.get("status") or "active", payload.get("client_company_id") or None,
             payload.get("client_contact_id") or None, payload.get("goal") or None,
             payload.get("ideal_result") or None, payload.get("deadline") or None, pid),
        )
    return JSONResponse({"ok": True})


@app.post("/api/project/{pid}/archive")
def projects_archive(pid: int, payload: dict = Body(default={})) -> JSONResponse:
    """Убрать проект с глаз, не теряя кампании: список проектов копится, а старые
    направления бизнеса не удаляют — их закрывают, историю кампаний не рвём."""
    archived = payload.get("archived", True)
    with database.get_conn() as conn:
        conn.execute("UPDATE projects SET status=? WHERE id=?",
                     ("archived" if archived else "active", pid))
    return JSONResponse({"ok": True, "archived": bool(archived)})


@app.post("/api/project/{pid}/delete")
def projects_delete(pid: int) -> JSONResponse:
    with database.get_conn() as conn:
        conn.execute("DELETE FROM projects WHERE id=?", (pid,))
        conn.execute("UPDATE campaigns SET project_id=NULL WHERE project_id=?", (pid,))
    return JSONResponse({"ok": True})


# ---- Контекст контакта для агента (досье) --------------------------------- #
@app.post("/api/contact/{contact_id}/send")
def contact_send(contact_id: int, payload: dict = Body(...)) -> JSONResponse:
    """Написать человеку РУКАМИ из «Диалогов», от имени того же аккаунта, что вёл диалог.

    Зачем: оператор видит переписку в пульте, но вмешаться мог только уйдя в Telegram с
    телефона — а там он пишет от СВОЕГО номера, и для клиента в одной ветке вдруг
    появляется второй собеседник. Плюс такое сообщение не попадало в книжку, и агент,
    подключившись позже, отвечал так, будто его не было: переспрашивал уже отвеченное.

    Сообщение пишется в messages как direction='out' с тем же account_id — то есть
    ложится в ту же ленту, что и реплики бота. Агент историю берёт оттуда же
    (database.get_history → _history_for_agent, где 'out' становится его собственной
    репликой), поэтому подключившись позже он видит ручную переписку как свою и
    продолжает с того же места, не начиная заново.

    Шлём через соединение слушателя (listener.send_via_listener), а не своим клиентом:
    вторая сессия тем же ключом с другого IP сжигает аккаунт (см. session_check).

    voice_id (необязательно) — заготовка кампании этого контакта: уходит голосовым
    сразу после текста и отмечается в voice_sent, чтобы агент не повторил её."""
    text = (payload.get("text") or "").strip()
    if not text:
        return JSONResponse({"error": "пустое сообщение"}, status_code=400)

    database.init_db()
    with database.get_conn() as conn:
        row = conn.execute(
            "SELECT c.id, c.name, c.username, c.tg_user_id, "
            # аккаунт диалога — из последнего сообщения, тот же источник, что у
            # «Диалогов» и подписей под пузырями (см. /api/chats)
            "(SELECT m.account_id FROM messages m WHERE m.contact_id=c.id "
            " AND m.account_id IS NOT NULL ORDER BY m.id DESC LIMIT 1) AS account_id "
            "FROM contacts c WHERE c.id=?", (contact_id,)).fetchone()
    if not row:
        return JSONResponse({"error": "контакт не найден"}, status_code=404)
    d = dict(row)
    acc_id = payload.get("account_id") or d.get("account_id")
    if not acc_id:
        return JSONResponse({"error": "непонятно, с какого аккаунта писать: в этом диалоге ещё "
                                      "не было исходящих. Напиши первым из кампании."},
                            status_code=400)
    if not d.get("tg_user_id"):
        return JSONResponse({"error": "у контакта нет tg_user_id — Telegram не пробит, "
                                      "отправлять некуда"}, status_code=400)

    voice, voice_path = None, None
    if payload.get("voice_id"):
        from channels import voice_notes
        with database.get_conn() as conn:
            voice = conn.execute(
                "SELECT v.* FROM campaign_voices v JOIN campaign_contacts cc "
                "ON cc.campaign_id=v.campaign_id WHERE v.id=? AND cc.contact_id=?",
                (int(payload["voice_id"]), contact_id)).fetchone()
            already = conn.execute(
                "SELECT 1 FROM voice_sent WHERE contact_id=? AND voice_id=?",
                (contact_id, int(payload["voice_id"]))).fetchone()
        voice_path = voice_notes.path_of(voice["file"]) if voice else None
        if not voice_path:
            return JSONResponse({"error": "такого голосового нет в кампании контакта"},
                                status_code=404)
        if already:
            return JSONResponse({"error": "это голосовое человеку уже отправляли"},
                                status_code=409)
        voice = dict(voice)

    from channels import listener
    sent = listener.send_via_listener(int(acc_id), int(d["tg_user_id"]), [text])
    if not sent:
        return JSONResponse({"error": "слушатель не держит этот аккаунт — сообщение не ушло. "
                                      "Проверь его сессию и прокси в «Аккаунтах»."}, status_code=502)

    with database.get_conn() as conn:
        database.add_message(conn, contact_id, "out", text, intent=None, account_id=int(acc_id),
                             tg_msg_ids=sent)
        # Оператор сам написал согласившемуся лиду — значит, связался: цвет гаснет.
        conn.execute("UPDATE contacts SET owner_contacted_at=datetime('now') "
                     "WHERE id=? AND lead_since IS NOT NULL AND owner_contacted_at IS NULL",
                     (contact_id,))
    if voice:
        vid = listener.send_voice_via_listener(int(acc_id), int(d["tg_user_id"]), voice_path,
                                               voice.get("duration") or 0)
        if not vid:
            return JSONResponse({"error": "текст ушёл, а голосовое нет — смотри логи слушателя"},
                                status_code=502)
        note = f"[голосовое «{voice.get('name')}»: {voice.get('transcript') or ''}]"
        with database.get_conn() as conn:
            database.add_message(conn, contact_id, "out", note, intent=None,
                                 account_id=int(acc_id), tg_msg_ids=[vid])
            voice_notes.mark_sent(conn, contact_id, voice["id"])
    return JSONResponse({"ok": True, "account_id": int(acc_id)})


@app.post("/api/contact/{contact_id}/message/{msg_id}/edit")
def contact_message_edit(contact_id: int, msg_id: int, payload: dict = Body(...)) -> JSONResponse:
    """Отредактировать «для всех» уже отправленную реплику — и у нас, и в Telegram
    у собеседника. Только для direction='out' с известным tg_msg_id — как и
    contact_message_delete, но правит текст, а не сносит сообщение целиком.

    Правка возможна только для сообщений с ОДНИМ tg_msg_id: опенер, ушедший
    залпом (несколько строк → несколько сообщений), редактируется по одному —
    Telegram не даёт объединить несколько сообщений в одно правкой."""
    text = (payload.get("text") or "").strip()
    if not text:
        return JSONResponse({"error": "пустой текст"}, status_code=400)
    with database.get_conn() as conn:
        row = conn.execute(
            "SELECT m.id, m.direction, m.account_id, m.tg_msg_id, c.tg_user_id "
            "FROM messages m JOIN contacts c ON c.id = m.contact_id "
            "WHERE m.id=? AND m.contact_id=?", (msg_id, contact_id)).fetchone()
    if not row:
        return JSONResponse({"error": "сообщение не найдено"}, status_code=404)
    if row["direction"] != "out":
        return JSONResponse({"error": "нельзя редактировать чужое сообщение — Telegram это не позволяет"},
                            status_code=400)
    if not row["tg_msg_id"] or not row["account_id"] or not row["tg_user_id"]:
        return JSONResponse({"error": "у этого сообщения нет id в Telegram (старая запись, "
                                      "до появления правки) — исправить можно только вручную в самом Telegram"},
                            status_code=400)
    ids = [int(x) for x in str(row["tg_msg_id"]).split(",") if x.strip()]
    if len(ids) != 1:
        return JSONResponse({"error": "это сообщение состоит из нескольких строк опенера — "
                                      "редактирование по одной строке пока не поддержано"},
                            status_code=400)

    from channels import listener
    ok = listener.edit_via_listener(int(row["account_id"]), int(row["tg_user_id"]), ids[0], text)
    if not ok:
        return JSONResponse({"error": "слушатель не держит этот аккаунт — не отредактировалось. "
                                      "Проверь его сессию в «Аккаунтах»."}, status_code=502)

    with database.get_conn() as conn:
        conn.execute("UPDATE messages SET text=? WHERE id=?", (text, msg_id))
    return JSONResponse({"ok": True})


@app.post("/api/contact/{contact_id}/message/{msg_id}/delete")
def contact_message_delete(contact_id: int, msg_id: int) -> JSONResponse:
    """Удалить конкретную реплику бота «для всех» — и у нас, и в Telegram у собеседника.

    Только для direction='out' с известным tg_msg_id: свои сообщения Telegram даёт стереть
    у обеих сторон (revoke=True), чужие — нет и не должен. Шлём через то же соединение
    слушателя, что и обычную отправку (см. contact_send) — второй клиент той же сессией
    сжигает аккаунт."""
    with database.get_conn() as conn:
        row = conn.execute(
            "SELECT m.id, m.direction, m.account_id, m.tg_msg_id, c.tg_user_id "
            "FROM messages m JOIN contacts c ON c.id = m.contact_id "
            "WHERE m.id=? AND m.contact_id=?", (msg_id, contact_id)).fetchone()
    if not row:
        return JSONResponse({"error": "сообщение не найдено"}, status_code=404)
    if row["direction"] != "out":
        return JSONResponse({"error": "нельзя удалить чужое сообщение — Telegram это не позволяет"},
                            status_code=400)
    if not row["tg_msg_id"] or not row["account_id"] or not row["tg_user_id"]:
        return JSONResponse({"error": "у этого сообщения нет id в Telegram (старая запись, "
                                      "до появления удаления) — стереть можно только вручную в самом Telegram"},
                            status_code=400)

    ids = [int(x) for x in str(row["tg_msg_id"]).split(",") if x.strip()]
    from channels import listener
    ok = listener.delete_via_listener(int(row["account_id"]), int(row["tg_user_id"]), ids)
    if not ok:
        return JSONResponse({"error": "слушатель не держит этот аккаунт — не удалилось. "
                                      "Проверь его сессию в «Аккаунтах»."}, status_code=502)

    with database.get_conn() as conn:
        conn.execute("DELETE FROM messages WHERE id=?", (msg_id,))
    return JSONResponse({"ok": True})


@app.post("/api/contact/{contact_id}/bot_pause")
def contact_bot_pause(contact_id: int, payload: dict = Body(...)) -> JSONResponse:
    """Ручное управление диалогом: приостановить/вернуть авто-ответ агента ИМЕННО
    этому контакту, не трогая всю кампанию. Приостановленный контакт агент не
    дожимает и не отвечает ему сам (см. _agent_reply/scheduler) — оператор ведёт
    переписку сам через «Написать самому». Включив авто обратно, агент подхватит
    диалог с полной историей, включая ручные реплики — как обычно."""
    paused = bool(payload.get("paused"))
    with database.get_conn() as conn:
        camp = database.get_contact_campaign(conn, contact_id)
        if not camp:
            return JSONResponse({"error": "у контакта нет кампании — управлять паузой нечем"},
                                status_code=400)
        if paused:
            database.pause_campaign_contacts(conn, camp["id"], [contact_id])
        else:
            conn.execute("DELETE FROM campaign_paused_contacts WHERE campaign_id=? AND contact_id=?",
                        (camp["id"], contact_id))
    return JSONResponse({"ok": True, "paused": paused})


@app.post("/api/contact/{contact_id}/context")
def set_agent_context(contact_id: int, payload: dict = Body(...)) -> JSONResponse:
    ctx = (payload.get("agent_context") or "").strip() or None
    with database.get_conn() as conn:
        conn.execute("UPDATE contacts SET agent_context=?, updated_at=datetime('now') WHERE id=?", (ctx, contact_id))
    return JSONResponse({"ok": True})


# ---- Кампании ------------------------------------------------------------- #
def _sync_campaign_accounts(conn, cid: int, account_ids, account_limits: dict | None = None) -> None:
    """Полная пересборка команды кампании (какие агенты её работают + лимит/день
    на КАЖДЫЙ — сколько эта кампания вправе слать именно с него в сутки).
    account_limits: {account_id (int|str): daily_limit}. Пусто у аккаунта — падает
    обратно на его общий daily_limit (см. COALESCE в campaign_send._team)."""
    account_limits = account_limits or {}
    # Команда пересобирается целиком при каждом сохранении формы — без этого
    # «тихий заход» номера молча слетал бы от любого «Сохранить».
    quiet = {r["account_id"]: r["quiet_until"] for r in conn.execute(
        "SELECT account_id, quiet_until FROM campaign_accounts "
        "WHERE campaign_id=? AND quiet_until IS NOT NULL", (cid,))}
    conn.execute("DELETE FROM campaign_accounts WHERE campaign_id=?", (cid,))
    for aid in (account_ids or []):
        try:
            aid_i = int(aid)
        except (TypeError, ValueError):
            continue
        lim = account_limits.get(aid_i) if aid_i in account_limits else account_limits.get(str(aid_i))
        try:
            lim = int(lim) if lim not in (None, "") else None
        except (TypeError, ValueError):
            lim = None
        conn.execute(
            "INSERT OR IGNORE INTO campaign_accounts (campaign_id, account_id, daily_limit, quiet_until) "
            "VALUES (?,?,?,?)",
            (cid, aid_i, lim, quiet.get(aid_i)),
        )


def _busy_campaign_accounts(conn, account_ids, current_campaign_id: int | None = None) -> list[dict]:
    """An account may be in drafts, but not in two running campaigns."""
    ids = []
    for aid in account_ids or []:
        try:
            ids.append(int(aid))
        except (TypeError, ValueError):
            continue
    if not ids:
        return []
    sql = (
        "SELECT a.id AS account_id, COALESCE(a.label,a.phone,'#' || a.id) AS account, "
        "c.id AS campaign_id, c.name AS campaign, c.channel AS channel "
        "FROM campaign_accounts ca JOIN campaigns c ON c.id=ca.campaign_id "
        "JOIN accounts a ON a.id=ca.account_id "
        "WHERE c.status='running' AND ca.account_id IN ({})"
    ).format(",".join("?" * len(ids)))
    params = list(ids)
    if current_campaign_id is not None:
        sql += " AND c.id<>?"
        params.append(current_campaign_id)
    rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    # Занят номер только по ОБЩЕМУ каналу. Telegram и WhatsApp у номера — разные
    # транспорты со своими лимитами: 702 может стучаться в TG по одной кампании и
    # в WhatsApp по другой, сокеты и дневные нормы у них не пересекаются.
    if current_campaign_id is not None:
        cur = conn.execute("SELECT channel FROM campaigns WHERE id=?",
                           (current_campaign_id,)).fetchone()
        mine = set(_camp_channels(cur["channel"] if cur else None))
        rows = [r for r in rows if mine & set(_camp_channels(r["channel"]))]
    for r in rows:
        r.pop("channel", None)
    return rows


def _camp_channels(channel: str | None) -> list[str]:
    return [c.strip() for c in (channel or "telegram").split(",") if c.strip()]


def _channel_clause(channel: str | None) -> str:
    """SQL-условие «контакт достижим хотя бы по одному из выбранных каналов».
    channel может быть 'telegram', 'whatsapp' или 'telegram,whatsapp'."""
    chans = [c.strip() for c in (channel or "").split(",") if c.strip()]
    conds = []
    if "telegram" in chans:
        conds.append("has_tg IN ('yes','unknown')")
    if "whatsapp" in chans:
        conds.append("has_wa IN ('yes','unknown')")
    return "(" + " OR ".join(conds) + ")" if conds else ""


def _audience_where(cid, tag, channel, channel_clause: str | None = None,
                    verified_only: bool = False) -> tuple[str, list]:
    """Условие «кто сейчас в очереди этой кампании» — ЕДИНСТВЕННЫЙ источник правды.

    Раньше те же условия дублировались в preflight, и копии разъехались: там tag шёл
    через .strip(), здесь — сырой, а `audience_tag` при сохранении не тримится. Хвостовой
    пробел в теге давал разные выборки, из-за чего «достижимо» оказывалось больше самой
    аудитории и предупреждение про ImportContacts пропадало. Считаем в одном месте.

    channel_clause — подменить канальное условие (preflight меряет ТОЛЬКО TG-достижимость).
    """
    # На паузе — не в счёт "в очереди": они пока не уйдут, пока не снимут паузу.
    where = ("status='new' AND deleted_at IS NULL "
             "AND (outreach_campaign_id IS NULL OR outreach_campaign_id=?) "
             "AND (username IS NOT NULL OR phone IS NOT NULL) "
             "AND id NOT IN (SELECT contact_id FROM campaign_paused_contacts WHERE campaign_id=?)")
    params: list = [cid, cid]
    cc = _channel_clause(channel) if channel_clause is None else channel_clause
    if cc:
        where += " AND " + cc
    # verified_only повторяет фильтр отправки (campaign_send._audience): когда защита от
    # бана включена, непробитые в очередь не идут, и счётчик аудитории обязан это учесть —
    # иначе карточка обещает 992, а уходит 170, и расхождение опять не объяснить.
    if verified_only and "telegram" in [c.strip() for c in (channel or "").split(",")]:
        where += " AND " + database.TG_REACHABLE_SQL
    tag = (tag or "").strip()
    if tag:
        where += " AND tags LIKE ?"
        params.append(f"%{tag}%")
    return where, params


def _audience_count(conn, cid, tag, channel, verified_only: bool = False) -> int:
    where, params = _audience_where(cid, tag, channel, verified_only=verified_only)
    return conn.execute(f"SELECT COUNT(*) c FROM contacts WHERE {where}", params).fetchone()["c"]


def _camp_row(conn, r) -> dict:
    d = dict(r)
    d["tg_verified_only"] = 1 if d.get("tg_verified_only", 1) in (1, "1", True, None) else 0
    d["audience"] = _audience_count(conn, d["id"], d.get("audience_tag"), d.get("channel"),
                                    verified_only=bool(d["tg_verified_only"]))
    # Сколько ещё подтянется само по мере пробива — чтобы «аудитория 170» не выглядела
    # как потеря базы: остальные не выброшены, они ждут очереди на пробив.
    d["audience_pending_check"] = max(
        _audience_count(conn, d["id"], d.get("audience_tag"), d.get("channel")) - d["audience"], 0)
    d["sent"] = conn.execute(
        "SELECT COUNT(*) c FROM campaign_contacts WHERE campaign_id=? AND contact_id NOT IN (SELECT id FROM contacts WHERE COALESCE(is_test,0)=1)", (d["id"],)
    ).fetchone()["c"]
    # КОГДА реально слали в последний раз и сколько ушло сегодня.
    # Статус 'running' этого не показывает и показать не может: его ставит запуск, а
    # снимает только 'done' (аудитория кончилась) или ручная пауза. Отработал заход —
    # процесс умер, а флаг остался, и кампания месяцами числится «идёт» без единой
    # отправки. Пульт из-за этого врал: «Идёт» пульсировало третьи сутки при нуле.
    # date('now') без 'localtime': sent_at пишется схемой как datetime('now'), то есть
    # в UTC — сравнивать его с локальной датой значило бы ловить расхождение на
    # границе суток (сервер живёт в UTC, оператор в МСК, +3 часа).
    d["sent_today"] = conn.execute(
        "SELECT COUNT(*) c FROM campaign_contacts WHERE campaign_id=? AND contact_id NOT IN (SELECT id FROM contacts WHERE COALESCE(is_test,0)=1) "
        "AND date(sent_at)=date('now')", (d["id"],)
    ).fetchone()["c"]
    # Стук тихого номера («Здравствуйте, Максим?») пишет knock_at при пустом sent_at.
    # Без отдельного счётчика карточка показывала «сегодня отправлено 3», хотя
    # тихие номера за день постучались ещё к шестерым — стуки просто пропадали.
    d["knocked_today"] = conn.execute(
        "SELECT COUNT(*) c FROM campaign_contacts WHERE campaign_id=? AND contact_id NOT IN (SELECT id FROM contacts WHERE COALESCE(is_test,0)=1) "
        "AND sent_at IS NULL AND date(knock_at)=date('now')", (d["id"],)
    ).fetchone()["c"]
    d["last_sent_at"] = (conn.execute(
        "SELECT MAX(COALESCE(sent_at, knock_at)) t FROM campaign_contacts WHERE campaign_id=? AND contact_id NOT IN (SELECT id FROM contacts WHERE COALESCE(is_test,0)=1)", (d["id"],)
    ).fetchone()["t"])
    # Сколько контактов сняли вручную в окне «Кто в рассылке» (кнопка «☐ снять все»
    # кладёт в паузу СРАЗУ ВСЮ текущую очередь). Карточка молчала про это — «в очереди
    # 0» выглядело как «база кончилась», хотя на деле все были живы, просто отключены.
    d["paused"] = conn.execute(
        "SELECT COUNT(*) c FROM campaign_paused_contacts WHERE campaign_id=?", (d["id"],)
    ).fetchone()["c"]
    team_rows = conn.execute(
        "SELECT account_id, daily_limit FROM campaign_accounts WHERE campaign_id=?", (d["id"],)).fetchall()
    d["accounts"] = [r["account_id"] for r in team_rows]
    d["account_limits"] = {str(r["account_id"]): r["daily_limit"] for r in team_rows if r["daily_limit"] is not None}
    return d


@app.get("/api/campaigns")
def campaigns_list(project_id: int | None = None) -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        if project_id:
            rows = conn.execute("SELECT * FROM campaigns WHERE project_id=? ORDER BY id DESC", (project_id,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM campaigns ORDER BY id DESC").fetchall()
        out = [_camp_row(conn, r) for r in rows]
    return JSONResponse(out)


_CAMP_FIELDS = ("name", "product", "audience_tag", "channel", "message_template", "agent_prompt", "kp_text")


@app.post("/api/campaigns")
def campaigns_create(payload: dict = Body(...)) -> JSONResponse:
    f = {k: (payload.get(k) or None) for k in _CAMP_FIELDS}
    f["channel"] = f["channel"] or "telegram"
    if not (f["audience_tag"] or "").strip():
        return JSONResponse({"error": "Выберите сегмент аудитории: кампания без сегмента могла бы взять всю базу."}, status_code=400)
    account_id = payload.get("account_id") or None
    daily_limit = int(payload.get("daily_limit") or 15)
    if not f["name"]:
        return JSONResponse({"error": "нужно название кампании"}, status_code=400)
    project_id = payload.get("project_id") or None
    account_ids = payload.get("account_ids") or []
    account_limits = payload.get("account_limits") or {}
    # Защита от бана по умолчанию ВКЛЮЧЕНА: новая кампания не должна начинать жизнь
    # с резолва сотен непробитых номеров прямо во время рассылки.
    vonly = 1 if payload.get("tg_verified_only", True) else 0
    with database.get_conn() as conn:
        # Новая кампания всегда создаётся черновиком. Аккаунт может состоять
        # в нескольких черновиках, в том числе в отдельном тестовом сценарии;
        # конфликт проверяется, когда кампанию реально запускают.
        cur = conn.execute(
            "INSERT INTO campaigns (name, product, audience_tag, channel, account_id, daily_limit, "
            "message_template, agent_prompt, kp_text, project_id, tg_verified_only, status) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?, 'draft')",
            (f["name"], f["product"], f["audience_tag"], f["channel"], account_id, daily_limit,
             f["message_template"], f["agent_prompt"], f["kp_text"], project_id, vonly),
        )
        # Переговорка и ответственный кампании: заполнены прямо в форме создания —
        # значит их нельзя терять до первого «сохранить» уже существующей кампании.
        conn.execute(
            "UPDATE campaigns SET meeting_url=?, notify_target=?, agent_model=?, "
            "notify_account_id=? WHERE id=?",
            ((payload.get("meeting_url") or "").strip() or None,
             (payload.get("notify_target") or "").strip() or None,
             (payload.get("agent_model") or "").strip() or None,
             int(payload["notify_account_id"]) if payload.get("notify_account_id") else None,
             cur.lastrowid),
        )
        conn.execute(
            "UPDATE campaigns SET work_hours_tz=?, work_hours_start=?, work_hours_end=? WHERE id=?",
            ((payload.get("work_hours_tz") or "").strip() or None,
             (payload.get("work_hours_start") or "").strip() or None,
             (payload.get("work_hours_end") or "").strip() or None,
             cur.lastrowid),
        )
        _sync_campaign_accounts(conn, cur.lastrowid, account_ids, account_limits)
    return JSONResponse({"ok": True, "id": cur.lastrowid})


@app.post("/api/campaign/{cid}/update")
def campaign_update(cid: int, payload: dict = Body(...)) -> JSONResponse:
    f = {k: (payload.get(k) or None) for k in _CAMP_FIELDS}
    f["channel"] = f["channel"] or "telegram"
    if not (f["audience_tag"] or "").strip():
        return JSONResponse({"error": "Выберите сегмент аудитории: кампания без сегмента могла бы взять всю базу."}, status_code=400)
    account_id = payload.get("account_id") or None
    daily_limit = int(payload.get("daily_limit") or 15)
    if not f["name"]:
        return JSONResponse({"error": "нужно название кампании"}, status_code=400)
    project_id = payload.get("project_id") or None
    account_ids = payload.get("account_ids")
    account_limits = payload.get("account_limits") or {}
    with database.get_conn() as conn:
        row = conn.execute("SELECT id, status FROM campaigns WHERE id=?", (cid,)).fetchone()
        if not row:
            return JSONResponse({"error": "кампания не найдена"}, status_code=404)
        # Команду черновика можно сохранить, даже если отправители участвуют
        # в активной кампании: это необходимо для теста на своих номерах.
        # Для запущенной кампании прежняя защита от параллельной рассылки остаётся.
        if account_ids is not None and row["status"] == "running":
            busy = _busy_campaign_accounts(conn, account_ids, cid)
            if busy:
                names = ", ".join(f"{x['account']} → «{x['campaign']}»" for x in busy)
                return JSONResponse({"error": f"Аккаунты уже заняты активной кампанией: {names}"}, status_code=409)
        # Флаг шлём только если он реально пришёл: частичные сохранения (из других форм,
        # не содержащих галочку) не должны молча снимать защиту от бана.
        conn.execute(
            "UPDATE campaigns SET name=?, product=?, audience_tag=?, channel=?, account_id=?, "
            "daily_limit=?, message_template=?, agent_prompt=?, kp_text=?, project_id=? WHERE id=?",
            (f["name"], f["product"], f["audience_tag"], f["channel"], account_id, daily_limit,
             f["message_template"], f["agent_prompt"], f["kp_text"], project_id, cid),
        )
        if "tg_verified_only" in payload:
            conn.execute("UPDATE campaigns SET tg_verified_only=? WHERE id=?",
                         (1 if payload.get("tg_verified_only") else 0, cid))
        # Своя переговорка и свой ответственный у кампании. Пишем только пришедшие поля:
        # форма может сохраняться частично, и молча стирать чужую настройку нельзя.
        for key in ("meeting_url", "notify_target", "agent_model"):
            if key in payload:
                conn.execute(f"UPDATE campaigns SET {key}=? WHERE id=?",
                             ((payload.get(key) or "").strip() or None, cid))
        if "notify_account_id" in payload:
            acc = payload.get("notify_account_id")
            conn.execute("UPDATE campaigns SET notify_account_id=? WHERE id=?",
                         (int(acc) if acc else None, cid))
        # Свой текст дожима кампании. Без сохранения здесь поле можно было задать
        # только прямым запросом в базу, а планировщик без него брал ОБЩУЮ лесенку
        # про «объединить усилия» — в продающей кампании это сообщение не в тему
        # (см. scheduler.collect_due и инцидент 17-18.09 по 9407).
        if "extra_followup_template" in payload:
            conn.execute("UPDATE campaigns SET extra_followup_template=? WHERE id=?",
                         ((payload.get("extra_followup_template") or "").strip() or None, cid))
        for key in ("work_hours_tz", "work_hours_start", "work_hours_end"):
            if key in payload:
                conn.execute(f"UPDATE campaigns SET {key}=? WHERE id=?",
                             ((payload.get(key) or "").strip() or None, cid))
        if "quiet_opener_template" in payload:
            conn.execute("UPDATE campaigns SET quiet_opener_template=? WHERE id=?",
                         ((payload.get("quiet_opener_template") or "").strip() or None, cid))
        # Тёплая лесенка дожима (scheduler.WARM_*) и голосовое первым касанием.
        # Пишем только пришедшие ключи: частичное сохранение не должно их сбрасывать.
        if "warm_ladder" in payload:
            conn.execute("UPDATE campaigns SET warm_ladder=? WHERE id=?",
                         (1 if payload.get("warm_ladder") else 0, cid))
        if "human_rhythm" in payload:
            conn.execute("UPDATE campaigns SET human_rhythm=? WHERE id=?",
                         (1 if payload.get("human_rhythm") else 0, cid))
        if "opener_voice_id" in payload:
            ov = payload.get("opener_voice_id")
            conn.execute("UPDATE campaigns SET opener_voice_id=? WHERE id=?",
                         (int(ov) if str(ov or "").strip().isdigit() else None, cid))
        if account_ids is not None:
            _sync_campaign_accounts(conn, cid, account_ids, account_limits)
        # {account_id: "YYYY-MM-DD HH:MM:SS" | null} — до какой даты номер пишет тихим
        # заходом. Пишем после пересборки команды, чтобы новые номера тоже получили дату.
        for aid, until in (payload.get("account_quiet_until") or {}).items():
            conn.execute("UPDATE campaign_accounts SET quiet_until=? "
                         "WHERE campaign_id=? AND account_id=?",
                         ((str(until).strip() or None) if until else None, cid, int(aid)))
    return JSONResponse({"ok": True, "id": cid})


@app.post("/api/campaign/{cid}/test_contacts")
def campaign_test_contacts(cid: int, payload: dict = Body(...)) -> JSONResponse:
    """Свои номера/юзернеймы для теста ЭТОЙ кампании — без отдельной тестовой кампании.
    Формат строки: "<номер или @username> [Имя Отчество]" — всё после первого пробела
    идёт в обращение {name} (см. channels.campaign_send._greeting). Без имени — обращение
    подставится по номеру/юзернейму, как раньше.
    Помечает is_test=1 — такие контакты видит ТОЛЬКО кнопка «🧪 Тест» (см. channels/
    campaign_send._audience), в боевой заход они не попадают и его квоту не съедают.
    Сбрасывает статус в 'new' (даже если контакт уже был раньше) и добавляет тег
    аудитории кампании — иначе не попадут в фильтр _audience по audience_tag."""
    raw = (payload.get("text") or "").strip()
    if not raw:
        return JSONResponse({"error": "пусто — введи хотя бы один номер или @username"}, status_code=400)
    with database.get_conn() as conn:
        camp = conn.execute("SELECT audience_tag FROM campaigns WHERE id=?", (cid,)).fetchone()
        if not camp:
            return JSONResponse({"error": "кампания не найдена"}, status_code=404)
        tag = (camp["audience_tag"] or "").strip()
        added = 0
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("@"):
                first, _, rest = line.partition(" ")
                uname = first.strip().lstrip("@")
                display_name = rest.strip()
                row_id = database.upsert_contact(conn, source="test", username=uname,
                                                  name=display_name or first.strip(), tags=tag)
            else:
                # Номер сам по себе содержит пробелы («+7 999 123-45-67»), поэтому резать
                # строку по ПЕРВОМУ пробелу нельзя: от номера оставалось «+7», norm_phone
                # возвращал None и контакт молча выбрасывался. Берём ведущий «телефонный»
                # кусок, остальное — обращение.
                import re as _re
                m = _re.match(r"^([+\d][\d\s()+.-]*)(.*)$", line)
                p = norm_phone(m.group(1)) if m else None
                if not p:
                    continue
                display_name = m.group(2).strip()
                row_id = database.upsert_contact(conn, source="test", phone=p,
                                                  name=display_name or p, tags=tag)
            # test_campaign_id — чтобы тестовый номер не всплыл первым в ЧУЖОЙ кампании,
            # чьи теги остались на контакте (см. campaign_send._audience).
            # Статус откатываем в 'new' только у тех, с кем разговор ещё не начался:
            # иначе добавление номера в тест роняло живой диалог обратно в «сырьё» и
            # человеку прилетал опенер поверх переписки (см. _TEST_KEEP_STATUS).
            keep = ",".join("?" * len(_TEST_KEEP_STATUS))
            # test_campaign_id=NULL — номер становится ОБЩИМ тест-номером: он
            # годится для теста любой кампании, а не только той, где его вписали.
            # Это родные номера владельца, их два-три на весь пульт, и заводить их
            # заново под каждую кампанию — лишний шаг, на котором «Тест» отвечал
            # «нет тест-номеров».
            conn.execute(
                f"UPDATE contacts SET is_test=1, test_campaign_id=NULL, "
                f"status=CASE WHEN status IN ({keep}) THEN status ELSE 'new' END WHERE id=?",
                (*_TEST_KEEP_STATUS, row_id))
            added += 1
    if not added:
        return JSONResponse({"error": "не нашёл ни валидного номера, ни @username"}, status_code=400)
    return JSONResponse({"ok": True, "added": added})


@app.get("/api/campaign/{cid}/preview")
def campaign_preview(cid: int) -> JSONResponse:
    """Показать РЕАЛЬНЫЙ текст, который уйдёт каждому получателю — без единой отправки
    в Telegram. Рендерит тот же шаблон (обращение по ФИО, синонимизация {a|b|c}), что и
    боевая рассылка, на тестовых (is_test=1) и на первых из обычной аудитории контактах."""
    from channels.campaign_send import _parts, _greeting, _decision_phrase, _sender_name
    from channels import opener_lint
    database.init_db()
    with database.get_conn() as conn:
        camp = conn.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
        if not camp:
            return JSONResponse({"error": "кампания не найдена"}, status_code=404)
        camp = dict(camp)
        # {sender} показываем как у реального отправителя: основной аккаунт кампании,
        # иначе первый из команды — иначе оператор не увидит, чьим именем представляется.
        acc = conn.execute(
            "SELECT a.tg_name, a.label FROM accounts a "
            "LEFT JOIN campaign_accounts ca ON ca.account_id=a.id AND ca.campaign_id=? "
            "WHERE a.id=? OR ca.campaign_id=? ORDER BY (a.id=?) DESC, a.id LIMIT 1",
            (cid, camp.get("account_id") or 0, cid, camp.get("account_id") or 0),
        ).fetchone()
        sender = _sender_name(dict(acc)) if acc else ""
        tag = (camp.get("audience_tag") or "").strip()
        where = "status='new' AND (username IS NOT NULL OR phone IS NOT NULL)"
        params: list = []
        if tag:
            where += " AND tags LIKE ?"
            params.append(f"%{tag}%")
        rows = conn.execute(
            f"SELECT * FROM contacts WHERE {where} "
            f"ORDER BY COALESCE(is_test,0) DESC, id LIMIT 10", params,
        ).fetchall()
    out = []
    for r in rows:
        name = _greeting(r)
        # strict=False: предпросмотр обязан ПОКАЗАТЬ даже испорченный шаблон —
        # именно чтобы оператор увидел, что уйдёт, и починил (проблемы рядом, в warnings).
        parts = _parts(camp.get("message_template"), name, r["agency"] or r["name"],
                       _decision_phrase(r), sender=sender, strict=False)
        out.append({
            "contact_id": r["id"], "handle": ("@" + r["username"]) if r["username"] else (r["phone"] or "—"),
            "greeting": name or "(без имени — обращение будет пустым)",
            "is_test": bool(r["is_test"]) if "is_test" in r.keys() else False,
            "parts": parts,
        })
    problems = opener_lint.lint(camp.get("message_template"))
    return JSONResponse({"campaign": camp.get("name"), "count": len(out), "items": out,
                         "blocked": bool(opener_lint.severe(problems)),
                         "warnings": opener_lint.report(problems)})


def _safe_kp_name(cid: int, filename: str) -> str:
    """Имя файла КП: c{cid}_<очищенное имя>. Без путей и спецсимволов."""
    base = Path(filename or "kp").name
    base = "".join(ch for ch in base if ch.isalnum() or ch in "._- ").strip() or "kp.pdf"
    return f"c{cid}_{base}"


@app.post("/api/campaign/{cid}/kp")
async def campaign_kp_upload(cid: int, file: UploadFile = File(...)) -> JSONResponse:
    """Прикрепить файл КП к кампании. Агент будет отправлять его файлом в диалоге."""
    database.init_db()
    with database.get_conn() as conn:
        row = conn.execute("SELECT id, kp_file FROM campaigns WHERE id=?", (cid,)).fetchone()
        if not row:
            return JSONResponse({"error": "кампания не найдена"}, status_code=404)
        old = row["kp_file"] if "kp_file" in row.keys() else None
    raw = await file.read()
    if not raw:
        return JSONResponse({"error": "пустой файл"}, status_code=400)
    if len(raw) > 20 * 1024 * 1024:
        return JSONResponse({"error": "файл больше 20 МБ"}, status_code=400)
    KP_DIR.mkdir(parents=True, exist_ok=True)
    name = _safe_kp_name(cid, file.filename)
    (KP_DIR / name).write_bytes(raw)
    if old and old != name:
        try:
            (KP_DIR / old).unlink(missing_ok=True)
        except OSError:
            pass
    with database.get_conn() as conn:
        conn.execute("UPDATE campaigns SET kp_file=? WHERE id=?", (name, cid))
    return JSONResponse({"ok": True, "kp_file": name, "size": len(raw)})


@app.get("/api/campaign/{cid}/kp")
def campaign_kp_download(cid: int):
    """Скачать/посмотреть прикреплённое КП (для проверки оператором)."""
    with database.get_conn() as conn:
        row = conn.execute("SELECT kp_file FROM campaigns WHERE id=?", (cid,)).fetchone()
    name = row["kp_file"] if row and "kp_file" in row.keys() else None
    if not name or not (KP_DIR / name).exists():
        return JSONResponse({"error": "КП не приложено"}, status_code=404)
    return FileResponse(KP_DIR / name, filename=name)


@app.post("/api/campaign/{cid}/kp/delete")
def campaign_kp_delete(cid: int) -> JSONResponse:
    with database.get_conn() as conn:
        row = conn.execute("SELECT kp_file FROM campaigns WHERE id=?", (cid,)).fetchone()
        if not row:
            return JSONResponse({"error": "кампания не найдена"}, status_code=404)
        name = row["kp_file"] if "kp_file" in row.keys() else None
        conn.execute("UPDATE campaigns SET kp_file=NULL WHERE id=?", (cid,))
    if name:
        try:
            (KP_DIR / name).unlink(missing_ok=True)
        except OSError:
            pass
    return JSONResponse({"ok": True})


# ---- Несколько КП в кампании (под типы ЦА; агент сам выбирает уместное) ---- #
@app.get("/api/campaign/{cid}/kps")
def campaign_kps_list(cid: int) -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, campaign_id, name, when_to_use, kp_text, kp_file "
            "FROM campaign_kps WHERE campaign_id=? ORDER BY id", (cid,),
        ).fetchall()
    return JSONResponse([dict(r) for r in rows])


@app.post("/api/campaign/{cid}/kps")
def campaign_kps_save(cid: int, payload: dict = Body(...)) -> JSONResponse:
    """Создать или обновить КП в наборе кампании (name, when_to_use, kp_text)."""
    kp_id = payload.get("id")
    name = (payload.get("name") or "").strip() or None
    when_to_use = (payload.get("when_to_use") or "").strip() or None
    kp_text = (payload.get("kp_text") or "").strip() or None
    with database.get_conn() as conn:
        if kp_id:
            conn.execute(
                "UPDATE campaign_kps SET name=?, when_to_use=?, kp_text=? WHERE id=? AND campaign_id=?",
                (name, when_to_use, kp_text, int(kp_id), cid),
            )
            new_id = int(kp_id)
        else:
            cur = conn.execute(
                "INSERT INTO campaign_kps (campaign_id, name, when_to_use, kp_text) VALUES (?,?,?,?)",
                (cid, name, when_to_use, kp_text),
            )
            new_id = cur.lastrowid
    return JSONResponse({"ok": True, "id": new_id})


@app.get("/api/campaign/{cid}/objections")
def campaign_objections_list(cid: int) -> JSONResponse:
    """База возражений кампании: что говорят люди и как это отрабатывать."""
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, title, objection, answer, COALESCE(enabled,1) enabled, "
            "COALESCE(hits,0) hits, source, contact_id, last_seen, created_at "
            "FROM campaign_objections WHERE campaign_id=? "
            # Сначала то, что ждёт ответа владельца (пустой answer) и что чаще
            # встречается: именно эти строки нужно дописать в первую очередь.
            "ORDER BY (answer IS NULL OR answer='') DESC, hits DESC, id DESC",
            (cid,)).fetchall()
    items = [dict(r) for r in rows]
    return JSONResponse({
        "items": items,
        "ready": sum(1 for x in items if (x["answer"] or "").strip() and x["enabled"]),
        "pending": sum(1 for x in items if not (x["answer"] or "").strip()),
    })


@app.post("/api/campaign/{cid}/objections")
def campaign_objections_save(cid: int, payload: dict = Body(...)) -> JSONResponse:
    """Создать или обновить возражение. Без id — новая строка."""
    oid = payload.get("id")
    title = (payload.get("title") or "").strip() or None
    objection = (payload.get("objection") or "").strip() or None
    answer = (payload.get("answer") or "").strip() or None
    enabled = 1 if payload.get("enabled", True) else 0
    if not objection and not title:
        return JSONResponse({"error": "нужно само возражение или хотя бы название"},
                            status_code=400)
    with database.get_conn() as conn:
        if oid:
            conn.execute(
                "UPDATE campaign_objections SET title=?, objection=?, answer=?, enabled=? "
                "WHERE id=? AND campaign_id=?",
                (title, objection, answer, enabled, int(oid), cid))
            new_id = int(oid)
        else:
            cur = conn.execute(
                "INSERT INTO campaign_objections (campaign_id, title, objection, answer, "
                "enabled, source) VALUES (?,?,?,?,?,'manual')",
                (cid, title, objection, answer, enabled))
            new_id = cur.lastrowid
    return JSONResponse({"ok": True, "id": new_id})


@app.post("/api/campaign/{cid}/objections/{oid}/delete")
def campaign_objections_delete(cid: int, oid: int) -> JSONResponse:
    with database.get_conn() as conn:
        conn.execute("DELETE FROM campaign_objections WHERE id=? AND campaign_id=?", (oid, cid))
    return JSONResponse({"ok": True})


@app.post("/api/campaign/{cid}/kps/{kp_id}/file")
async def campaign_kps_file(cid: int, kp_id: int, file: UploadFile = File(...)) -> JSONResponse:
    with database.get_conn() as conn:
        row = conn.execute("SELECT id, kp_file FROM campaign_kps WHERE id=? AND campaign_id=?", (kp_id, cid)).fetchone()
        if not row:
            return JSONResponse({"error": "КП не найдено"}, status_code=404)
        old = row["kp_file"]
    raw = await file.read()
    if not raw:
        return JSONResponse({"error": "пустой файл"}, status_code=400)
    if len(raw) > 20 * 1024 * 1024:
        return JSONResponse({"error": "файл больше 20 МБ"}, status_code=400)
    KP_DIR.mkdir(parents=True, exist_ok=True)
    name = _safe_kp_name(cid, f"kp{kp_id}_{file.filename}")
    (KP_DIR / name).write_bytes(raw)
    if old and old != name:
        try:
            (KP_DIR / old).unlink(missing_ok=True)
        except OSError:
            pass
    with database.get_conn() as conn:
        conn.execute("UPDATE campaign_kps SET kp_file=? WHERE id=?", (name, kp_id))
    return JSONResponse({"ok": True, "kp_file": name})


@app.get("/api/campaign/{cid}/kps/{kp_id}/file")
def campaign_kps_file_get(cid: int, kp_id: int):
    with database.get_conn() as conn:
        row = conn.execute("SELECT kp_file FROM campaign_kps WHERE id=? AND campaign_id=?", (kp_id, cid)).fetchone()
    name = row["kp_file"] if row else None
    if not name or not (KP_DIR / name).exists():
        return JSONResponse({"error": "файл не приложен"}, status_code=404)
    return FileResponse(KP_DIR / name, filename=name)


@app.post("/api/campaign/{cid}/kps/{kp_id}/delete")
def campaign_kps_delete(cid: int, kp_id: int) -> JSONResponse:
    with database.get_conn() as conn:
        row = conn.execute("SELECT kp_file FROM campaign_kps WHERE id=? AND campaign_id=?", (kp_id, cid)).fetchone()
        name = row["kp_file"] if row else None
        conn.execute("DELETE FROM campaign_kps WHERE id=? AND campaign_id=?", (kp_id, cid))
    if name:
        try:
            (KP_DIR / name).unlink(missing_ok=True)
        except OSError:
            pass
    return JSONResponse({"ok": True})


# ---- Голосовые заготовки кампании (записывает оператор, шлёт агент) ---- #
@app.get("/api/campaign/{cid}/voices")
def campaign_voices_list(cid: int) -> JSONResponse:
    """Список заготовок + техготовность сервера. ffmpeg проверяем здесь, а не в
    момент отправки: узнать, что конвертера нет, оператор должен при настройке
    кампании, а не по молчаливо не ушедшему голосовому в живом диалоге."""
    from channels import voice_notes
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT v.id, v.name, v.when_to_use, v.file, v.duration, v.transcript, "
            "       v.enabled, v.sort_order, "
            "       (SELECT COUNT(*) FROM voice_sent s WHERE s.voice_id=v.id) sent_count "
            "FROM campaign_voices v WHERE v.campaign_id=? "
            "ORDER BY COALESCE(v.sort_order,0), v.id", (cid,),
        ).fetchall()
        camp = conn.execute(
            "SELECT COALESCE(voice_after_reply,0) a, COALESCE(voice_only_interested,1) i "
            "FROM campaigns WHERE id=?", (cid,)).fetchone()
    items = [dict(r) for r in rows]
    for it in items:
        it["file_missing"] = bool(it.get("file")) and voice_notes.path_of(it["file"]) is None
    return JSONResponse({
        "items": items,
        "after_reply": camp["a"] if camp else 0,
        "only_interested": bool(camp["i"]) if camp else True,
        "ffmpeg": bool(voice_notes.ffmpeg_bin()),
    })


@app.post("/api/campaign/{cid}/voices/settings")
def campaign_voices_settings(cid: int, payload: dict = Body(...)) -> JSONResponse:
    """Когда слать голосовое: после какого по счёту ответа человека и только ли
    заинтересованным. 0 — выключено."""
    try:
        after = max(0, min(int(payload.get("after_reply") or 0), 10))
    except (TypeError, ValueError):
        return JSONResponse({"error": "after_reply — число от 0 до 10"}, status_code=400)
    only = 1 if payload.get("only_interested", True) else 0
    with database.get_conn() as conn:
        conn.execute("UPDATE campaigns SET voice_after_reply=?, voice_only_interested=? "
                     "WHERE id=?", (after, only, cid))
    return JSONResponse({"ok": True, "after_reply": after, "only_interested": bool(only)})


@app.post("/api/campaign/{cid}/voices")
def campaign_voices_save(cid: int, payload: dict = Body(...)) -> JSONResponse:
    """Создать/обновить карточку заготовки (без самого файла — он грузится отдельно)."""
    database.init_db()
    vid = payload.get("id")
    name = (payload.get("name") or "").strip() or None
    when_to_use = (payload.get("when_to_use") or "").strip() or None
    transcript = (payload.get("transcript") or "").strip() or None
    enabled = 0 if payload.get("enabled") is False else 1
    try:
        order = int(payload.get("sort_order") or 0)
    except (TypeError, ValueError):
        order = 0
    with database.get_conn() as conn:
        if vid:
            conn.execute(
                "UPDATE campaign_voices SET name=?, when_to_use=?, transcript=?, "
                "enabled=?, sort_order=? WHERE id=? AND campaign_id=?",
                (name, when_to_use, transcript, enabled, order, int(vid), cid))
            new_id = int(vid)
        else:
            cur = conn.execute(
                "INSERT INTO campaign_voices (campaign_id, name, when_to_use, transcript, "
                "enabled, sort_order) VALUES (?,?,?,?,?,?)",
                (cid, name, when_to_use, transcript, enabled, order))
            new_id = cur.lastrowid
    return JSONResponse({"ok": True, "id": new_id})


@app.post("/api/campaign/{cid}/voices/{vid}/file")
async def campaign_voices_file(cid: int, vid: int, file: UploadFile = File(...)) -> JSONResponse:
    """Залить запись. Приводим к ogg/opus сразу при загрузке, а не при отправке:
    ошибку конвертации оператор должен увидеть здесь и сейчас, с файлом в руках."""
    from channels import voice_notes
    from starlette.concurrency import run_in_threadpool
    with database.get_conn() as conn:
        row = conn.execute("SELECT id, file FROM campaign_voices WHERE id=? AND campaign_id=?",
                           (vid, cid)).fetchone()
        if not row:
            return JSONResponse({"error": "заготовка не найдена"}, status_code=404)
        old = row["file"]
    raw = await file.read()
    if not raw:
        return JSONResponse({"error": "пустой файл"}, status_code=400)
    if len(raw) > voice_notes.MAX_BYTES:
        return JSONResponse({"error": "запись больше 20 МБ — это не голосовое"},
                            status_code=400)
    ext = Path(file.filename or "").suffix.lower()
    if ext and ext not in voice_notes.ALLOWED_EXT:
        return JSONResponse({"error": f"формат {ext} не поддерживается"}, status_code=400)
    try:
        data, duration = await run_in_threadpool(
            voice_notes.ensure_voice_ogg, raw, file.filename or "voice")
    except voice_notes.VoiceError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    voice_notes.VOICE_DIR.mkdir(parents=True, exist_ok=True)
    name = f"c{cid}_v{vid}.ogg"
    (voice_notes.VOICE_DIR / name).write_bytes(data)
    if old and old != name:
        try:
            (voice_notes.VOICE_DIR / old).unlink(missing_ok=True)
        except OSError:
            pass
    with database.get_conn() as conn:
        conn.execute("UPDATE campaign_voices SET file=?, duration=? WHERE id=?",
                     (name, duration, vid))
    return JSONResponse({"ok": True, "file": name, "duration": duration,
                         "size": len(data)})


@app.get("/api/campaign/{cid}/voices/{vid}/file")
def campaign_voices_file_get(cid: int, vid: int):
    """Прослушать заготовку в пульте — оператор обязан слышать то, что уйдёт людям."""
    from channels import voice_notes
    with database.get_conn() as conn:
        row = conn.execute("SELECT file FROM campaign_voices WHERE id=? AND campaign_id=?",
                           (vid, cid)).fetchone()
    p = voice_notes.path_of(row["file"] if row else None)
    if p is None:
        return JSONResponse({"error": "запись не приложена"}, status_code=404)
    return FileResponse(p, media_type="audio/ogg", filename=p.name)


@app.post("/api/campaign/{cid}/voices/{vid}/delete")
def campaign_voices_delete(cid: int, vid: int) -> JSONResponse:
    from channels import voice_notes
    with database.get_conn() as conn:
        row = conn.execute("SELECT file FROM campaign_voices WHERE id=? AND campaign_id=?",
                           (vid, cid)).fetchone()
        name = row["file"] if row else None
        conn.execute("DELETE FROM campaign_voices WHERE id=? AND campaign_id=?", (vid, cid))
        conn.execute("DELETE FROM voice_sent WHERE voice_id=?", (vid,))
    if name:
        try:
            (voice_notes.VOICE_DIR / name).unlink(missing_ok=True)
        except OSError:
            pass
    return JSONResponse({"ok": True})


@app.get("/api/campaign/{cid}")
def campaign_detail(cid: int) -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        row = conn.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
        if not row:
            return JSONResponse({"error": "not found"}, status_code=404)
        d = _camp_row(conn, row)
        sample = conn.execute(
            "SELECT id, name, username, phone FROM contacts "
            "WHERE status='new' AND (username IS NOT NULL OR phone IS NOT NULL) "
            + ("AND tags LIKE ? " if d.get("audience_tag") else "")
            + "ORDER BY id LIMIT 8",
            ((f"%{d['audience_tag']}%",) if d.get("audience_tag") else ()),
        ).fetchall()
        d["sample"] = [dict(s) for s in sample]
        d["kps"] = [dict(r) for r in conn.execute(
            "SELECT id, name, when_to_use, kp_text, kp_file FROM campaign_kps WHERE campaign_id=? ORDER BY id",
            (cid,),
        ).fetchall()]
    return JSONResponse(d)


@app.get("/api/campaign/{cid}/preflight")
def campaign_preflight(cid: int) -> JSONResponse:
    """Пред-полётная проверка: что готово/мешает запуску кампании."""
    database.init_db()
    with database.get_conn() as conn:
        camp = conn.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
        if not camp:
            return JSONResponse({"error": "not found"}, status_code=404)
        camp = dict(camp)
        team = [dict(t) for t in conn.execute(
            "SELECT a.*, COALESCE(ca.daily_limit, a.daily_limit) AS cap "
            "FROM accounts a JOIN campaign_accounts ca ON ca.account_id=a.id "
            "WHERE ca.campaign_id=?", (cid,)).fetchall()]
        aud = _audience_count(conn, cid, camp.get("audience_tag"), camp.get("channel"))
        kps = conn.execute("SELECT COUNT(*) c FROM campaign_kps WHERE campaign_id=?", (cid,)).fetchone()["c"]
        has_main = bool(config.TG_STRING_SESSION)

    for t in team:
        t["cold_outreach"] = _cold_outreach_state(t)
    connected = [t for t in team if t.get("tg_session")]
    no_proxy = [t for t in connected if not (t.get("proxy") or "").strip()]
    banned = [t for t in team if t.get("status") == "banned"]
    usable = [t for t in connected if t.get("status") != "banned"]
    cold_ready = [t for t in team if t["cold_outreach"]["eligible"]]

    checks = []
    def add(ok, level, text):
        checks.append({"ok": ok, "level": level, "text": text})

    add(bool((camp.get("channel") or "").strip()), "fail", "Канал выбран" if camp.get("channel") else "Не выбран канал (Telegram/WhatsApp)")
    add(bool((camp.get("message_template") or "").strip()), "fail",
        "Первое сообщение заполнено" if (camp.get("message_template") or "").strip() else "Пустое первое сообщение — нечего слать")
    # Без agent_prompt диалог после первого касания ведёт SYSTEM_PROMPT из кода —
    # заглушка «Академия ИЖС» про строительные компании и созвон на 15 минут. Она
    # осталась в коде как аварийный дефолт для самой первой кампании и не имеет
    # отношения ни к одному реальному скрипту. Раньше это всплывало только когда
    # живой человек уже получал ответ про застройщиков — здесь ловим ДО запуска.
    add(bool((camp.get("agent_prompt") or "").strip()), "fail",
        "Промпт диалога задан" if (camp.get("agent_prompt") or "").strip()
        else "Пустой промпт агента — ответы в диалоге пойдут по промпту-заглушке "
             "(«Академия ИЖС», строительство домов), не по вашему сценарию. "
             "Заполни промпт в «Настроить» перед запуском")
    add(aud > 0, "fail", f"Аудитория: {aud} контактов" if aud > 0 else "Аудитория пуста (проверь тег и канал)")

    if team:
        add(True, "ok", f"Команда отправителей: {len(team)} акк.")
        if cold_ready:
            add(True, "ok", f"Холодную рассылку могут начать сейчас: {len(cold_ready)} из {len(team)}")
        else:
            reasons: dict[str, int] = {}
            for t in team:
                reason = t["cold_outreach"]["text"]
                reasons[reason] = reasons.get(reason, 0) + 1
            brief = "; ".join(f"{n} — {why}" for why, n in reasons.items())
            add(False, "fail", "Нет доступных отправителей для холодного ЛС: " + brief)
        add(len(usable) > 0, "fail",
            f"Подключены (TG✓), не в бане: {len(usable)} из {len(team)}" if usable
            else "Ни один отправитель не подключён/живой — подключи и прогрей")
        add(len(no_proxy) == 0, "warn",
            "У всех отправителей есть прокси" if not no_proxy
            else f"Без прокси: {len(no_proxy)} акк. — из РФ не подключатся (вставь SOCKS5)")
        if banned:
            add(False, "warn", f"В бане: {len(banned)} акк. — выведи из кампании")
        # реальная суммарная ёмкость: только живые не-забаненные, с их персональным (или общим) лимитом
        total_cap = sum(int(t.get("cap") or 15) for t in cold_ready)
        add(bool(cold_ready), "info",
            f"Реальная ёмкость сейчас: до {total_cap}/день на доступных отправителях"
            if cold_ready else "Реальная ёмкость сейчас: 0/день — сначала дождись снятия пауз или добавь зрелые аккаунты")
    else:
        add(has_main, "warn",
            "Команда не назначена — пойдёт с основного аккаунта (.env)" if has_main
            else "Нет ни команды, ни основного аккаунта (.env) — слать нечем")

    add(bool((camp.get("kp_text") or "").strip()) or bool(camp.get("kp_file")) or kps > 0, "info",
        (f"КП: {kps} под типы" if kps else "КП задано") if (kps or camp.get("kp_text") or camp.get("kp_file"))
        else "КП не задано (не критично — агент пришлёт позже, если добавишь)")

    # Чем аудиторию РЕАЛЬНО достать. У кого нет @username и TG не подтверждён, отправка
    # резолвит номер прямо в момент выстрела через ImportContacts — самый заметный для
    # Telegram спам-сигнал (см. предупреждение в channels/phone_resolve). Сотня таких
    # подряд с одного аккаунта = заявка на бан, поэтому пробив надо делать ОТДЕЛЬНЫМ
    # дозированным шагом заранее, а не во время рассылки.
    tg_campaign = "telegram" in [c.strip() for c in (camp.get("channel") or "").split(",")]
    if tg_campaign:
        # Считаем ТОЛЬКО по TG-подмножеству, а не по общей канальной клаузе: у кампании
        # «telegram,whatsapp» клауза пропускает и WA-only контакты (has_tg='no'), а в
        # confirmed они не попадут никогда — и висели бы в «непробитых» вечно, сколько
        # ни жми «Пробить номера в TG». where/params — из общей _audience_where, чтобы
        # выборка не разъехалась с той, по которой считается сама аудитория.
        where, params = _audience_where(cid, camp.get("audience_tag"), camp.get("channel"),
                                        channel_clause="has_tg IN ('yes','unknown')")
        base = f"SELECT COUNT(*) c FROM contacts WHERE {where}"
        with database.get_conn() as conn:
            tg_aud = conn.execute(base, params).fetchone()["c"]
            by_uname = conn.execute(
                base + " AND username IS NOT NULL AND username<>''", params).fetchone()["c"]
            # Достижимость считаем ТЕМ ЖЕ условием, которым отбирает отправка
            # (database.TG_REACHABLE_SQL). Раньше здесь в «достижимые» шло has_tg='yes' —
            # но это догадка импортёра 2ГИС по ссылке t.me, без запроса в Telegram:
            # 14 таких контактов без username и tg_user_id считались готовыми, а на деле
            # резолвились ImportContacts во время рассылки. Предупреждение занижало риск.
            confirmed = conn.execute(
                base + " AND " + database.TG_REACHABLE_SQL, params).fetchone()["c"]
        blind = max(tg_aud - confirmed, 0)
        vonly = bool(camp.get("tg_verified_only", 1))
        if blind and vonly:
            add(True, "ok",
                f"🛡 Защита от бана включена: слать будем только {confirmed} достижимым "
                f"(по @username: {by_uname}). Ещё {blind} ждут пробива и в рассылку НЕ пойдут — "
                f"жми «Пробить номера в TG», по мере пробива они добавятся сами")
        elif blind:
            add(False, "warn",
                f"⚠️ Защита выключена: {blind} из {tg_aud} непробиты, их номера будут резолвиться "
                f"прямо во время рассылки (ImportContacts, риск бана). Включи «слать только "
                f"подтверждённым» или сначала «Пробить номера в TG». Достижимы сейчас: {confirmed}")
        elif tg_aud:
            add(True, "ok", f"TG подтверждён у всей аудитории ({confirmed})")
    else:
        confirmed = blind = 0

    ready = all(c["ok"] for c in checks if c["level"] == "fail")
    return JSONResponse({"ready": ready, "checks": checks, "audience": aud, "team": len(team),
                         "cold_ready": len(cold_ready) if team else 0,
                         "reachable": confirmed, "unresolved": blind})


@app.get("/api/campaign/{cid}/progress")
def campaign_progress(cid: int) -> JSONResponse:
    """Таблица прогресса: кому пишем, с какого аккаунта, отправлено ли (✓)."""
    database.init_db()
    with database.get_conn() as conn:
        camp = conn.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
        if not camp:
            return JSONResponse({"error": "not found"}, status_code=404)
        camp = dict(camp)
        acc = None
        if camp.get("account_id"):
            a = conn.execute("SELECT id,label,phone,username FROM accounts WHERE id=?", (camp["account_id"],)).fetchone()
            acc = dict(a) if a else None
        sent_rows = conn.execute(
            "SELECT cc.contact_id, cc.sent_at, c.name, c.username, c.phone, c.person_name, c.status, c.source, "
            "a.label AS acc_label, a.phone AS acc_phone "
            "FROM campaign_contacts cc JOIN contacts c ON c.id=cc.contact_id "
            "LEFT JOIN accounts a ON a.id=cc.account_id "
            "WHERE cc.campaign_id=? ORDER BY cc.sent_at DESC",
            (cid,),
        ).fetchall()
        sent_ids = {r["contact_id"] for r in sent_rows}
        tag = camp.get("audience_tag")
        channel = camp.get("channel")
        where = "status='new' AND (username IS NOT NULL OR phone IS NOT NULL)"
        params: list = []
        cc = _channel_clause(channel)
        if cc:
            where += " AND " + cc
        if tag:
            where += " AND tags LIKE ?"
            params.append(f"%{tag}%")
        # Показываем МНОГО (не только первые 500) — иначе "показано" в шапке не бьётся
        # с "в очереди N" на карточке кампании (тот счётчик считает всю аудиторию).
        pend = conn.execute(
            f"SELECT id,name,username,phone,person_name,status,source,COALESCE(is_test,0) is_test "
            f"FROM contacts WHERE {where} ORDER BY COALESCE(is_test,0) DESC, id LIMIT 3000",
            params,
        ).fetchall()
        paused_ids = database.paused_contact_ids(conn, cid)
        audience_total = _audience_count(conn, cid, tag, channel)

    def handle(r) -> str:
        return ("@" + r["username"]) if r["username"] else (r["phone"] or "—")

    acc_name = (acc and (acc.get("label") or acc.get("phone"))) or "—"
    rows = []
    for r in sent_rows:
        rows.append({
            "id": r["contact_id"], "name": r["person_name"] or r["name"], "handle": handle(r),
            "sent": True, "sent_at": r["sent_at"], "source": r["source"],
            "account": r["acc_label"] or r["acc_phone"] or acc_name, "status": r["status"],
        })
    for r in pend:
        if r["id"] in sent_ids:
            continue
        rows.append({
            "id": r["id"], "name": r["person_name"] or r["name"], "handle": handle(r),
            "sent": False, "sent_at": None, "account": acc_name, "status": r["status"], "source": r["source"],
            "is_test": bool(r["is_test"]), "is_paused": r["id"] in paused_ids,
        })
    return JSONResponse({"account": acc, "account_name": acc_name, "sent_count": len(sent_ids),
                         "total": len(rows), "audience_total": audience_total, "rows": rows})


def _proxy_key(px: str | None) -> str:
    """Ключ адреса для сравнения: host:port без логина/пароля и схемы.

    Один и тот же выход в интернет записывают по-разному — «socks5://user:pass@1.2.3.4:1080»
    и «1.2.3.4:1080» это ОДИН адрес, и Telegram видит его одинаково. Сравнивать сырые
    строки бесполезно: пересечение так не находится."""
    raw = (px or "").strip()
    if not raw:
        return ""
    if raw.startswith("tg://"):
        from urllib.parse import parse_qs, urlparse
        q = parse_qs(urlparse(raw).query)
        return f"{(q.get('server') or [''])[0]}:{(q.get('port') or [''])[0]}".lower()
    if "://" in raw:
        from urllib.parse import urlparse
        p = urlparse(raw)
        return f"{p.hostname or ''}:{p.port or ''}".lower()
    body = raw.rsplit("@", 1)[-1]           # user:pass@host:port → host:port
    parts = body.split(":")
    return f"{parts[0]}:{parts[1]}".lower() if len(parts) >= 2 else body.lower()


@app.get("/api/proxy/conflicts")
def proxy_conflicts() -> JSONResponse:
    """Кто с кем делит выход в интернет и кто сидит без прокси.

    Это главная причина потери аккаунтов: одна сессия, увиденная с двух IP, жжётся
    Telegram навсегда (AuthKeyDuplicatedError — так уже потеряны три аккаунта). Два
    аккаунта на одном адресе опасны вдвойне: при переключении прокси в пуле один из
    них внезапно меняет IP на живой сессии, и это выглядит как угон.
    """
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, label, phone, proxy, status, proxy_alive FROM accounts "
            "WHERE tg_session IS NOT NULL AND tg_session<>'' "
            "AND COALESCE(status,'') NOT IN ('archived','banned') "
            "AND COALESCE(protected,0)=0").fetchall()
    groups: dict = {}
    no_proxy = []
    for r in rows:
        key = _proxy_key(r["proxy"])
        who = {"id": r["id"], "label": r["label"], "phone": r["phone"],
               "status": r["status"], "proxy_alive": r["proxy_alive"]}
        if not key:
            no_proxy.append(who)
            continue
        groups.setdefault(key, []).append(who)
    shared = [{"address": k, "accounts": v} for k, v in groups.items() if len(v) > 1]
    shared.sort(key=lambda g: -len(g["accounts"]))
    return JSONResponse({
        "shared": shared,
        "shared_accounts": sum(len(g["accounts"]) for g in shared),
        "no_proxy": no_proxy,
        "total": len(rows),
        "clean": len(rows) - len(no_proxy) - sum(len(g["accounts"]) for g in shared),
    })


@app.get("/api/accounts/twofa")
def accounts_twofa_status() -> JSONResponse:
    """У кого стоит облачный пароль, а кого ещё могут увести.

    У купленного аккаунта НОМЕР остаётся у продавца: он в любой момент входит по
    SMS и завершает наши сеансы. Так уже потеряли два лота целиком. 2FA не броня,
    но без неё увод занимает минуту, а с ней — неделю ожидания сброса и заметный
    след (см. channels/twofa)."""
    database.init_db()
    with database.get_conn() as conn:
        # колонка называется tg_2fa (см. channels/twofa._targets) — в ней лежит НАШ
        # пароль; пусто = аккаунт может увести владелец номера
        rows = conn.execute(
            "SELECT id, label, phone, tg_2fa, status, session_alive, tg_session, protected "
            "FROM accounts WHERE COALESCE(status,'') NOT IN ('archived','banned') "
            "AND COALESCE(protected,0)=0").fetchall()
    protected, unprotected = [], []
    for r in rows:
        d = {"id": r["id"], "label": r["label"], "phone": r["phone"], "status": r["status"]}
        if (r["tg_2fa"] or "").strip():
            protected.append(d)
        elif (r["tg_session"] or "").strip():
            unprotected.append(d)
    return JSONResponse({"protected": len(protected), "unprotected": unprotected,
                         "at_risk": len(unprotected)})


@contextlib.contextmanager
def _listener_released(active: bool = True):
    """Раньше: погасить слушатель ЦЕЛИКОМ на время операции, которая сама подключается к
    Telegram. Теперь каждое подключение само бронирует свой аккаунт (channels.session_lease
    через telegram.build_client), и слушатель отпускает ровно его. Общий тумблер больше
    не трогаем: шесть независимых владельцев одного выключателя и сожгли 23.09.2026 три
    аккаунта (запаска включила слушатель посреди захода рассылки). Оставлен пустым
    контекстом, чтобы не переписывать все места вызова."""
    yield


# Сколько заходов рассылки ДЕРЖАТ слушатель погашенным прямо сейчас.
#
# ЗАЧЕМ СЧЁТЧИК. Каждый заход раньше решал судьбу слушателя в одиночку: «был включён —
# верну». Два запуска подряд (оператор нажал «Тест» второй раз, пока первый ещё шёл)
# ломали это наглухо: второй видел уже выключенный слушатель, запоминал was_on=False и
# в конце ничего не возвращал, а первый, завершившись, включал слушатель ПОД РАБОТАЮЩИМ
# вторым заходом — тот же ключ с двух IP. 11.09.2026 так и вышло: Telegram оборвал
# соединения, посыпалось «Server sent a very new message ... ignoring», входящие от
# оператора не попали в базу вообще (in_cnt=0 у всех тест-контактов), и выглядело это
# как «агент молчит», хотя агент их просто не видел.
#
# Теперь пауза общая: гасит первый вошедший, поднимает последний вышедший.
_SEND_LOCK = threading.Lock()
_SENDS_ACTIVE = 0
_SENDS_WAS_ON = False     # был ли слушатель включён ДО первого захода серии


# Сколько ждать, пока слушатель реально отпустит сессии, прежде чем к ним
# подключится кто-то ещё. Раньше тут стоял слепой sleep(7), и это сожгло 13
# аккаунтов 18.09.2026: тумблер слушатель проверяет раз в POLL_SEC(=5), а потом
# ПОСЛЕДОВАТЕЛЬНО отключает всех клиентов — на 75 аккаунтах это десятки секунд.
# Рассылка стартовала на 3-й секунде, когда половина сессий ещё висела в эфире,
# и Telegram жёг ключ как «один аккаунт с двух IP» (AuthKeyDuplicatedError).
# Поэтому ждём не «столько-то секунд», а ПОДТВЕРЖДЕНИЯ, что клиентов не осталось.
LISTENER_DRAIN_MAX = 90      # потолок ожидания, сек
LISTENER_DRAIN_TAIL = 3      # запас после того, как список опустел


def _wait_listener_drained(timeout: int = LISTENER_DRAIN_MAX) -> bool:
    """Дождаться, пока слушатель отпустит ВСЕ сессии. True — отпустил.

    Смотрим на listener.STATUS["accounts"]: он очищается в _disconnect_all()
    сразу после того, как все клиенты реально отключены. Это надёжнее любой
    фиксированной паузы — на 5 аккаунтах ждать секунды, на 75 почти минуту.
    """
    import time as _t
    try:
        from channels import listener
    except Exception:  # noqa: BLE001 — нет модуля: ведём себя как раньше
        _t.sleep(7)
        return False
    deadline = _t.time() + timeout
    while _t.time() < deadline:
        try:
            left = len(listener.STATUS.get("accounts") or {})
            clients = len(getattr(listener, "CLIENTS", {}) or {})
        except Exception:  # noqa: BLE001
            left = clients = 0
        if left == 0 and clients == 0:
            # Telegram закрывает соединение не мгновенно — небольшой хвост.
            _t.sleep(LISTENER_DRAIN_TAIL)
            return True
        _t.sleep(1)
    print(f"[listener] за {timeout}с слушатель не отпустил сессии — "
          f"заход НЕ начинаю, иначе сожгу ключи")
    return False


def _listener_hold() -> bool:
    """Больше не гасит слушатель: сессии бронирует сам campaign_send (session_lease)."""
    return False


def _listener_release(tag: str = "") -> None:
    """Пара к _listener_hold — оставлена для мест вызова, ничего не делает."""
    return None


def _spawn_campaign_send(cid: int, limit: int, test: bool = False,
                         test_account: int | None = None,
                         test_contacts: list[int] | None = None) -> None:
    """Запустить заход рассылки, ОТПУСТИВ слушатель на время его работы.

    ЗАЧЕМ. campaign_send поднимает свои Telethon-клиенты по сессиям аккаунтов, а
    слушатель в этот момент держит те же сессии подключёнными. Telegram видит один
    ключ с двух IP и жжёт его НАВСЕГДА (AuthKeyDuplicatedError) — купленный аккаунт
    после этого мёртв, номер остался у продавца. 28.08.2026 за один автозаход так
    сгорело 5 аккаунтов, в парке набралось 10 слетевших сессий.

    Обычный _listener_released тут не годится: это контекстный менеджер, а Popen
    возвращается сразу — слушатель поднялся бы через секунду, пока рассылка ещё идёт.
    Поэтому гасим слушатель, ждём отключения клиентов и поднимаем его в отдельном
    потоке, когда процесс РЕАЛЬНО завершился.

    Метку listener_paused_by_op_ts ставим ту же, что и _listener_released: если
    процесс убьют вместе с пультом, сторож (_listener_watchdog) поднимет слушатель
    сам — глухой система не останется.
    """
    import subprocess
    import sys
    import threading
    import time as _t

    import os
    args = [sys.executable, "-m", "channels.campaign_send", str(cid), "--limit", str(limit)]
    if test:
        args.append("--test")
        # Выбор оператора в диалоге теста: конкретный отправитель и конкретные свои
        # номера. Пусто — прежнее поведение (команда кампании / все тест-номера).
        if test_account:
            args += ["--test-account", str(int(test_account))]
        if test_contacts:
            args += ["--test-contacts", ",".join(str(int(i)) for i in test_contacts)]
    # Без PYTHONIOENCODING дочерний процесс падает на первом же эмодзи в print()
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"

    with database.get_conn() as conn:
        ch = conn.execute("SELECT channel FROM campaigns WHERE id=?", (cid,)).fetchone()
    if ch and "telegram" not in (ch["channel"] or ""):
        # Только WhatsApp: заход лишь ставит строки в очередь wa_outbox, Telegram-
        # сессии не поднимает — слушатель гасить незачем.
        subprocess.Popen(args, cwd=str(BASE_DIR.parent), env=env)
        return
    was_on = _listener_hold()
    if was_on and not _wait_listener_drained():
        # Слушатель не подтвердил, что отпустил сессии. Раньше мы всё равно шли
        # подключаться — и жгли ключи. Лучше пропустить заход: он повторится по
        # расписанию через 15 минут, а сожжённый аккаунт не восстановить.
        _listener_release(f"campaign #{cid}")
        with database.get_conn() as conn:
            database.add_event(
                conn, "info", "⚠️ Заход отменён: слушатель не отпустил сессии",
                "Слушатель не успел отключить аккаунты за отведённое время. Заход "
                "пропущен намеренно: подключаться к сессии, которая ещё в эфире, "
                "значит сжечь её навсегда (AuthKeyDuplicatedError). Повтор — по "
                "расписанию.", level="warn", campaign_id=cid)
        return

    proc = subprocess.Popen(args, cwd=str(BASE_DIR.parent), env=env)

    def _restore() -> None:
        try:
            proc.wait(timeout=3600)
        except Exception:  # noqa: BLE001 — заход завис: слушатель важнее, поднимаем
            pass
        _listener_release(f"campaign #{cid}")

    threading.Thread(target=_restore, daemon=True).start()


def _spawn_campaign_send_chain(cid: int, limit: int, acc_ids: list[int],
                               test_ids: list[int]) -> None:
    """Тест с НЕСКОЛЬКИХ отправителей: заходы идут строго по очереди, в одном потоке.

    Распределение 1:1 (round-robin): каждый тест-номер достаётся РОВНО ОДНОМУ
    отправителю, номера делятся между выбранными аккаунтами по кругу. При 3
    отправителях и 3 номерах — 3 сообщения всего, не 9. Если отправителей больше,
    чем номеров, часть отправителей в этом тесте просто не участвует.

    ЗАЧЕМ ОЧЕРЕДЬ. Разом их запускать нельзя по двум причинам, и обе кончаются тем,
    что оператор получает одно письмо вместо трёх и решает, что «тест опять не
    работает»:
      1) на кампанию стоит файловый лок (campaign_send._CampaignLock) — второй
         процесс просто выходит с «заход уже идёт»;
      2) контакт захватывается атомарно ('new'→'messaged'), и даже без лока первый
         же заход забрал бы все тест-номера себе.
    Поэтому ждём завершения каждого процесса перед следующим. Чистим ровно те id,
    что выбрал оператор (is_test=1) — боевой базы это не касается физически.

    Слушатель гасим ОДИН раз на всю серию, а не на каждый заход: каждое включение
    ждёт 7 секунд, и на пяти отправителях это полминуты пустого простоя, в течение
    которого входящие никто не ловит.
    """
    import os
    import subprocess
    import sys
    import threading
    import time as _t

    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"

    # Round-robin: делим номера между отправителями по кругу, каждый номер — одному.
    buckets: list[list[int]] = [[] for _ in acc_ids]
    for i, contact_id in enumerate(test_ids):
        buckets[i % len(acc_ids)].append(contact_id)

    was_on = _listener_hold()

    def _chain() -> None:
        if was_on:
            _t.sleep(7)      # дать слушателю отключить клиентов (POLL_SEC=5 + запас)
        try:
            for acc_id, own_ids in zip(acc_ids, buckets):
                if not own_ids:
                    continue
                args = [sys.executable, "-m", "channels.campaign_send", str(cid),
                        "--limit", str(limit), "--test",
                        "--test-account", str(int(acc_id)),
                        "--test-contacts", ",".join(str(int(i)) for i in own_ids)]
                proc = subprocess.Popen(args, cwd=str(BASE_DIR.parent), env=env)
                try:
                    proc.wait(timeout=1800)
                except Exception:  # noqa: BLE001 — завис: не держим остальную серию
                    print(f"[campaign #{cid}] заход отправителя #{acc_id} завис — иду дальше")
        finally:
            # Слушатель возвращаем в любом случае: глухой системой платим за тест.
            _listener_release(f"campaign #{cid} (серия)")

    threading.Thread(target=_chain, daemon=True).start()


@app.get("/api/accounts/lifecycle")
def accounts_lifecycle(days: int | None = None) -> JSONResponse:
    """Аналитика жизненного цикла: сколько закуплено/когда, сколько прожили,
    от чего умерли (авто-категория по session_reason), свод по причинам и по
    закупкам. Read-only срез по БД — в Telegram не ходит, дёргать можно как
    угодно часто (см. channels/lifecycle_report.py)."""
    from channels.lifecycle_report import build
    try:
        data = build(days)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    return JSONResponse(data)


# --------------------------- Активность команды (отчёт) --------------------------- #
# Вид действия → подпись и группа графика. Порядок здесь = порядок колонок в пульте.
# Источники разные (см. _ACTIVITY_SQL), но в отчёт они приходят одним списком
# «день · аккаунт · вид · сколько» — пульт сам режет его фильтрами без запросов.
_ACTIVITY_KINDS = [
    ("join_channel", "Вступил в каналы", "join"),
    ("join_chat", "Вступил в группы", "join"),
    ("research", "Исследовал группы", "presence"),
    ("online", "Заходы в онлайн", "presence"),
    ("online_sec", "Время в сети, сек", "presence"),   # только в отчёте по аккаунтам (all=1)
    ("read", "Прочитал чатов", "presence"),
    ("react", "Реакции в ленте", "react"),
    ("boost_react", "Реакции в своих каналах", "react"),
    ("story_view", "Сторис просмотрено", "story"),
    ("story_like", "Сторис лайкнуто", "story"),
    ("contact_add", "Записал в книжку", "story"),
    ("boost_comment", "Комментарии в каналах", "talk"),
    ("msg_group", "Сообщения в группах", "talk"),
    ("msg_own", "Переписка между своими", "talk"),
    ("knock", "Тихий стук в базу", "talk"),
    ("msg_out", "Сообщения людям", "talk"),
    ("msg_in", "Ответы от людей", "talk"),
    ("my_story_views", "Просмотры своих сторис", "story"),
    ("invite_join", "Вступили в «Прогрессивные» по ссылке", "invite"),
]
_ACTIVITY_GROUPS = [
    ("join", "Вступления"), ("react", "Реакции"), ("story", "Сторис"),
    ("talk", "Сообщения и комментарии"), ("presence", "Онлайн, чтение, исследование"),
    ("invite", "Набор в сообщество"),
]
# Действия прогрева лежат в account_activity; остальное — в своих таблицах, где
# оно и так записано поштучно. Дни считаем по Москве: в ней живёт владелец.
#
# «Свой» собеседник — контакт с номером или ником одного из наших аккаунтов: это
# переписка между своими, а не сообщение человеку. Его ответы ответами не считаем.
_OWN_CONTACTS = """(SELECT id FROM contacts
  WHERE ltrim(phone,'+') IN (SELECT ltrim(phone,'+') FROM accounts WHERE COALESCE(phone,'')<>'')
     OR lower(ltrim(username,'@')) IN (SELECT lower(ltrim(username,'@')) FROM accounts WHERE COALESCE(username,'')<>''))"""
_ACTIVITY_SQL = f"""
SELECT date(ts,'+3 hours') d, account_id, kind, n FROM account_activity WHERE ts >= :t0
UNION ALL
SELECT date(done_at,'+3 hours'), account_id, 'boost_'||kind, 1 FROM boost_actions
 WHERE status='done' AND done_at >= :t0
UNION ALL
SELECT date(ts,'+3 hours'), account_id,
       CASE WHEN direction<>'out' THEN 'msg_in' WHEN contact_id IN {_OWN_CONTACTS} THEN 'msg_own' ELSE 'msg_out' END, 1
  FROM messages WHERE account_id IS NOT NULL AND ts >= :t0
   AND (direction='out' OR contact_id IS NULL OR contact_id NOT IN {_OWN_CONTACTS})
UNION ALL
SELECT date(first_seen_at,'+3 hours'), account_id, 'contact_add', 1 FROM account_story_contacts
 WHERE last_action='contact_added' AND first_seen_at >= :t0
UNION ALL
SELECT date(joined_at,'+3 hours'), account_id, 'join_chat', 1 FROM account_chats WHERE joined_at >= :t0
UNION ALL
SELECT date(COALESCE(finished_at,created_at),'+3 hours'), account_id, 'research', 1 FROM chat_research_runs
 WHERE account_id IS NOT NULL AND status IN ('done','unavailable') AND COALESCE(finished_at,created_at) >= :t0
"""


def _activity_window(days: int) -> tuple[str, str, str]:
    """(t0 для SQL, первый день прошлого периода, первый день текущего) — даты МСК."""
    today = (_dtmod.datetime.utcnow() + _dtmod.timedelta(hours=3)).date()
    start = today - _dtmod.timedelta(days=days - 1)
    prev = start - _dtmod.timedelta(days=days)
    return str(prev - _dtmod.timedelta(days=1)), str(prev), str(start)


@app.get("/api/activity/report")
def activity_report(days: int = 7, all: int = 0) -> JSONResponse:  # noqa: A002
    """Сводка действий команды: по дням, аккаунтам и видам действий за период и
    такой же период до него (для сравнения «стало больше/меньше»). Read-only.

    all=1 — для окна «Отчёт по активности» в «Аккаунтах»: вместе с мёртвыми без
    действий (по купленной партии видно, кто сгорел) и со временем в сети."""
    days = max(1, min(int(days or 7), 90))
    t0, prev, start = _activity_window(days)
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            f"SELECT d, account_id, kind, SUM(n) n FROM ({_ACTIVITY_SQL}) "
            "WHERE d >= :d0 AND account_id IS NOT NULL GROUP BY d, account_id, kind ORDER BY d",
            {"t0": t0, "d0": prev}).fetchall()
        if not all:
            rows = [r for r in rows if r["kind"] != "online_sec"]
        active_ids = {r["account_id"] for r in rows}
        accs = conn.execute(
            "SELECT id, label, tg_name, phone, username, status, spam_status, "
            "COALESCE(acc_role,'') acc_role, COALESCE(protected,0) protected, warm_stage, "
            "session_state, session_alive, proxy_alive, country, frozen_at, appeal_at, appeal_status, appeal_link, "
            "CASE WHEN COALESCE(tg_2fa,'')<>'' THEN 1 ELSE 0 END has_2fa, "
            "CAST(julianday('now') - julianday(COALESCE(bought_at, created_at)) AS INTEGER) days_alive, "
            "date(COALESCE(bought_at, created_at)) bought_on, session_reason, lot_url, seller_url, seller_name, "
            "CASE WHEN bought_at IS NOT NULL THEN 1 ELSE 0 END bought "
            "FROM accounts ORDER BY id").fetchall()
        last = {r["a"]: r["ts"] for r in conn.execute(
            "SELECT a, MAX(ts) ts FROM ("
            " SELECT account_id a, ts FROM account_activity"
            " UNION ALL SELECT account_id, done_at FROM boost_actions WHERE status='done'"
            " UNION ALL SELECT account_id, ts FROM messages WHERE account_id IS NOT NULL AND direction='out'"
            ") GROUP BY a").fetchall()}
    # Личная ссылка в «Прогрессивные», вступления по ней, друзья в книжке и просмотры
    # своих сторис (channels/invite_links) — снимок, не зависящий от периода.
    try:
        from channels import invite_links
        extra = invite_links.stats_by_account()
    except Exception as e:  # noqa: BLE001 — отчёт важнее этих колонок
        print(f"[activity] invite_links: {e}")
        extra = {}
    accounts = []
    for a in accs:
        d = dict(a)
        if not all and d["status"] == "archived" and d["id"] not in active_ids:
            continue                       # мёртвые без действий в окне только шумят
        d["last_ts"] = last.get(d["id"])
        d.update(extra.get(d["id"], {}))
        accounts.append(d)
    return JSONResponse({
        "days": days, "start": start, "prev_start": prev,
        "kinds": [{"key": k, "label": lb, "group": g} for k, lb, g in _ACTIVITY_KINDS
                  if all or k != "online_sec"],
        "groups": [{"key": k, "label": lb} for k, lb in _ACTIVITY_GROUPS],
        "accounts": accounts,
        "daily": [[r["d"], r["account_id"], r["kind"], r["n"]] for r in rows],
    })


@app.get("/api/activity/feed")
def activity_feed(ids: str = "", days: int = 7, kind: str = "", limit: int = 200) -> JSONResponse:
    """Лента действий с текстами: что именно сделал аккаунт (канал, комментарий,
    сообщение, группа). ids — через запятую; пусто — вся команда."""
    days = max(1, min(int(days or 7), 90))
    limit = max(1, min(int(limit or 200), 500))
    _, _, start = _activity_window(days)
    id_list = [int(x) for x in ids.split(",") if x.strip().isdigit()][:500]
    where, params = ["d >= ?"], [start]
    if id_list:
        where.append(f"account_id IN ({','.join('?' * len(id_list))})")
        params += id_list
    if kind:
        where.append("kind = ?")
        params.append(kind)
    sql = f"""SELECT * FROM (
      SELECT ts, date(ts,'+3 hours') d, account_id, kind, n, detail FROM account_activity WHERE kind<>'online_sec'
      UNION ALL
      SELECT done_at, date(done_at,'+3 hours'), account_id, 'boost_'||kind, 1,
             '@'||channel||' · '||COALESCE(payload,'') FROM boost_actions WHERE status='done'
      UNION ALL
      SELECT m.ts, date(m.ts,'+3 hours'), m.account_id,
             CASE WHEN m.direction<>'out' THEN 'msg_in'
                  WHEN m.contact_id IN {_OWN_CONTACTS} THEN 'msg_own' ELSE 'msg_out' END, 1,
             COALESCE(c.name, c.username, '') || ' · ' || substr(m.text, 1, 160)
        FROM messages m LEFT JOIN contacts c ON c.id = m.contact_id WHERE m.account_id IS NOT NULL
         AND (m.direction='out' OR m.contact_id IS NULL OR m.contact_id NOT IN {_OWN_CONTACTS})
      UNION ALL
      SELECT first_seen_at, date(first_seen_at,'+3 hours'), account_id, 'contact_add', 1, COALESCE(name, username)
        FROM account_story_contacts WHERE last_action='contact_added'
      UNION ALL
      SELECT ac.joined_at, date(ac.joined_at,'+3 hours'), ac.account_id, 'join_chat', 1,
             COALESCE(ch.title, ch.username, '#'||ac.chat_id)
        FROM account_chats ac LEFT JOIN chats ch ON ch.id = ac.chat_id
      UNION ALL
      SELECT COALESCE(r.finished_at, r.created_at), date(COALESCE(r.finished_at, r.created_at),'+3 hours'),
             r.account_id, 'research', 1, COALESCE(ch.title, ch.username, '#'||r.chat_id) || ' · ' || r.status
        FROM chat_research_runs r LEFT JOIN chats ch ON ch.id = r.chat_id
       WHERE r.account_id IS NOT NULL AND r.status IN ('done','unavailable')
    ) WHERE {' AND '.join(where)} ORDER BY ts DESC LIMIT ?"""
    params.append(limit)
    database.init_db()
    with database.get_conn() as conn:
        items = [dict(r) for r in conn.execute(sql, params).fetchall()]
    return JSONResponse({"items": items})


@app.get("/api/accounts/spare")
def accounts_spare_status() -> JSONResponse:
    """Сколько аккаунтов застраховано запасной сессией, а сколько ходит без страховки."""
    database.init_db()
    with database.get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) total, "
            "SUM(CASE WHEN tg_session_spare IS NOT NULL AND tg_session_spare<>'' THEN 1 ELSE 0 END) with_spare, "
            "SUM(CASE WHEN COALESCE(tg_session_spare2,'')<>'' THEN 1 ELSE 0 END) with_two "
            "FROM accounts WHERE session_alive=1 AND COALESCE(protected,0)=0 "
            "AND tg_session IS NOT NULL AND tg_session<>''").fetchone()
        dead_with_spare = conn.execute(
            "SELECT id, label FROM accounts WHERE COALESCE(session_alive,1)=0 "
            "AND tg_session_spare IS NOT NULL AND tg_session_spare<>''").fetchall()
    total = row["total"] or 0
    with_spare = row["with_spare"] or 0
    with database.get_conn() as conn:
        auto = database.get_setting(conn, "protect_auto", "off") == "on"
        last_run = database.get_setting(conn, "protect_last_run", None)
    return JSONResponse({
        "total": total, "with_spare": with_spare, "without_spare": total - with_spare,
        "with_two": row["with_two"] or 0,
        # мёртвые, которые можно поднять прямо сейчас — это деньги, лежащие на полу
        "recoverable": [dict(r) for r in dead_with_spare],
        "auto": auto, "last_run": last_run,
    })


@app.post("/api/accounts/protect_auto")
def accounts_protect_auto(payload: dict = Body(default={})) -> JSONResponse:
    """Тумблер автозащиты: сам догоняет новые аккаунты 2FA и запасной сессией.

    Денег не тратит — смена номера (hero-sms) в авторежим не входит, только бесплатные
    слои. Выключать имеет смысл разве что на время разбора инцидента."""
    with database.get_conn() as conn:
        if "auto" in payload:
            database.set_setting(conn, "protect_auto", "on" if payload.get("auto") else "off")
        if payload.get("interval_min"):
            database.set_setting(conn, "protect_interval_min",
                                 str(max(10, int(payload["interval_min"]))))
        return JSONResponse({
            "ok": True,
            "auto": database.get_setting(conn, "protect_auto", "off") == "on",
            "interval_min": int(database.get_setting(conn, "protect_interval_min", "60")),
            "last_run": database.get_setting(conn, "protect_last_run", None),
        })


@app.post("/api/accounts/spare")
def accounts_spare_mint(payload: dict = Body(default={})) -> JSONResponse:
    """Выпустить запасную (холодную) сессию: вторую независимую авторизацию Telegram.

    Не копия основной сессии — у копии тот же ключ, и поднятая параллельно она аккаунт
    сжигает, а не страхует (см. шапку channels/session_spare.py). kick_others=true
    дополнительно сбрасывает чужие сессии (выкидывает продавца) — строго ДО выпуска
    запаски, иначе сброс снёс бы и её."""
    ids = [int(i) for i in (payload.get("ids") or [])]
    dry = bool(payload.get("dry"))
    args = ["channels.session_spare"]
    if ids:
        args += ["--ids", ",".join(str(i) for i in ids)]
    if dry:
        args.append("--dry")
    if payload.get("kick_others"):
        args.append("--kick-others")

    with _listener_released(active=not dry):
        res = _run_capture(args, timeout=900)

    data = _last_json(res.get("output"))
    if data is None:
        tail = (res.get("output") or "").strip()[-400:]
        return JSONResponse({"ok": False, "error": "не отчитался. Лог: " + (tail or "(пусто)")})
    data["log"] = (res.get("output") or "").splitlines()[-20:]
    return JSONResponse(data)


@app.post("/api/account/{acc_id}/spare_promote")
def account_spare_promote(acc_id: int) -> JSONResponse:
    """Основная сессия мертва → поднять запаску как основную. Запаска при этом
    расходуется — сразу следом, пока ещё в одном _listener_released() окне,
    выпускаем новую. Без этого аккаунт час (до автозащиты) висел бы вообще
    без страховки: второй обрыв в это окно снова стоил бы номера."""
    with _listener_released():
        res = _run_capture(["channels.session_spare", "--promote", str(acc_id)], timeout=300)
        data = _last_json(res.get("output"))
        if data is None:
            tail = (res.get("output") or "").strip()[-400:]
            return JSONResponse({"ok": False, "error": "не отчитался. Лог: " + (tail or "(пусто)")})
        if data.get("ok"):
            res2 = _run_capture(["channels.session_spare", "--ids", str(acc_id)], timeout=300)
            data["new_spare"] = _last_json(res2.get("output"))
    return JSONResponse(data)


SPARE_PROMOTE_STALE_MIN = 15   # снимок прогресса старше — прогон умер вместе с процессом


def _spare_progress_write(state: dict) -> None:
    """Прогресс массового подъёма — в settings, как chatscan_progress."""
    try:
        state = dict(state, ts=_t.time())   # по ней ловим прогон, убитый рестартом пульта
        with database.get_conn() as conn:
            database.set_setting(conn, "spare_promote_progress", json.dumps(state, ensure_ascii=False))
    except Exception as e:  # noqa: BLE001
        print(f"[spare] не смог записать прогресс: {e}")


def _spare_progress_read() -> dict:
    """Снимок прогресса. Прогон, чей снимок не обновлялся дольше
    SPARE_PROMOTE_STALE_MIN, считаем мёртвым: воркер — daemon-поток, и рестарт пульта
    убивает его молча, не дав отработать finally. Иначе running=True залипает навсегда
    и кнопка вечно отвечает «подъём уже идёт», то есть восстановление аккаунтов
    оказывается заблокировано без единого способа разблокировать из интерфейса."""
    with database.get_conn() as conn:
        raw = database.get_setting(conn, "spare_promote_progress", None)
    if not raw:
        return {"running": False}
    try:
        st = json.loads(raw)
    except ValueError:
        return {"running": False}
    if st.get("running") and (_t.time() - float(st.get("ts") or 0)) > SPARE_PROMOTE_STALE_MIN * 60:
        st = dict(st, running=False, stale=True)
    return st


@app.get("/api/accounts/spare_promote_progress")
def accounts_spare_promote_progress() -> JSONResponse:
    """Прогресс массового подъёма запасок для пульта."""
    return JSONResponse(_spare_progress_read())


@app.post("/api/accounts/spare_promote")
def accounts_spare_promote(payload: dict = Body(default={})) -> JSONResponse:
    """Поднять запаски пачкой: мёртвая основная → запаска становится основной.

    ЗАЧЕМ ОТДЕЛЬНЫМ РОУТОМ, а не циклом в браузере. Каждый подъём гасит слушатель на
    7с и поднимает обратно; одиннадцать нажатий подряд — одиннадцать таких качелей, и
    в каждую щель между ними слушатель успевает схватить сессии, которые следующий
    промоут тут же дёрнет вторым подключением. Это ровно тот сценарий, которым жгут
    аккаунты (см. _listener_released). Здесь окно ОДНО на весь прогон.

    Аккаунты идут СТРОГО последовательно и с паузой: параллельный вход пачкой с одного
    IP Telegram читает как захват серии аккаунтов. Работа уходит в фоновый поток —
    11 аккаунтов × (промоут + выпуск новой запаски) не укладываются в HTTP-таймаут.
    """
    import threading

    ids = [int(i) for i in (payload.get("ids") or [])]
    if not ids:
        # Пусто = все, кого реально можно поднять: мёртвая сессия + живая запаска.
        with database.get_conn() as conn:
            ids = [r["id"] for r in conn.execute(
                "SELECT id FROM accounts WHERE COALESCE(session_alive,1)=0 "
                "AND tg_session_spare IS NOT NULL AND tg_session_spare<>''").fetchall()]
    if not ids:
        return JSONResponse({"ok": False, "error": "некого поднимать: нет мёртвых аккаунтов с запаской"})

    if _spare_progress_read().get("running"):
        return JSONResponse({"ok": False, "error": "подъём уже идёт — дождись окончания"})

    _spare_progress_write({"running": True, "total": len(ids), "done": 0, "results": []})

    def _worker() -> None:
        results: list[dict] = []
        try:
            # ОДНО окно на весь прогон: слушатель гаснет один раз, а не 11.
            with _listener_released():
                for n, aid in enumerate(ids, 1):
                    with database.get_conn() as conn:
                        row = conn.execute("SELECT label FROM accounts WHERE id=?", (aid,)).fetchone()
                        # ПРОДЛЕВАЕМ служебную паузу на каждом круге. Сторож
                        # (_listener_watchdog) поднимает слушатель, если метка висит
                        # дольше LISTENER_STUCK_MIN=20 мин — а прогон на десяток
                        # аккаунтов идёт дольше. Без этого сторож посреди прогона
                        # включил бы слушатель, тот схватил бы сессии, и следующий
                        # промоут открыл бы по ним ВТОРОЕ подключение: ровно тот
                        # AuthKeyDuplicatedError, ради которого окно и держится.
                        database.set_setting(conn, "listener_paused_by_op_ts", str(_t.time()))
                    label = (row["label"] if row else None) or f"#{aid}"

                    res = _run_capture(["channels.session_spare", "--promote", str(aid)], timeout=300)
                    data = _last_json(res.get("output")) or {
                        "ok": False, "msg": "не отчитался: " + (res.get("output") or "")[-200:]}
                    item = {"id": aid, "label": label,
                            "ok": bool(data.get("ok")), "msg": data.get("msg") or ""}

                    if item["ok"]:
                        # Запаска израсходована — сразу выпускаем новую, пока окно ещё
                        # открыто и аккаунт жив. Иначе висел бы без страховки до автозащиты.
                        res2 = _run_capture(["channels.session_spare", "--ids", str(aid)], timeout=300)
                        d2 = _last_json(res2.get("output")) or {}
                        item["new_spare"] = bool(d2.get("minted"))

                    results.append(item)
                    _spare_progress_write({"running": True, "total": len(ids),
                                           "done": n, "current": label, "results": results})
                    if n < len(ids):
                        _t.sleep(20)   # серия входов с одного IP подряд читается как захват
        except Exception as e:  # noqa: BLE001
            results.append({"id": 0, "label": "—", "ok": False, "msg": f"прогон упал: {e}"})
        finally:
            ok_n = sum(1 for r in results if r.get("ok"))
            _spare_progress_write({"running": False, "total": len(ids), "done": len(results),
                                   "restored": ok_n, "results": results})
            try:
                with database.get_conn() as conn:
                    database.add_event(
                        conn, "account_protected",
                        f"♻️ Массовый подъём запасок: восстановлено {ok_n} из {len(ids)}",
                        "; ".join(f"{r['label']}: {'✅' if r.get('ok') else '✗ ' + str(r.get('msg'))}"
                                  for r in results)[:900],
                        level="good" if ok_n else "warn")
            except Exception as e:  # noqa: BLE001
                print(f"[spare] не смог записать событие: {e}")

    threading.Thread(target=_worker, daemon=True).start()
    return JSONResponse({"ok": True, "started": len(ids), "ids": ids})


@app.post("/api/accounts/twofa")
def accounts_twofa_set(payload: dict = Body(default={})) -> JSONResponse:
    """Поставить облачный пароль. Пароль генерится и пишется в БД ДО установки —
    иначе при сбое между «поставили в Telegram» и «записали себе» аккаунт запирается
    навсегда. ids пустой = все живые боевые без 2FA.

    На живом прогоне поймали AuthKeyDuplicatedError сразу на трёх аккаунтах — все
    получили 2FA в ЭТУ ЖЕ секунду. Причина: этот эндпоинт открывает НОВОЕ подключение
    к Telegram, а слушатель (фоновый поток пульта) в это время уже держит СВОЁ
    подключение к тем же сессиям. Два одновременных подключения по одному ключу —
    ровно то, за что Telegram жжёт сессию как угнанную. Поэтому на время установки
    слушатель отпускает аккаунты и подключается заново, когда всё готово."""
    ids = [int(i) for i in (payload.get("ids") or [])]
    dry = bool(payload.get("dry"))
    args = ["channels.twofa"]
    if ids:
        args += ["--ids", ",".join(str(i) for i in ids)]
    if dry:
        args.append("--dry")

    with _listener_released(active=not dry):
        res = _run_capture(args, timeout=900)

    data = _last_json(res.get("output"))
    if data is None:
        tail = (res.get("output") or "").strip()[-400:]
        return JSONResponse({"ok": False, "error": "не отчитался. Лог: " + (tail or "(пусто)")})
    data["log"] = (res.get("output") or "").splitlines()[-20:]
    return JSONResponse(data)


def _import_tdata_zip(blob: bytes, status: str) -> JSONResponse:
    """Завести купленные аккаунты из zip с tdata/.session (выгрузка Lolzteam).

    AXIOM хранит Telethon StringSession, а Desktop отдаёт tdata — поэтому не читаем
    архив здесь, а отдаём его channels.account_check: он офлайн конвертит tdata через
    opentele (UseCurrentSession — родной api, без нового логина), отсеивает по auth_key
    уже заведённые ДО подключения (иначе повторный залив коннектится к живущей сессии
    с чужого IP и жжёт ключ), проверяет живость и живых пишет в accounts.

    Архив кладём во временную папку и удаляем сразу после — tdata это полный доступ
    к аккаунту, на диске он не задерживается.
    """
    import shutil
    import tempfile
    import zipfile
    if status not in ("warming", "active", "paused"):
        status = "warming"
    tmp = Path(tempfile.mkdtemp(prefix="axiom_tdata_"))
    try:
        zpath = tmp / "upload.zip"
        zpath.write_bytes(blob)
        try:
            with zipfile.ZipFile(zpath) as zf:
                # Обход путей: extractall у zipfile (Python 3.6+) нормализует имена —
                # абсолютные пути и `..` срезаются, распаковка не выйдет за пределы tmp.
                zf.extractall(tmp)
        except zipfile.BadZipFile:
            return JSONResponse({"error": "файл не открылся как zip-архив"}, status_code=400)
        zpath.unlink(missing_ok=True)   # сам zip больше не нужен

        res = _run_capture(
            ["channels.account_check", str(tmp), "--save", "--status", status],
            timeout=600,   # 10с/аккаунт + запас: пачка в ~20 штук укладывается
        )
        info = _last_json(res.get("output"))
        if not info:
            # модуль не отдал JSON — вернём сырой вывод, чтобы было видно причину
            return JSONResponse({"error": "не удалось разобрать ответ проверки",
                                 "output": (res.get("output") or "")[-1500:]},
                                status_code=500)
        # приводим к формату, который уже рисует фронтенд (added/skipped/dead)
        return JSONResponse({
            "ok": True,
            "total": info.get("total", 0),
            "added": info.get("added", []),
            "skipped": info.get("skipped", []),
            "dead": info.get("dead", []),
        })
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@app.post("/api/accounts/import_keys")
async def accounts_import_keys(file: UploadFile = File(None), text: str = Form(""),
                               status: str = Form("warming"), lot_url: str = Form(""),
                               seller_url: str = Form("")) -> JSONResponse:
    """Завести аккаунты и сразу запомнить, с какого лота и у какого продавца."""
    from channels import seller_claim
    try:                                     # ссылки проверяем ДО импорта ключей
        lot_url, seller_url = seller_claim.clean_url(lot_url), seller_claim.clean_url(seller_url)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    with database.get_conn() as conn:
        before = conn.execute("SELECT COALESCE(MAX(id),0) FROM accounts").fetchone()[0]
    resp = await _import_keys(file, text, status)
    if lot_url or seller_url:
        phones = [x.get("phone") for x in (json.loads(resp.body).get("added") or [])
                  if isinstance(x, dict) and x.get("phone")]
        with database.get_conn() as conn:
            ids = [x[0] for x in conn.execute(
                "SELECT id FROM accounts WHERE (id>? AND kind='bought') "
                f"OR phone IN ({','.join('?' * len(phones))})", (before, *phones))]
            seller_claim.set_source(conn, ids, lot_url or None, seller_url or None)
    return resp


@app.post("/api/accounts/source")
def accounts_source(body: dict = Body(...)) -> JSONResponse:
    """Лот и продавец у выбранных аккаунтов. Тело: {ids, lot_url?, seller_url?, seller_name?}."""
    from channels import seller_claim
    try:
        with database.get_conn() as conn:
            n = seller_claim.set_source(conn, body.get("ids") or [], body.get("lot_url"),
                                        body.get("seller_url"), body.get("seller_name"))
    except (ValueError, TypeError) as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    return JSONResponse({"ok": True, "updated": n})


@app.get("/api/account/{acc_id}/claim")
def account_claim(acc_id: int) -> JSONResponse:
    """Готовый текст продавцу о замене + ссылки на лот и профиль."""
    from channels import seller_claim
    with database.get_conn() as conn:
        r = seller_claim.claim(conn, acc_id)
    return JSONResponse(r, status_code=200 if r["ok"] else 404)


async def _import_keys(file: UploadFile | None, text: str, status: str) -> JSONResponse:
    """Завести аккаунты из дампа магазина: строки «authkey_hex:dc_id» ИЛИ zip с tdata.

    Раньше это умел только консольный модуль (channels.import_authkeys), то есть
    требовался SSH и ручная заливка файла на сервер. Здесь то же самое, но файлом
    из пульта — и главное, с ПРОВЕРКОЙ ДУБЛЕЙ: один и тот же ключ, заведённый
    дважды, даёт две карточки на один номер, и рассылка пишет с него в два потока.

    Ключ — это полный доступ к аккаунту. Файл нигде не сохраняем: читаем в память,
    заводим и забываем.
    """
    from channels.account_add_fields import build_session, save_to_db, verify
    # Читаем БАЙТЫ один раз: файл может быть либо текстовым дампом ключей (.txt),
    # либо zip-архивом с tdata/.session (выгрузка Lolzteam «TData» / «.session»).
    blob = b""
    if file is not None:
        blob = await file.read()
    fname = (file.filename or "").lower() if file is not None else ""
    is_zip = fname.endswith(".zip") or blob[:4] == b"PK\x03\x04"
    if is_zip:
        return _import_tdata_zip(blob, status)

    raw = blob.decode("utf-8", errors="replace") if blob else ""
    if not raw.strip():
        raw = text or ""
    lines = [l.strip() for l in raw.splitlines() if l.strip()]
    if not lines:
        return JSONResponse({"error": "пустой файл: нужны строки «ключ:dc» или zip с tdata"},
                            status_code=400)

    # Чем сверяем дубли: auth_key внутри уже сохранённых сессий. Сравнивать сами
    # строки сессий нельзя — один ключ даёт разные строки при разных DC-адресах.
    from telethon.sessions import StringSession
    known: dict[str, dict] = {}
    with database.get_conn() as conn:
        for r in conn.execute("SELECT id, label, phone, tg_session FROM accounts "
                              "WHERE tg_session IS NOT NULL AND tg_session<>''").fetchall():
            try:
                ss = StringSession(r["tg_session"])
                if ss.auth_key:
                    known[ss.auth_key.key.hex().lower()] = {
                        "id": r["id"], "label": r["label"], "phone": r["phone"]}
            except Exception:  # noqa: BLE001 — битую сессию просто не учитываем
                continue

    added, skipped, dead = [], [], []
    for i, line in enumerate(lines, 1):
        if ":" not in line:
            dead.append({"line": i, "why": "нет «:dc» в строке"})
            continue
        authkey, _, dc_s = line.rpartition(":")
        authkey = authkey.strip().lower()
        if authkey in known:
            skipped.append({"line": i, "already": known[authkey]})
            continue
        try:
            session_str = build_session(authkey, int(dc_s))
        except Exception as e:  # noqa: BLE001
            dead.append({"line": i, "why": str(e)[:120]})
            continue
        # Каждый ключ — в своей «песочнице»: осечка на одном (нет номера в профиле,
        # конфликт UNIQUE(phone), обрыв связи) не должна ронять весь заход. Раньше
        # такое исключение уходило в 500, браузер получал HTML вместо JSON и писал
        # «Unexpected token 'I', "Internal S"… is not valid JSON» — без единого
        # намёка, на какой строке беда.
        try:
            alive, info = await verify(session_str)
            if not alive:
                dead.append({"line": i, "why": info.get("reason") or "ключ мёртв"})
                continue
            phone = (info.get("phone") or "").strip()
            if not phone:
                # save_to_db собирает номер как «+» + phone: пустой даёт «+», а
                # второй такой же валит UNIQUE(phone) и весь запрос вместе с ним.
                dead.append({"line": i, "why": "аккаунт жив, но номер скрыт в профиле — "
                                               "заведи его через «Добавить аккаунт» вручную"})
                continue
            label = save_to_db(phone, session_str, info, "", "", status)
            known[authkey] = {"label": label, "phone": phone}
            added.append({"line": i, "label": label, "phone": phone,
                          "username": info.get("username")})
        except Exception as e:  # noqa: BLE001
            dead.append({"line": i, "why": f"{type(e).__name__}: {str(e)[:140]}"})
    return JSONResponse({"ok": True, "total": len(lines),
                         "added": added, "skipped": skipped, "dead": dead})


def _label_first_name(label: str) -> str:
    """Имя из ярлыка «Александр504» → «Александр».

    make_label (channels/ru_names.py) клеит имя и хвост номера БЕЗ пробела —
    «{first}{digits}». Прежняя проверка искала цифры отдельным словом через
    split() и на такой ярлык ничего не находила: он один токен. Из-за этого почти
    весь парк (обычный, штатный формат ярлыка) считался «расхождением» — 37 из 38
    записей были ложным срабатыванием, и единственная настоящая проблема тонула
    в шуме."""
    import re
    return re.sub(r"\d+$", "", (label or "").strip()).strip()


@app.get("/api/accounts/identity_check")
def accounts_identity_check() -> JSONResponse:
    """Аккаунты, у которых личность разъехалась: в пульте одно имя, в Telegram другое.

    label — что видит оператор, tg_name — что реально стоит в профиле и по чьему
    полу подобрано фото. Раньше переименование в пульте меняло только label, и
    получалось «Кристина Орлова» в списке, «Никита» в переписке и мужское фото.
    Собеседник видит несоответствие сразу же, а оператор — нет.

    Сравниваем ТОЛЬКО первое имя: label обычно «Имя+цифры», tg_name — «Имя Фамилия»,
    и требовать полного совпадения строк бессмысленно даже в штатном случае.
    """
    database.init_db()
    from channels.ru_names import gender_of
    out = []
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, label, tg_name, username, avatar, phone FROM accounts "
            "WHERE COALESCE(status,'') <> 'archived'").fetchall()
    for r in rows:
        label = (r["label"] or "").strip()
        tg = (r["tg_name"] or "").strip()
        if not label or not tg or label.startswith(("+", "#")):
            continue
        base_label = _label_first_name(label)
        # Сравниваем ПЕРВЫЕ имена с обеих сторон: label — «Имя+цифры» или, если
        # заведён вручную, «Имя Фамилия»; tg_name — всегда «Имя Фамилия». Сверка
        # полных строк ловила ложный мисматч на любом двухсловном ярлыке, где имя
        # с фамилией совпадали дословно (напр. «Василий Аксиоменко» vs «Василий
        # Аксиоменко» — то же самое имя, но не первым словом против целой строки).
        label_first = base_label.split()[0] if base_label.split() else base_label
        # Цифры срезаем с ОБЕИХ сторон. tg_name у нас штатно совпадает с ярлыком
        # («Василий5328» и там, и там — так его ставит переименование), а чистили
        # только label: «Василий» против «Василий5328» давало расхождение на ровном
        # месте, и плашка ругалась на весь парк, где на деле всё сходится.
        base_tg = _label_first_name(tg)
        tg_first = base_tg.split()[0] if base_tg.split() else base_tg
        if not label_first or not tg_first or label_first.lower() == tg_first.lower():
            continue
        g1, g2 = gender_of(label_first), gender_of(tg)
        out.append({
            "id": r["id"], "label": label, "tg_name": tg,
            "username": r["username"], "has_avatar": bool(r["avatar"]),
            "gender_conflict": bool(g1 and g2 and g1 != g2),
            "why": ("пол не совпадает: в пульте и в Telegram разные личности"
                    if (g1 and g2 and g1 != g2) else "имя в пульте и в Telegram разное"),
        })
    out.sort(key=lambda x: (not x["gender_conflict"], x["id"]))
    return JSONResponse({"items": out, "count": len(out),
                         "gender_conflicts": sum(1 for x in out if x["gender_conflict"])})


@app.post("/api/accounts/identity_fix")
def accounts_identity_fix(payload: dict = Body(default={})) -> JSONResponse:
    """Свести имя к одному: source='label' (как в пульте) или 'tg' (как в Telegram).

    Само переименование в Telegram делает «оформить сейчас» (_setup_profile) — тут
    только приводим базу в порядок и, если сменился пол, снимаем старое фото."""
    ids = [int(i) for i in (payload.get("ids") or [])]
    source = payload.get("source") or "label"
    if not ids:
        return JSONResponse({"error": "не выбрано ни одного аккаунта"}, status_code=400)
    from channels.ru_names import gender_of
    fixed = 0
    with database.get_conn() as conn:
        for aid in ids:
            r = conn.execute("SELECT label, tg_name FROM accounts WHERE id=?", (aid,)).fetchone()
            if not r:
                continue
            label = (r["label"] or "").strip()
            tg = (r["tg_name"] or "").strip()
            base_label = _label_first_name(label)
            if source == "tg" and tg:
                conn.execute("UPDATE accounts SET label=? WHERE id=?", (tg, aid))
            elif base_label:
                conn.execute("UPDATE accounts SET tg_name=? WHERE id=?", (base_label, aid))
                if tg and gender_of(base_label) != gender_of(tg):
                    conn.execute("UPDATE accounts SET avatar=NULL WHERE id=?", (aid,))
            else:
                continue
            fixed += 1
    return JSONResponse({"ok": True, "fixed": fixed,
                         "note": "теперь нажми «оформить сейчас» — имя и фото уйдут в Telegram"})


@app.get("/api/deploy/status")
def deploy_status() -> JSONResponse:
    """Что стоит на сервере и на сколько отстали от GitHub."""
    import subprocess
    root = str(BASE_DIR.parent)

    def git(*args, timeout=60):
        try:
            r = subprocess.run(["git", *args], cwd=root, capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=timeout)
            return (r.stdout or "").strip(), (r.stderr or "").strip(), r.returncode
        except Exception as e:  # noqa: BLE001
            return "", str(e)[:200], 1

    branch, _, _ = git("rev-parse", "--abbrev-ref", "HEAD")
    here, _, _ = git("log", "--oneline", "-1")
    git("fetch", "origin", timeout=120)
    behind, _, _ = git("rev-list", "--count", "HEAD..origin/main")
    ahead, _, _ = git("rev-list", "--count", "origin/main..HEAD")
    dirty, _, _ = git("status", "--porcelain")
    pending, _, _ = git("log", "--oneline", "HEAD..origin/main")
    return JSONResponse({
        "branch": branch, "current": here,
        "behind": int(behind or 0), "ahead": int(ahead or 0),
        "dirty": bool(dirty.strip()),
        "dirty_files": [l[3:] for l in dirty.splitlines()[:10]],
        "pending": pending.splitlines()[:15],
    })


@app.post("/api/deploy")
def deploy_run(payload: dict = Body(default={})) -> JSONResponse:
    """Обновить код с GitHub и перезапуститься — кнопкой из пульта.

    Раньше деплой был ручным походом в консоль сервера, и из-за этого работа
    неделями лежала в origin/main, не доезжая до боевого пульта: сервер вообще
    оказался на ветке wip-snapshot, где `git pull` честно отвечал «Already up to
    date» и никого не смущал.

    Перезапуск делаем без sudo: unit объявлен с Restart=on-failure, поэтому выход
    с ненулевым кодом systemd поднимет сам через RestartSec. Выходим ОТЛОЖЕННО,
    отдельным потоком, — иначе ответ не успеет уйти в браузер.
    """
    import os
    import subprocess
    import threading
    import time as _t
    root = str(BASE_DIR.parent)
    log: list[str] = []

    def git(*args, timeout=180) -> bool:
        try:
            r = subprocess.run(["git", *args], cwd=root, capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=timeout)
            out = ((r.stdout or "") + (r.stderr or "")).strip()
            log.append(f"$ git {' '.join(args)}\n{out}")
            return r.returncode == 0
        except Exception as e:  # noqa: BLE001
            log.append(f"$ git {' '.join(args)}\nОШИБКА: {str(e)[:200]}")
            return False

    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=root, capture_output=True,
                           text=True, encoding="utf-8", errors="replace").stdout.strip()
    if dirty and not payload.get("force"):
        return JSONResponse({"ok": False, "needs_confirm": True,
                             "warn": "На сервере есть несохранённые правки — обновление их перезапишет:\n"
                                     + "\n".join(l[3:] for l in dirty.splitlines()[:10])
                                     + "\n\nОбновлять всё равно?"}, status_code=200)

    if not git("fetch", "origin"):
        return JSONResponse({"ok": False, "error": "не достучались до GitHub", "log": log})
    if payload.get("force") and dirty:
        git("checkout", "--", ".")            # чужие правки затираем только по явному согласию
    branch = payload.get("branch") or "main"
    git("checkout", branch)                    # сервер мог сидеть на ветке-снапшоте
    if not git("reset", "--hard", f"origin/{branch}"):
        return JSONResponse({"ok": False, "error": "не удалось обновиться", "log": log})
    now = subprocess.run(["git", "log", "--oneline", "-1"], cwd=root, capture_output=True,
                         text=True, encoding="utf-8", errors="replace").stdout.strip()

    if payload.get("restart", True):
        def _bye():
            _t.sleep(1.5)                      # дать ответу уйти в браузер
            os._exit(1)                        # Restart=on-failure → systemd поднимет
        threading.Thread(target=_bye, daemon=True).start()

    return JSONResponse({"ok": True, "now": now, "log": log,
                         "restarting": bool(payload.get("restart", True))})


@app.get("/api/tgcheck")
def tgcheck_status() -> JSONResponse:
    """Сколько номеров ещё не пробито в Telegram + настройки фонового пробива."""
    database.init_db()
    with database.get_conn() as conn:
        left = conn.execute(
            "SELECT COUNT(*) c FROM contacts WHERE phone IS NOT NULL AND phone<>'' "
            "AND COALESCE(has_tg,'unknown')='unknown'").fetchone()["c"]
        yes = conn.execute("SELECT COUNT(*) c FROM contacts WHERE has_tg='yes'").fetchone()["c"]
        no = conn.execute("SELECT COUNT(*) c FROM contacts WHERE has_tg='no'").fetchone()["c"]
        return JSONResponse({
            "left": left, "found": yes, "absent": no,
            "auto": database.get_setting(conn, "tgcheck_auto", "off") == "on",
            "interval_h": int(database.get_setting(conn, "tgcheck_interval_min", "720")) // 60,
            "per": int(database.get_setting(conn, "tgcheck_per", "25")),
            "last_run": database.get_setting(conn, "tgcheck_last_run", None),
        })


@app.post("/api/tgcheck")
def tgcheck_set(payload: dict = Body(default={})) -> JSONResponse:
    """Включить/настроить фоновый пробив. run=true — прогнать порцию сейчас."""
    with database.get_conn() as conn:
        if "auto" in payload:
            database.set_setting(conn, "tgcheck_auto", "on" if payload.get("auto") else "off")
        if payload.get("interval_h"):
            database.set_setting(conn, "tgcheck_interval_min",
                                 str(max(1, int(payload["interval_h"])) * 60))
        if payload.get("per"):
            database.set_setting(conn, "tgcheck_per", str(max(1, min(int(payload["per"]), 50))))
    if payload.get("run"):
        args = ["channels.phone_resolve", "--per", str(payload.get("per") or 25)]
        if payload.get("tag"):
            args += ["--tag", str(payload["tag"])]
        # recheck — пройти заново и по тем, кому уже поставлен вердикт «нет в Telegram».
        # Нужен, потому что вердикт бывает ложным: Telegram молчит не только когда номера
        # нет, но и когда упёрся в лимит импорта, и когда человек закрыл себя настройкой
        # «кто найдёт меня по номеру». 07.08.2026 целая пачка получила «нет» одной и той
        # же секундой (14:04:11) — при ручной проверке аккаунты у этих людей есть.
        # Без этого флага такие контакты не перепроверятся никогда: _targets берёт только
        # тех, у кого tg_checked_at пустой.
        if payload.get("recheck"):
            args.append("--recheck")
        # Пробив поднимает своё подключение к сессиям — слушателя на это время отпускаем,
        # иначе один ключ виден Telegram с двух адресов и аккаунт сгорает (19.08.2026 так
        # потеряны Александр758 и Василий418). Сам модуль тоже страхуется, но роут не
        # должен на это полагаться: _listener_released — единая точка для всех таких мест.
        with _listener_released():
            res = _run_capture(args, timeout=3600)
        return JSONResponse(_last_json(res.get("output")) or res)
    return JSONResponse({"ok": True})


@app.get("/api/campaign/{cid}/audience")
def campaign_audience(cid: int, limit: int = 1000) -> JSONResponse:
    """Поимённо: кто в рассылке этой кампании, а кто выпал и ПОЧЕМУ.

    Расхождение «выбрал 288 — в очереди 180» до сих пор нельзя было объяснить, не
    залезая в базу: карточка показывала итог, а причины отсева молчали. Здесь по
    каждому контакту с тегом кампании видно, пойдёт он или нет и что мешает —
    и тут же снимается галочка с ненужных (пауза именно в этой кампании,
    глобальный статус контакта не трогаем)."""
    database.init_db()
    with database.get_conn() as conn:
        camp = conn.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
        if not camp:
            return JSONResponse({"error": "кампания не найдена"}, status_code=404)
        camp = dict(camp)
        tag = (camp.get("audience_tag") or "").strip()
        where = "(outreach_campaign_id IS NULL OR outreach_campaign_id=?)"
        params: list = [cid]
        if tag:
            where += " AND tags LIKE ?"
            params.append(f"%{tag}%")
        rows = conn.execute(
            f"SELECT id, COALESCE(person_name, name) AS who, username, phone, status, "
            f"has_tg, has_wa, tg_checked_at, checked_at, tags, agency, city, source, "
            # Лид виден прямо в списке рассылки: кто ответил и кто уже горячий. Раньше
            # эти люди ничем не отличались от неотвеченных — оператор искал их в
            # «Диалогах» отдельно, хотя решение «кому писать дальше» принимается здесь.
            f"lead_since, hot_since, owner_contacted_at, outreach_account_id, outreach_channel, tg_user_id, "
            # is_test нужен, чтобы «Аудитория» считалась по той же базе, что и шаги
            # воронки: они тестовые исключают, а total раньше считал всех подряд.
            f"COALESCE(is_test,0) AS is_test "
            f"FROM contacts WHERE {where} "
            # Те, КОМУ УЖЕ ПИСАЛИ, идут первыми — иначе их не видно вовсе.
            #
            # Раньше сортировка была (status='new') DESC: сначала неотправленные. При
            # тысяче контактов в выборке и лимите в 1000 это выталкивало всех, кому
            # письмо ушло, за границу выдачи — и список показывал «отправлено 0,
            # прочитано 0, ответили 0» при реально отправленных письмах и живых
            # ответах. Результат кампании был не просто не виден, а показан нулём,
            # что читается как «рассылка не работает».
            #
            # Ставим вперёд тех, по кому есть что показать (отправлено/ответ/лид):
            # очередь и так понятна по счётчику «N из M пойдут в рассылку», а вот
            # результат нужно видеть поимённо.
            f"ORDER BY (id IN (SELECT contact_id FROM campaign_contacts WHERE campaign_id=?)) DESC, "
            f"(lead_since IS NOT NULL) DESC, (status='new') DESC, id LIMIT ?",
            (*params, cid, max(1, min(limit, 5000)))
        ).fetchall()
        paused = {r["contact_id"] for r in conn.execute(
            "SELECT contact_id FROM campaign_paused_contacts WHERE campaign_id=?", (cid,)).fetchall()}
        # Не просто «написали ли», а когда и с какого аккаунта: это весь смысл
        # отдельной вкладки «Прогресс», и здесь ему место — решение «кому писать
        # дальше» принимается в этом же списке.
        sent_rows = {r["contact_id"]: r for r in conn.execute(
            "SELECT cc.contact_id, cc.sent_at, cc.knock_at, COALESCE(a.label, a.phone, '') AS account "
            "FROM campaign_contacts cc LEFT JOIN accounts a ON a.id=cc.account_id "
            "WHERE cc.campaign_id=?", (cid,)).fetchall()}
        sent = set(sent_rows)
        # С какого номера пойдёт закреплённый знакомый (contacts.outreach_account_id).
        pin_labels = {r["id"]: r["label"] for r in conn.execute(
            "SELECT id, COALESCE(label, phone, '#' || id) AS label FROM accounts "
            "WHERE id IN (SELECT DISTINCT outreach_account_id FROM contacts "
            "WHERE outreach_campaign_id=? AND outreach_account_id IS NOT NULL)", (cid,)).fetchall()}
        # ОТВЕТИЛ ЛИ ЧЕЛОВЕК. Без этого список показывал только «ушло/не ушло»: видно,
        # что рассылка работает, но не видно, есть ли с неё хоть какой-то отклик —
        # а это и есть единственный смысл кампании. Берём входящие из messages
        # (direction='in') — тот же источник, по которому считается «Не ответил» в
        # дожиме, поэтому цифры в списке и в ленте сходятся.
        replied_rows = {r["contact_id"]: r for r in conn.execute(
            "SELECT contact_id, COUNT(*) AS n, MAX(ts) AS last_ts FROM messages "
            "WHERE direction='in' AND contact_id IN "
            "(SELECT contact_id FROM campaign_contacts WHERE campaign_id=? AND contact_id NOT IN (SELECT id FROM contacts WHERE COALESCE(is_test,0)=1)) "
            "GROUP BY contact_id", (cid,)).fetchall()}
        # ДОСТАВЛЕНО и ПРОЧИТАНО по нашим исходящим (channels/read_status).
        # «Доставлено» в Telegram = сообщение принято сервером и лежит в диалоге
        # (отдельного статуса, как в WhatsApp, здесь нет). «Прочитано» —
        # read_outbox_max_id собеседника. Разница между ними и отвечает на вопрос
        # «текст не цепляет или письмо вообще не открывают».
        # Итоги воронки — одним запросом по всей кампании (не по странице списка).
        f_row = conn.execute(
            "SELECT (SELECT COUNT(*) FROM campaign_contacts WHERE campaign_id=? AND contact_id NOT IN (SELECT id FROM contacts WHERE COALESCE(is_test,0)=1)) AS sent, "
            "(SELECT COUNT(*) FROM campaign_contacts WHERE campaign_id=? AND contact_id NOT IN (SELECT id FROM contacts WHERE COALESCE(is_test,0)=1) "
            " AND sent_at IS NULL AND knock_at IS NOT NULL) AS knocked, "
            "(SELECT COUNT(DISTINCT contact_id) FROM messages WHERE direction='out' "
            " AND delivered_at IS NOT NULL AND contact_id IN "
            " (SELECT contact_id FROM campaign_contacts WHERE campaign_id=? AND contact_id NOT IN (SELECT id FROM contacts WHERE COALESCE(is_test,0)=1))) AS delivered, "
            "(SELECT COUNT(DISTINCT contact_id) FROM messages WHERE direction='out' "
            " AND read_at IS NOT NULL AND contact_id IN "
            " (SELECT contact_id FROM campaign_contacts WHERE campaign_id=? AND contact_id NOT IN (SELECT id FROM contacts WHERE COALESCE(is_test,0)=1))) AS read, "
            "(SELECT COUNT(DISTINCT contact_id) FROM messages WHERE direction='in' "
            " AND contact_id IN "
            " (SELECT contact_id FROM campaign_contacts WHERE campaign_id=? AND contact_id NOT IN (SELECT id FROM contacts WHERE COALESCE(is_test,0)=1))) AS replied, "
            # КВАЛИФИЦИРОВАНЫ — согласие, прозвучавшее ПОСЛЕ оффера, а не на стук.
            # «Ответили» считает любое входящее, «Лиды» — тех, кого агент передал
            # представителю, и туда попадали ответы на стук («живу в Крыму»): человек
            # о проекте ещё не слышал. Здесь берём только тех, у кого положительный
            # интент пришёл ПОЗЖЕ нашей реплики с оффером — это и есть конверсия
            # кампании. Оффер узнаём по длине: стук короткий, питч с проектом длинный.
            "(SELECT COUNT(DISTINCT m.contact_id) FROM messages m WHERE m.direction='in' "
            " AND m.intent IN ('agreed','positive') "
            " AND EXISTS (SELECT 1 FROM messages o WHERE o.contact_id=m.contact_id "
            "             AND o.direction='out' AND o.id<m.id AND LENGTH(o.text)>=" + str(OFFER_MIN_LEN) + ") "
            " AND m.contact_id IN "
            " (SELECT contact_id FROM campaign_contacts WHERE campaign_id=? AND contact_id NOT IN (SELECT id FROM contacts WHERE COALESCE(is_test,0)=1))) AS qualified, "
            # ЛИДЫ и СВЯЗАЛСЯ — тоже по всей кампании. Раньше их считали в Python по
            # items, а items урезан лимитом (1000): у 9407 аудитория ровно 1000, то
            # есть счётчики уже стояли на грани занижения. Тесты исключаем, как везде
            # в этом запросе. «Горячие» остаются в Python: это lead_heat() от текущего
            # времени, в SQL её не повторить без дублирования порогов.
            "(SELECT COUNT(*) FROM contacts WHERE lead_since IS NOT NULL "
            " AND COALESCE(is_test,0)=0 AND id IN "
            " (SELECT contact_id FROM campaign_contacts WHERE campaign_id=?)) AS leads, "
            "(SELECT COUNT(*) FROM contacts WHERE lead_since IS NOT NULL "
            " AND owner_contacted_at IS NOT NULL AND COALESCE(is_test,0)=0 AND id IN "
            " (SELECT contact_id FROM campaign_contacts WHERE campaign_id=?)) AS contacted",
            (cid, cid, cid, cid, cid, cid, cid, cid)).fetchone()
        funnel = {k: int(f_row[k] or 0)
                  for k in ("sent", "knocked", "delivered", "read", "replied",
                            "qualified", "leads", "contacted")}
        read_rows = {r["contact_id"]: r for r in conn.execute(
            "SELECT contact_id, MAX(delivered_at) AS delivered_at, MAX(read_at) AS read_at "
            "FROM messages WHERE direction='out' AND contact_id IN "
            "(SELECT contact_id FROM campaign_contacts WHERE campaign_id=? AND contact_id NOT IN (SELECT id FROM contacts WHERE COALESCE(is_test,0)=1)) "
            "GROUP BY contact_id", (cid,)).fetchall()}

    is_tg = "telegram" in [c.strip() for c in (camp.get("channel") or "").split(",")]
    items, reasons, sources = [], {}, {}
    for r in rows:
        d = dict(r)
        src = (d.get("source") or "").strip() or "(без источника)"
        sources[src] = sources.get(src, 0) + 1
        why = None
        sr = sent_rows.get(d["id"])
        # Постучались тихим номером, питча ещё не было: статус у человека 'new'
        # (стук — не первое касание кампании), и раньше строка выглядела как «в
        # очереди» без даты отправки. Рассылка его не возьмёт — питч уйдёт сам,
        # когда человек ответит на стук (channels/listener).
        knocked = bool(sr and sr["knock_at"] and not sr["sent_at"])
        if d["id"] in paused:
            why = "снят вручную"
        elif knocked:
            why = "постучались, ждём ответа"
        elif d["status"] != "new":
            why = ("уже написали" if d["id"] in sent else f"статус «{d['status']}»")
        elif not (d["username"] or d["phone"]
                  or (d.get("tg_user_id") and d.get("outreach_account_id"))):
            why = "нет ни @username, ни телефона"
        elif (is_tg and d.get("outreach_channel") != "whatsapp"
              and (d["has_tg"] or "unknown") == "no"):
            why = "в Telegram не найден"
        d["blocked_by"] = why
        pin_id = d.get("outreach_account_id")
        d["pin"] = " · ".join(x for x in (
            pin_labels.get(pin_id, f"#{pin_id}") if pin_id else "",
            {"telegram": "TG", "whatsapp": "WA"}.get(d.get("outreach_channel") or "", "")) if x)
        d["in_queue"] = why is None
        d["paused"] = d["id"] in paused
        # Лид и горячий лид — отдельными флагами, чтобы список рассылки сразу показывал
        # результат, а не только «кому ещё не писали».
        d["is_lead"] = bool(d.get("lead_since"))
        # Горячий = согласился, а владелец ещё не связался. Цвет — по давности отклика
        # (database.lead_heat): 🟢 до 12 ч, 🟡 12-24 ч, 🔴 больше суток. hot_since для
        # этого не годится: его снимает _hot_lead_scheduler через 6 ч.
        d["heat"] = database.lead_heat(d.get("lead_since"), d.get("owner_contacted_at"))
        d["is_hot"] = d["heat"] in ("green", "yellow", "red")
        d["sent"] = bool(sr)
        d["knocked"] = knocked
        # «Когда» у стука — время стука: по этой колонке сортируют «что ушло сегодня».
        d["sent_at"] = (sr["sent_at"] or sr["knock_at"]) if sr else None
        d["sent_by"] = (sr["account"] if sr else "") or ""
        dr = read_rows.get(d["id"])
        d["delivered"] = bool(dr and dr["delivered_at"])
        d["read"] = bool(dr and dr["read_at"])
        d["read_at"] = dr["read_at"] if dr else None
        rr = replied_rows.get(d["id"])
        d["replied"] = bool(rr)
        d["replies"] = int(rr["n"]) if rr else 0
        d["replied_at"] = rr["last_ts"] if rr else None
        if why:
            reasons[why] = reasons.get(why, 0) + 1
        items.append(d)
    return JSONResponse({
        "campaign": camp.get("name"), "tag": tag, "channel": camp.get("channel"),
        # Аудитория без тестовых: все шаги воронки их исключают, и если оставить их
        # здесь, первый же переход «Аудитория → Отправлено» считается от другой базы.
        "total": sum(1 for i in items if not i.get("is_test")),
        "in_queue": sum(1 for i in items if i["in_queue"]),
        # Воронка целиком, а не только «сколько осталось»: отправлено → ответили →
        # лиды → горячие. Оператор видит не факт работы рассылки, а её результат.
        # Воронку считаем ПО ВСЕЙ кампании, а не по показанной странице: items
        # урезан лимитом (1000), и при большой базе счётчики врали бы в меньшую
        # сторону — ровно та ошибка, из-за которой список показывал «отправлено 0»
        # при реально ушедших письмах.
        **funnel,
        # leads и contacted приходят из funnel (по всей кампании, см. запрос выше).
        # Горячие — это лиды, которым ещё не позвонили: берём общее число лидов минус
        # те, с кем связались, чтобы цифра не зависела от урезанного лимитом items.
        # Разбивка 🟢/🟡/🔴 остаётся по странице: это подсказка «кому звонить первым»,
        # и её считает lead_heat() от текущего времени.
        "hot": max(0, funnel["leads"] - funnel["contacted"]),
        "hot_green": sum(1 for i in items if i["heat"] == "green"),
        "hot_yellow": sum(1 for i in items if i["heat"] == "yellow"),
        "hot_red": sum(1 for i in items if i["heat"] == "red"),
        "reasons": reasons,          # почему остальные не пойдут, с количеством
        "sources": sources,          # источник → сколько контактов из него в этой аудитории
        # Сколько ещё не проверено: пока номер не пробит, рассылка резолвит его прямо
        # в момент отправки (ImportContacts) — самый быстрый способ поймать бан.
        "unchecked_tg": sum(1 for i in items if (i.get("has_tg") or "unknown") == "unknown"),
        "unchecked_wa": sum(1 for i in items if (i.get("has_wa") or "unknown") == "unknown"),
        # Пробивают ТЕЛЕФОН. Аудитория, собранная парсингом чатов, — это @ники без
        # номеров: пробивать там нечего, и тревога «непробитый номер резолвится во
        # время рассылки» к ней не относится вовсе. Без этого счётчика предупреждение
        # висело над списком, где у всех уже стоит «есть Telegram», и читалось как
        # «телеграма нет ни у кого».
        "no_tg": sum(1 for i in items if (i.get("has_tg") or "unknown") == "no"),
        "no_wa": sum(1 for i in items if (i.get("has_wa") or "unknown") == "no"),
        "unchecked_with_phone": sum(1 for i in items
                                    if (i.get("has_tg") or "unknown") == "unknown"
                                    and (i.get("phone") or "").strip()),
        "items": items,
    })


@app.post("/api/campaign/{cid}/pause_contacts")
def campaign_pause_contacts(cid: int, payload: dict = Body(...)) -> JSONResponse:
    """Частичная пауза: указанные контакты рассылка этой кампании пропустит, пока
    не снимут паузу. Остальная очередь продолжает слаться — в отличие от общего
    Стопа, который останавливает всю кампанию целиком."""
    ids = [int(i) for i in (payload.get("contact_ids") or [])]
    if not ids:
        return JSONResponse({"error": "не выбрано ни одного контакта"}, status_code=400)
    with database.get_conn() as conn:
        database.pause_campaign_contacts(conn, cid, ids)
    return JSONResponse({"ok": True, "paused": len(ids)})


@app.post("/api/campaign/{cid}/unpause_contacts")
def campaign_unpause_contacts(cid: int, payload: dict = Body(...)) -> JSONResponse:
    ids = [int(i) for i in (payload.get("contact_ids") or [])]
    if not ids:
        return JSONResponse({"error": "не выбрано ни одного контакта"}, status_code=400)
    with database.get_conn() as conn:
        database.unpause_campaign_contacts(conn, cid, ids)
    return JSONResponse({"ok": True, "unpaused": len(ids)})


@app.post("/api/campaign/{cid}/unpause_next")
def campaign_unpause_next(cid: int, payload: dict = Body(...)) -> JSONResponse:
    """Контролируемый раскат: снять паузу ровно со следующих N контактов, а не со
    всех разом. 13.08.2026 просьба оператора — после «снять все» вся живая
    аудитория ушла бы одним заходом, а хочется сначала посмотреть на 1-3 живых
    диалогах, что говорит модель, доправить промпт, и только потом открывать
    следующую пачку — без ожидания «ещё полгода тестировать»."""
    n = int(payload.get("n") or 3)
    if n <= 0:
        return JSONResponse({"error": "n должно быть больше нуля"}, status_code=400)
    with database.get_conn() as conn:
        paused = sorted(database.paused_contact_ids(conn, cid))
        batch = paused[:n]
        if not batch:
            return JSONResponse({"error": "снимать нечего — пауза пуста"}, status_code=400)
        database.unpause_campaign_contacts(conn, cid, batch)
        rows = conn.execute(
            f"SELECT id, COALESCE(person_name, name) AS who FROM contacts "
            f"WHERE id IN ({','.join('?' * len(batch))})", batch,
        ).fetchall()
        database.add_event(
            conn, "info", f"▶ Открыта пачка: {len(batch)} контакт(ов)",
            "Открыты: " + ", ".join((r["who"] or f"#{r['id']}") for r in rows),
            level="good", campaign_id=cid,
        )
    return JSONResponse({
        "ok": True, "opened": len(batch),
        "names": [(r["who"] or f"#{r['id']}") for r in rows],
        "left_paused": len(paused) - len(batch),
    })


_ECON_FIELDS = ("goal_start", "result_note", "cost_proxy", "cost_accounts", "cost_ai",
                "cost_other", "revenue_per_deal", "manager_salary", "manager_leads")
_ENGAGED = ("in_dialog", "meeting_set", "met", "won")
# КЭВ (созвон) достигнут — статус проставляет database.record_meeting() по факту
# meeting_agreed из разбора переписки агентом, не вручную.
_KEV_REACHED = ("meeting_set", "met", "won")

# Статусы, при которых тест-номер НЕЛЬЗЯ откатывать в 'new' и слать ему опенер заново.
# Кнопка «🧪 Тест» намеренно сбрасывает свои номера, чтобы гонять проверку многократно,
# но делала это безусловно — и в живой диалог прилетало «добрый день, правильно
# обращаюсь?» поверх переписки (вживую: три раза подряд), а статус диалога затирался.
# refused добавлен к _ENGAGED отдельно: человек уже отказался, повторный опенер ему —
# чистый спам, хотя «вовлечённым» он не считается.
# messaged и lost добавлены 10.09.2026 по живому прогону. «Вовлечённым» ни тот, ни
# другой не считается, но опенер поверх них — то же самое дублирование:
#   • messaged — опенер уже ушёл, человек просто ещё не ответил. Следующий «Тест»
#     откатывал такой контакт в 'new' и слал приветствие второй раз; на скрине два
#     одинаковых опенера с разницей в минуту.
#   • lost — статус, который campaign_send ставит при ЛЮБОЙ ошибке отправки
#     (см. «[skip] contact … lost»), в том числе после успешно начатого диалога.
#     Контакт 10204 с живой перепиской висел в 'lost' и получал опенер заново.
# Начатую переписку определяет наличие исходящих, а не только «хороший» статус.
_TEST_KEEP_STATUS = _ENGAGED + ("refused", "messaged", "lost")


@app.get("/api/campaign/{cid}/report")
def campaign_report(cid: int) -> JSONResponse:
    """Строка отчёта («работала ли сегодня/вчера, отправлено/ответили/КЭВ по периодам»)
    для показа прямо на экране кампании — тот же расчёт, что уходит в личку
    кнопкой «📤 Отчёт в ЛС» (см. notify.campaign_report_text)."""
    from channels.notify import campaign_report_text
    database.init_db()
    with database.get_conn() as conn:
        text = campaign_report_text(conn, cid)
    if text is None:
        return JSONResponse({"error": "кампания не найдена"}, status_code=404)
    return JSONResponse({"text": text})


@app.post("/api/campaign/{cid}/report/send")
def campaign_report_send(cid: int) -> JSONResponse:
    """Отправить отчёт по кампании в личку — получателю из notify_target ЭТОЙ
    кампании (то же поле, что и «уведомляет о встречах»; несколько получателей
    через запятую уже поддержаны — см. channels.notify._targets).

    Отдельным подпроцессом, а не asyncio.run() прямо в веб-воркере — тот же
    паттерн, что и утренняя сводка (_daily_report_scheduler): свой Telethon-клиент
    в процессе пульта нельзя заводить рядом со слушателем на той же сессии."""
    res = _run_capture(["channels.notify", "--campaign-report", str(cid)], timeout=60)
    if not res.get("ok"):
        err = (res.get("output") or "").strip().splitlines()
        return JSONResponse({"error": err[-1] if err else "не удалось отправить"}, status_code=400)
    return JSONResponse({"ok": True})


@app.get("/api/campaign/{cid}/econ")
def campaign_econ(cid: int) -> JSONResponse:
    """Аналитика кампании: цели, расходы, стоимость лида/КЭВ, ROI, робот vs человек."""
    database.init_db()
    with database.get_conn() as conn:
        row = conn.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
        if not row:
            return JSONResponse({"error": "not found"}, status_code=404)
        row = dict(row)
        reached = conn.execute("SELECT COUNT(*) c FROM campaign_contacts WHERE campaign_id=? AND contact_id NOT IN (SELECT id FROM contacts WHERE COALESCE(is_test,0)=1)", (cid,)).fetchone()["c"]
        qmarks = ",".join("?" for _ in _ENGAGED)
        leads = conn.execute(
            f"SELECT COUNT(DISTINCT cc.contact_id) c FROM campaign_contacts cc "
            f"JOIN contacts ct ON ct.id=cc.contact_id WHERE cc.campaign_id=? AND COALESCE(ct.is_test,0)=0 AND ct.status IN ({qmarks})",
            (cid, *_ENGAGED),
        ).fetchone()["c"]
        deals = conn.execute(
            "SELECT COUNT(DISTINCT cc.contact_id) c FROM campaign_contacts cc "
            "JOIN contacts ct ON ct.id=cc.contact_id WHERE cc.campaign_id=? AND COALESCE(ct.is_test,0)=0 AND ct.status='won'",
            (cid,),
        ).fetchone()["c"]
        kmarks = ",".join("?" for _ in _KEV_REACHED)
        kev = conn.execute(
            f"SELECT COUNT(DISTINCT cc.contact_id) c FROM campaign_contacts cc "
            f"JOIN contacts ct ON ct.id=cc.contact_id WHERE cc.campaign_id=? AND COALESCE(ct.is_test,0)=0 AND ct.status IN ({kmarks})",
            (cid, *_KEV_REACHED),
        ).fetchone()["c"]

    def num(k):
        v = row.get(k)
        return float(v) if v not in (None, "") else 0.0

    total_cost = num("cost_proxy") + num("cost_accounts") + num("cost_ai") + num("cost_other")
    rev = deals * num("revenue_per_deal")
    cost_per_lead = round(total_cost / leads) if leads else None
    cost_per_deal = round(total_cost / deals) if deals else None
    cost_per_kev = round(total_cost / kev) if kev else None
    roi = round((rev - total_cost) / total_cost * 100) if total_cost else None
    # робот vs человек
    human_cpl = round(num("manager_salary") / num("manager_leads")) if num("manager_leads") else None
    econ = {k: row.get(k) for k in _ECON_FIELDS}
    return JSONResponse({
        "econ": econ,
        "metrics": {
            "reached": reached, "leads": leads, "deals": deals, "kev": kev,
            "total_cost": round(total_cost), "revenue": round(rev),
            "cost_per_lead": cost_per_lead, "cost_per_deal": cost_per_deal,
            "cost_per_kev": cost_per_kev, "roi": roi,
            "human_cost_per_lead": human_cpl,
            "saving_vs_human": (round((human_cpl - cost_per_lead)) if (human_cpl and cost_per_lead) else None),
        },
    })


@app.get("/api/campaign/{cid}/leads")
def campaign_leads(cid: int) -> JSONResponse:
    """Сводка «кто сказал да» внутри кампании — контакты с lead_since (человек
    согласился, что с ним свяжется представитель — см. agent.Reply.hot в
    channels/telegram.py). lead_since ставится один раз и не стирается, в отличие
    от hot_since («ждём владельца прямо сейчас»), поэтому список не пустеет после
    того, как владелец уже написал лиду или прошло время ожидания.

    Замер эффективности кампании прямо на её экране, без похода в «Диалоги»
    и без единственного канала — уведомления в личку, которое легко пропустить."""
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT c.id, c.name, c.phone, c.username, c.tg_user_id, c.status, "
            "c.lead_since, c.hot_since, c.owner_contacted_at, "
            "(SELECT text FROM messages m WHERE m.contact_id=c.id AND m.direction='in' "
            " ORDER BY m.ts DESC LIMIT 1) last_in "
            "FROM contacts c JOIN campaign_contacts cc "
            " ON cc.contact_id=c.id AND cc.campaign_id=? "
            "WHERE c.lead_since IS NOT NULL "
            "ORDER BY c.lead_since DESC",
            (cid,),
        ).fetchall()
        today = conn.execute("SELECT date('now') d").fetchone()["d"]
    leads = [dict(r) for r in rows]
    for l in leads:
        l["heat"] = database.lead_heat(l.get("lead_since"), l.get("owner_contacted_at"))
    return JSONResponse({"leads": leads, "count": len(leads),
                         "today": sum(1 for l in leads if (l["lead_since"] or "") >= today)})


@app.post("/api/contact/{contact_id}/lead_contacted")
def contact_lead_contacted(contact_id: int, payload: dict = Body(...)) -> JSONResponse:
    """Кнопка «✅ связался» у горячего лида: владелец написал или позвонил сам.

    Лид остаётся лидом (lead_since не трогаем), но гаснет его цвет, и он уходит из
    «ждут звонка» в отчётах. hot_since снимаем: владелец разговор уже подхватил, и
    напоминание «с вами связался представитель?» через 6 ч было бы лишним.
    done=false снимает отметку, если нажали по ошибке."""
    done = bool(payload.get("done", True))
    with database.get_conn() as conn:
        row = conn.execute("SELECT lead_since FROM contacts WHERE id=?", (contact_id,)).fetchone()
        if not row:
            return JSONResponse({"error": "контакт не найден"}, status_code=404)
        if done:
            conn.execute("UPDATE contacts SET owner_contacted_at=datetime('now'), hot_since=NULL "
                         "WHERE id=?", (contact_id,))
        else:
            conn.execute("UPDATE contacts SET owner_contacted_at=NULL WHERE id=?", (contact_id,))
        r = conn.execute("SELECT lead_since, owner_contacted_at FROM contacts WHERE id=?",
                         (contact_id,)).fetchone()
    return JSONResponse({"ok": True, "id": contact_id, "lead_since": r["lead_since"],
                         "heat": database.lead_heat(r["lead_since"], r["owner_contacted_at"])})


@app.post("/api/campaign/{cid}/econ")
def campaign_econ_save(cid: int, payload: dict = Body(...)) -> JSONResponse:
    sets, vals = [], []
    for k in _ECON_FIELDS:
        if k in payload:
            v = payload.get(k)
            if k not in ("goal_start", "result_note"):
                v = float(v) if v not in (None, "") else None
            else:
                v = v or None
            sets.append(f"{k}=?"); vals.append(v)
    if not sets:
        return JSONResponse({"ok": True})
    vals.append(cid)
    with database.get_conn() as conn:
        conn.execute(f"UPDATE campaigns SET {', '.join(sets)} WHERE id=?", vals)
    return JSONResponse({"ok": True})


@app.get("/api/campaign/{cid}/team")
def campaign_team(cid: int) -> JSONResponse:
    """Команда кампании с прогрессом прогрева (для панели прогрева)."""
    database.init_db()
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT a.id, a.label, a.phone, a.username, a.status, a.warm_stage, "
            "(a.tg_session IS NOT NULL AND a.tg_session<>'') AS tg_connected, a.proxy "
            "FROM accounts a JOIN campaign_accounts ca ON ca.account_id=a.id "
            "WHERE ca.campaign_id=? ORDER BY a.id", (cid,)
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r); d["ready_stage"] = 14; d["tg_connected"] = bool(d["tg_connected"]); out.append(d)
    return JSONResponse({"team": out})


@app.post("/api/campaign/{cid}/warmup")
def campaign_warmup(cid: int, payload: dict = Body(default={})) -> JSONResponse:
    """Запустить прогрев (одна ступень). Греет аккаунты в статусе 'warming'
    (взаимная переписка + каналы + якоря). Безопасный человекоподобный темп."""
    with database.get_conn() as conn:
        warming = conn.execute(
            "SELECT COUNT(*) c FROM accounts a JOIN campaign_accounts ca ON ca.account_id=a.id "
            "WHERE ca.campaign_id=? AND a.status='warming' AND a.tg_session IS NOT NULL AND a.tg_session<>''",
            (cid,),
        ).fetchone()["c"]
    if not warming:
        return JSONResponse({"error": "в команде нет аккаунтов в статусе «прогрев» с авторизованной сессией"}, status_code=400)
    _spawn("channels.warmup", "--run")
    return JSONResponse({"ok": True, "warming": warming})


@app.get("/api/warmup/settings")
def warmup_settings_get() -> JSONResponse:
    database.init_db()
    with database.get_conn() as conn:
        return JSONResponse({
            "auto": database.get_setting(conn, "warm_auto", "off") == "on",
            "interval_h": int(database.get_setting(conn, "warm_interval_min", "1440")) // 60,
            "ca_mix": database.get_setting(conn, "warm_ca_mix", "off") == "on",
            "knock": database.get_setting(conn, "warm_knock", "off") == "on",
            "last_run": database.get_setting(conn, "warm_last_run", None),
        })


@app.get("/api/warmup/actions")
def warmup_actions(limit: int = 400) -> JSONResponse:
    """Единая лента фактических действий прогрева для операторского пульта."""
    limit = max(1, min(int(limit), 1000))
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT e.account_id, e.text, e.ts, COALESCE(a.label,a.username,a.phone,'#'||e.account_id) account_label "
            "FROM events e LEFT JOIN accounts a ON a.id=e.account_id WHERE e.type='warm_action' "
            "ORDER BY e.id DESC LIMIT ?", (limit,)).fetchall()
    return JSONResponse({"actions": [dict(r) for r in rows]})


@app.post("/api/warmup/run_now")
def warmup_run_now() -> JSONResponse:
    """Прогреть СЕЙЧАС аккаунты в статусе «прогрев» с сессией И живым прокси
    (фоновый процесс). Без прокси не берём — иначе Telegram видит пачку
    «разных» аккаунтов с одного IP."""
    import subprocess
    import sys
    with database.get_conn() as conn:
        rows = database.warming_accounts(conn)
        skipped = conn.execute(
            "SELECT COUNT(*) c FROM accounts WHERE status='warming' AND tg_session IS NOT NULL "
            "AND tg_session<>'' AND COALESCE(protected,0)=0 AND "
            "(proxy IS NULL OR proxy='' OR proxy_alive=0)"
        ).fetchone()["c"]
    if not rows:
        return JSONResponse(
            {"error": f"нет готовых к прогреву аккаунтов с живым прокси (без прокси/с мёртвым: {skipped}) "
                      "— сначала раздай прокси"},
            status_code=400,
        )
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / "channels_warmup.log"
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"\n===== {__import__('datetime').datetime.now():%Y-%m-%d %H:%M:%S} запуск: channels.warmup --run =====\n")
        f.flush()
        proc = subprocess.Popen([sys.executable, "-m", "channels.warmup", "--run"],
                                cwd=str(BASE_DIR.parent), stdout=f, stderr=subprocess.STDOUT)
    with database.get_conn() as conn:
        database.set_setting(conn, "warmup_pid", str(proc.pid))
    return JSONResponse({"ok": True, "warming": len(rows), "skipped_no_proxy": skipped})


@app.post("/api/warmup/upkeep_now")
def warmup_upkeep_now() -> JSONResponse:
    """Поддерживающий прогрев БОЕВЫХ прямо сейчас: живость + исследование групп.

    Своей кнопки у upkeep не было — он шёл только по расписанию раз в сутки, и
    дождаться его можно было лишь к следующему дню. При этом именно здесь
    вызывается group_research: боевые номера берут по 1-2 группы, вступают,
    сканируют и пишут карточку в каталог. Без ручного запуска очередь в 16 тысяч
    групп двигалась на десяток строк в сутки.
    """
    import subprocess
    import sys
    import time
    with database.get_conn() as conn:
        rows = database.upkeep_accounts(conn)
    if not rows:
        return JSONResponse({"error": "нет боевых с живой сессией и прокси"}, status_code=400)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / "channels_warmup.log"
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"\n===== {__import__('datetime').datetime.now():%Y-%m-%d %H:%M:%S} "
                f"запуск: channels.warmup --upkeep =====\n")
        f.flush()
        subprocess.Popen([sys.executable, "-m", "channels.warmup", "--upkeep"],
                         cwd=str(BASE_DIR.parent), stdout=f, stderr=subprocess.STDOUT)
    with database.get_conn() as conn:
        database.set_setting(conn, "upkeep_last_run_ts", str(time.time()))
    return JSONResponse({"ok": True, "accounts": len(rows)})


@app.post("/api/warmup/stop")
def warmup_stop() -> JSONResponse:
    """Останавливает текущий фоновый прогрев (если запущен через «Прогреть всех сейчас»)."""
    import psutil
    with database.get_conn() as conn:
        pid_s = database.get_setting(conn, "warmup_pid", None)
    if not pid_s:
        return JSONResponse({"ok": True, "stopped": False, "note": "прогрев сейчас не запущен"})
    try:
        proc = psutil.Process(int(pid_s))
        cmdline = " ".join(proc.cmdline())
        if "channels.warmup" not in cmdline:
            return JSONResponse({"ok": True, "stopped": False, "note": "процесс уже не тот (перезапущен) — нечего останавливать"})
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except psutil.TimeoutExpired:
            proc.kill()
    except psutil.NoSuchProcess:
        pass
    with database.get_conn() as conn:
        database.set_setting(conn, "warmup_pid", "")
        database.add_event(conn, "info", "⏹ Прогрев остановлен вручную", level="warn")
    return JSONResponse({"ok": True, "stopped": True})


@app.post("/api/warmup/settings")
def warmup_settings_set(payload: dict = Body(...)) -> JSONResponse:
    with database.get_conn() as conn:
        if "auto" in payload:
            database.set_setting(conn, "warm_auto", "on" if payload.get("auto") else "off")
        if "interval_h" in payload:
            database.set_setting(conn, "warm_interval_min", str(max(1, int(payload.get("interval_h") or 24)) * 60))
        if "ca_mix" in payload:
            database.set_setting(conn, "warm_ca_mix", "on" if payload.get("ca_mix") else "off")
        if "knock" in payload:
            database.set_setting(conn, "warm_knock", "on" if payload.get("knock") else "off")
    return JSONResponse({"ok": True})


# ── Поддержка своих каналов: реакции и комментарии к постам (channels/channel_boost.py) ──

@app.get("/api/boost/settings")
def boost_settings_get() -> JSONResponse:
    from channels import channel_boost
    with database.get_conn() as conn:
        cfg = channel_boost.settings(conn)
        day = conn.execute(
            "SELECT kind, status, COUNT(*) c FROM boost_actions WHERE due_at > datetime('now','-1 day') "
            "GROUP BY kind, status").fetchall()
    cfg["day"] = [dict(r) for r in day]
    return JSONResponse(cfg)


@app.post("/api/boost/settings")
def boost_settings_set(payload: dict = Body(...)) -> JSONResponse:
    import re
    from channels import channel_boost
    with database.get_conn() as conn:
        if "enabled" in payload:
            database.set_setting(conn, "boost_enabled", "on" if payload.get("enabled") else "off")
        if "channels" in payload:
            raw = payload.get("channels") or ""
            chans = [c for c in (channel_boost._norm_channel(x) for x in re.split(r"[\s,;]+", raw)) if c]
            database.set_setting(conn, "boost_channels", ",".join(dict.fromkeys(chans)))
        for key in ("react_min", "react_max", "comments_max", "max_age_h", "comments_day",
                    "sweep_hours", "sweep_posts"):
            if key in payload:
                database.set_setting(conn, f"boost_{key}", str(payload.get(key)))
        if "questions_only" in payload:
            database.set_setting(conn, "boost_questions_only", "on" if payload.get("questions_only") else "off")
        cfg = channel_boost.settings(conn)
    return JSONResponse({"ok": True, **cfg})


@app.get("/api/boost/actions")
def boost_actions(limit: int = 300) -> JSONResponse:
    limit = max(1, min(int(limit), 1000))
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT b.*, COALESCE(a.tg_name,a.label,a.username,'#'||b.account_id) account_label "
            "FROM boost_actions b LEFT JOIN accounts a ON a.id=b.account_id "
            "ORDER BY b.due_at DESC LIMIT ?", (limit,)).fetchall()
    return JSONResponse({"actions": [dict(r) for r in rows]})


@app.post("/api/boost/action/{aid}/cancel")
def boost_action_cancel(aid: int) -> JSONResponse:
    """Снять запланированное действие — например, комментарий, который не нравится."""
    with database.get_conn() as conn:
        n = conn.execute("UPDATE boost_actions SET status='cancelled', error='снят вручную' "
                         "WHERE id=? AND status='pending'", (aid,)).rowcount
    return JSONResponse({"ok": bool(n)})


@app.post("/api/boost/scan_now")
def boost_scan_now(payload: dict = Body(default={})) -> JSONResponse:
    """Проверить каналы прямо сейчас (не ждать 5 минут). {"last": N} — поддержать
    последние N постов каждого канала, даже старые. План строится в фоне:
    генерация комментариев занимает до минуты на пост."""
    from channels import channel_boost
    last_n = max(0, min(int(payload.get("last") or 0), 10))
    sweep = bool(payload.get("sweep"))

    def _go():
        try:
            print(f"[boost] ручной скан: {channel_boost.scan(force=True, last_n=last_n, sweep=sweep)}")
        except Exception as e:  # noqa: BLE001
            print(f"[boost] ручной скан упал: {e}")
    threading.Thread(target=_go, daemon=True).start()
    return JSONResponse({"ok": True})


@app.post("/api/campaign/{cid}/autosend")
def campaign_autosend(cid: int, payload: dict = Body(...)) -> JSONResponse:
    """Автозапуск кампании: сервер сам гоняет заходы (см. _campaign_scheduler).

    Кампания при этом должна быть «идёт» (status='running') — тумблер лишь разрешает
    планировщику нажимать ту же кнопку, что и оператор, и не обходит ни рабочие часы,
    ни дневные лимиты аккаунтов, ни гейт прогрева."""
    on = 1 if payload.get("enabled") else 0
    # Одно число вместо трёх. Раньше темп задавался интервалом × размером захода, а
    # сверху резал daily_limit — и ни один параметр не означал «сколько за день»:
    # «каждый час по 3» давало до 45 сообщений в сутки при написанном лимите 3.
    # Теперь оператор задаёт объём, а раскладку по часам считает планировщик.
    daily = max(1, min(int(payload.get("daily") or 3), 500))
    with database.get_conn() as conn:
        row = conn.execute("SELECT status FROM campaigns WHERE id=?", (cid,)).fetchone()
        if not row:
            return JSONResponse({"error": "кампания не найдена"}, status_code=404)
        # daily_limit держим равным объёму: это тот же самый предел, только он
        # действует и на ручной запуск. Иначе два числа разъезжались бы, и «Запустить»
        # руками обходило бы темп, заданный для автозапуска.
        conn.execute("UPDATE campaigns SET auto_send=?, auto_daily=?, daily_limit=? "
                     "WHERE id=?", (on, daily, daily, cid))
    warn = None
    if on and row["status"] != "running":
        warn = ("автозапуск включён, но кампания не в статусе «идёт» — нажми «▶ Запустить» "
                "один раз, дальше заходы пойдут сами")
    return JSONResponse({"ok": True, "auto_send": bool(on), "daily": daily, "warn": warn})


@app.post("/api/campaign/{cid}/launch")
def campaign_launch(cid: int, payload: dict = Body(...)) -> JSONResponse:
    import subprocess
    import sys
    limit = int(payload.get("limit") or 3)
    force = bool(payload.get("force"))
    with database.get_conn() as conn:
        row = conn.execute("SELECT message_template, agent_prompt FROM campaigns WHERE id=?", (cid,)).fetchone()
        if not row:
            return JSONResponse({"error": "кампания не найдена"}, status_code=404)
        if not (row["message_template"] or "").strip():
            return JSONResponse({"error": "сначала заполни текст первого сообщения"}, status_code=400)
        # Пустой agent_prompt — не «пойдёт с дефолтом», а тихая подмена сценария.
        # Без своего промпта диалог после первого касания ведёт SYSTEM_PROMPT из
        # channels/agent/prompts.py — заглушка «Академия ИЖС» про строительные
        # компании и созвон, оставшаяся в коде от самой первой кампании. Она не
        # имеет отношения ни к одному реальному скрипту, и без этого гейта живой
        # человек первым узнаёт о подмене, получив ответ про застройщиков вместо
        # заготовленного сценария. Жёсткий блок, без --force: обхода нет, потому
        # что «продолжить всё равно» здесь означает «отправить чужой скрипт».
        if not (row["agent_prompt"] or "").strip():
            return JSONResponse({"error": "пустой промпт диалога — заполни его в «Настроить» "
                                          "перед запуском, иначе ответы в диалоге пойдут по "
                                          "промпту-заглушке («Академия ИЖС», не твой сценарий)"},
                                status_code=400)
        # Гейт «в поле промпт, а не письмо». Каждая строка этого поля уходит человеку
        # ОТДЕЛЬНЫМ сообщением, поэтому оставленная инструкция («# Формат вывода…»,
        # «ВАЖНО:», «- каждая новая строка = отдельное сообщение») превращается в
        # десяток сообщений живым людям. Грубые признаки — жёсткий отказ (правь текст,
        # обхода нет), мягкие — обычное подтверждение оператором.
        from channels import opener_lint
        problems = opener_lint.lint(row["message_template"])
        block = opener_lint.blocking_message(problems)
        if block:
            return JSONResponse({"error": block}, status_code=400)
        if problems and not force:
            return JSONResponse({"needs_confirm": True,
                                 "warn": "Шаблон первого сообщения выглядит подозрительно:\n"
                                         + opener_lint.report(problems)
                                         + "\n\nВсё равно отправить живым людям?"})
        # Очередь пуста не всегда значит «база кончилась» — «☐ снять все» в окне «Кто
        # в рассылке» кладёт в паузу ВСЮ текущую очередь разом. Запускать процесс,
        # который найдёт 0 контактов и молча выйдет, — только путать оператора: он
        # видел «запущено», а в ленте ничего не появилось. Проверяем ДО подпроцесса.
        camp_row = conn.execute("SELECT audience_tag, channel, tg_verified_only FROM campaigns "
                                "WHERE id=?", (cid,)).fetchone()
        queue_now = _audience_count(conn, cid, camp_row["audience_tag"], camp_row["channel"],
                                    verified_only=bool(camp_row["tg_verified_only"] if
                                                       camp_row["tg_verified_only"] is not None else 1))
        paused_now = conn.execute(
            "SELECT COUNT(*) c FROM campaign_paused_contacts WHERE campaign_id=?", (cid,)
        ).fetchone()["c"]
        if queue_now == 0 and paused_now > 0 and not force:
            return JSONResponse({"needs_confirm": True,
                                 "warn": f"В очереди 0 контактов, потому что {paused_now} снято "
                                         f"вручную в окне «Кто в рассылке» (кнопка «снять все» "
                                         f"выключает сразу всю текущую очередь). Верни их галочкой "
                                         f"там, иначе запуск сейчас ничего не отправит.\n\n"
                                         f"Всё равно запустить?"})
        # Защита от повторного запуска: если запускали < 10 мин назад — просим подтверждение.
        recent = conn.execute(
            "SELECT ts FROM events WHERE campaign_id=? AND type='campaign_start' "
            "AND ts >= datetime('now','-10 minutes') ORDER BY id DESC LIMIT 1", (cid,)).fetchone()
        if recent and not force:
            return JSONResponse({"needs_confirm": True,
                                 "warn": "Кампанию уже запускали недавно — рассылка ещё идёт в фоне. "
                                         "Повторный запуск задвоит сообщения и повысит риск флуд-лимита. "
                                         "Точно запустить ещё раз?"})
        nm = conn.execute("SELECT name FROM campaigns WHERE id=?", (cid,)).fetchone()
        conn.execute("UPDATE campaigns SET status='running' WHERE id=?", (cid,))
        database.add_event(conn, "campaign_start", f"▶ Старт кампании «{(nm['name'] if nm else cid)}»",
                           f"запуск рассылки до {limit} контактов", level="good", campaign_id=cid)
        # Запущенная кампания без авто-ответа — это рассылка в одну сторону: агент
        # отправил первое сообщение, человек ответил, а бот молчит, потому что
        # где-то раньше выключили глобальный тумблер. Обнаружили живьём — 5 дней
        # переписки скопилось без единого ответа с боевых аккаунтов. Тумблер в
        # интерфейсе убран: авто-ответ теперь просто часть «кампания запущена».
        database.set_setting(conn, "tg_auto_reply", "on")
    # Шлём в отдельном процессе, чтобы не блокировать веб и не конфликтовать с event
    # loop FastAPI. Слушатель на это время отпускаем — см. _spawn_campaign_send.
    _spawn_campaign_send(cid, limit)
    checking = _kick_tgcheck(cid)
    return JSONResponse({"ok": True, "launched": limit, "tgcheck_started": checking})


def _kick_tgcheck_tag(tag: str) -> int:
    """Догнать пробивом свежий импорт: у кого телефон есть, а личности в TG ещё нет.

    Зачем отдельно от _kick_tgcheck(cid): там точка входа — кампания, а здесь импорт,
    кампании ещё может не быть вовсе. Раньше после загрузки файла надо было вспомнить
    и нажать «📡 Пробив TG» руками — про это забывали, номера лежали непробитыми, и
    кампания потом «молча не слала», потому что гейт tg_verified_only не пускал их в
    очередь.

    Возвращает, сколько номеров встало в очередь на пробив (0 = догонять нечего).
    Пробив дозированный (25 номеров на аккаунт в сутки, контакт удаляется из книги
    сразу после проверки), поэтому запускать его сразу после импорта безопасно.
    """
    import subprocess
    import sys
    if not (tag or "").strip():
        return 0
    try:
        with database.get_conn() as conn:
            pending = conn.execute(
                "SELECT COUNT(*) c FROM contacts WHERE tags LIKE ? "
                "AND phone IS NOT NULL AND phone<>'' AND tg_user_id IS NULL "
                "AND tg_checked_at IS NULL AND deleted_at IS NULL",
                (f"%{tag}%",)).fetchone()["c"]
        if not pending:
            return 0
        subprocess.Popen([sys.executable, "-m", "channels.phone_resolve", "--tag", tag],
                         cwd=str(BASE_DIR.parent))
        return pending
    except Exception as e:  # noqa: BLE001
        print(f"[tgcheck after import] {e}")
        return 0


def _kick_tgcheck(cid: int) -> int:
    """Догнать пробивом аудиторию кампании, у которой включена защита от бана.

    Без этого защита выглядит как поломка: галочка стоит, непробитых 180, в очередь
    попадает 0 — и кампания «молча не шлёт». Пробив дозированный (25 номеров на аккаунт
    в сутки, контакт удаляется из книги сразу), поэтому запускать его можно смело: он
    не «долбит» Telegram, а капает. --tag сужает до аудитории ИМЕННО этой кампании,
    иначе phone_resolve идёт по ORDER BY id и свежая кампания ждёт очереди неделями.

    Возвращает, сколько номеров ждут пробива (0 = догонять нечего).
    """
    import subprocess    # как и в остальных запускающих функциях этого модуля —
    import sys           # sys/subprocess тут импортируются локально, не на уровне файла
    try:
        with database.get_conn() as conn:
            camp = conn.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
            if not camp or not camp["tg_verified_only"]:
                return 0
            camp = dict(camp)
            if "telegram" not in [c.strip() for c in (camp.get("channel") or "").split(",")]:
                return 0
            where, params = _audience_where(cid, camp.get("audience_tag"), camp.get("channel"))
            pending = conn.execute(
                f"SELECT COUNT(*) c FROM contacts WHERE {where} AND NOT {database.TG_REACHABLE_SQL}"
                " AND phone IS NOT NULL AND phone<>'' AND tg_checked_at IS NULL",
                params).fetchone()["c"]
            per = int(database.get_setting(conn, "tgcheck_per", "25"))
        if not pending:
            return 0
        args = [sys.executable, "-m", "channels.phone_resolve", "--per", str(per)]
        tag = (camp.get("audience_tag") or "").strip()
        if tag:
            args += ["--tag", tag]
        subprocess.Popen(args, cwd=str(BASE_DIR.parent))
        return pending
    except Exception as e:  # noqa: BLE001
        print(f"[tgcheck kick] {e}")
        return 0


@app.post("/api/campaign/{cid}/stop")
def campaign_stop(cid: int) -> JSONResponse:
    """Остановить кампанию: новые заходы (▶ Запустить / автопланировщик опенера)
    больше не запускаются. Уже отправляющийся в фоне процесс (если запущен только
    что) доработает свою пачку — он короткоживущий и сам завершится.

    ВАЖНО: чистим и очередь доотправки опенера (opener_queue). Раньше «Стоп» её не
    трогал — статус кампании менялся, а фоновый тик продолжал доливать оставшиеся
    строки первого сообщения по одной раз в 1-3 минуты. Со стороны это выглядело как
    «нажал стоп, а оно всё равно пишет людям» ещё полчаса."""
    with database.get_conn() as conn:
        row = conn.execute("SELECT name, status FROM campaigns WHERE id=?", (cid,)).fetchone()
        if not row:
            return JSONResponse({"error": "кампания не найдена"}, status_code=404)
        # Даже если кампания уже не 'running', очередь могла остаться висеть — стоп
        # обязан её погасить, иначе остановить недописанные опенеры нечем вообще.
        dropped = conn.execute("DELETE FROM opener_queue WHERE campaign_id=?", (cid,)).rowcount
        if row["status"] != "running":
            if not dropped:
                return JSONResponse({"error": f"кампания не запущена (статус: {row['status']})"},
                                    status_code=400)
            database.add_event(conn, "campaign_stop", f"⏸ Догашена очередь опенера «{row['name']}»",
                               f"снято недоотправленных опенеров: {dropped}",
                               level="info", campaign_id=cid)
            return JSONResponse({"ok": True, "dropped_openers": dropped})
        conn.execute("UPDATE campaigns SET status='paused' WHERE id=?", (cid,))
        database.add_event(conn, "campaign_stop", f"⏸ Кампания остановлена «{row['name']}»",
                           "новые заходы не запускаются, пока не нажмёшь «▶ Запустить» заново"
                           + (f"; снято недоотправленных опенеров: {dropped}" if dropped else ""),
                           level="info", campaign_id=cid)
    return JSONResponse({"ok": True, "dropped_openers": dropped})


@app.get("/api/campaign/{cid}/test_options")
def campaign_test_options(cid: int) -> JSONResponse:
    """Что показать в диалоге теста: с какого аккаунта слать и на какие свои номера.
    Аккаунты — только те, кем реально можно отправить сегодня. Номера — тест-контакты
    (is_test=1), общие плюс закреплённые за этой кампанией."""
    with database.get_conn() as conn:
        # Условием была просто непустая tg_session — в список падали все 62 аккаунта
        # подряд, включая архивные без прокси и те, чья сессия давно отозвана
        # (session_state='revoked' — таких треть парка). Отличить живого от трупа и
        # служебного от боевого было нельзя, а выбор мёртвого означал тест, который
        # молча никуда не уйдёт. Берём те же условия, по которым отправитель проходит
        # в реальный заход: живая сессия + свой живой прокси (общий IP жжёт ключ) +
        # не забанен. Служебный (уведомления/пробив) исключаем. Личный номер
        # доступен только если владелец уже включил его в команду этой кампании:
        # «ИИ-Прорыв» пишет знакомым именно с личных номеров.
        # ВАЖНО: аккаунт, придержанный Telegram'ом, из списка НЕ убираем, а помечаем.
        # Убрать — значит снова соврать оператору: номер просто исчезал бы из выбора
        # без объяснения, а «Василий938» вчера был и сегодня нет — это выглядит как
        # баг пульта. Показываем и пишем, до какого времени он молчит и почему:
        #   spam_pause_until — автопауза после PeerFlood (растёт 1→7 дней),
        #   flood_wait_until — FloodWait от Telegram (запрет на N часов).
        # Оба поля _team() в campaign_send проверяет ровно так же, поэтому список
        # теста и реальный заход теперь говорят об одном и том же.
        accs = conn.execute(
            "SELECT id, label, username, phone, status, "
            "COALESCE(acc_role,'') AS acc_role, session_checked_at, "
            "spam_pause_until, COALESCE(spam_flood_count,0) AS spam_flood_count, "
            "flood_wait_until, "
            "CASE WHEN proxy IS NOT NULL AND proxy<>'' THEN 1 ELSE 0 END AS has_proxy "
            "FROM accounts "
            "WHERE tg_session IS NOT NULL AND tg_session<>'' "
            "AND session_state='alive' "
            "AND status<>'banned' "
            "AND proxy IS NOT NULL AND proxy<>'' AND COALESCE(proxy_alive,1)<>0 "
            "AND COALESCE(acc_role,'')<>'service' "
            "AND (COALESCE(protected,0)=0 OR id IN "
            "(SELECT account_id FROM campaign_accounts WHERE campaign_id=?)) "
            # Придержанные — в конец списка: выбирать из них можно, но первым под
            # курсор должен попадать тот, кем реально уйдёт сообщение.
            "ORDER BY CASE WHEN (spam_pause_until IS NOT NULL "
            "                    AND spam_pause_until > datetime('now')) "
            "            OR (flood_wait_until IS NOT NULL "
            "                    AND flood_wait_until > datetime('now')) THEN 1 ELSE 0 END, "
            "CASE status WHEN 'active' THEN 0 WHEN 'warming' THEN 1 ELSE 2 END, "
            "COALESCE(label, username, phone)", (cid,)).fetchall()
        main_row = conn.execute("SELECT account_id FROM campaigns WHERE id=?", (cid,)).fetchone()
        # Кто в команде ИМЕННО этой кампании и кто занят чужой активной рассылкой.
        # Без этого диалог теста показывал плоский список без различий, а настройки
        # кампании рядом — с бейджами «боевой», «свободен», «занят: …». Оператор
        # видел два разных мира про одни и те же номера и не мог понять, каким
        # аккаунтом реально уйдёт бой.
        team_ids = {r["account_id"] for r in conn.execute(
            "SELECT account_id FROM campaign_accounts WHERE campaign_id=?", (cid,)).fetchall()}
        busy_map = {b["account_id"]: b["campaign"]
                    for b in _busy_campaign_accounts(conn, [r["id"] for r in accs], cid)}
        cts = conn.execute(
            "SELECT id, name, phone, username, status FROM contacts "
            "WHERE COALESCE(is_test,0)=1 AND (test_campaign_id IS NULL OR test_campaign_id=?) "
            "AND deleted_at IS NULL ORDER BY id", (cid,)).fetchall()
    # session_state в базе — снимок последней проверки, а не текущая правда. Аккаунт,
    # проверенный неделю назад, показывался как «живой», оператор выбирал его, и тест
    # тихо умирал на AuthKeyDuplicated (так было 10.09 с «Антон419» — проверка от 09.09).
    # Сказать «мёртв» мы не можем, не сходив в сеть, поэтому честно отдаём возраст
    # проверки, а диалог рисует предупреждение.
    import datetime as _dt
    out = []
    for r in accs:
        a = dict(r)
        age = None
        raw = a.get("session_checked_at")
        if raw:
            try:
                age = (_dt.datetime.utcnow()
                       - _dt.datetime.strptime(str(raw)[:19], "%Y-%m-%d %H:%M:%S")).days
            except ValueError:
                age = None
        a["session_age_days"] = age
        a["in_team"] = 1 if a["id"] in team_ids else 0
        a["busy_campaign"] = busy_map.get(a["id"])
        out.append(a)
    return JSONResponse({
        "accounts": out,
        "main_account_id": (main_row["account_id"] if main_row else None),
        "contacts": [dict(r) for r in cts],
    })


@app.post("/api/campaign/{cid}/test")
def campaign_test(cid: int, payload: dict = Body(default={})) -> JSONResponse:
    """Тестовый заход: шлёт ТОЛЬКО на свои тест-номера (is_test=1), в обход гейта прогрева.
    Отдельная кнопка «Тест» — проверить скрипт живьём на себе перед боевым запуском.

    КАЖДОЕ нажатие = новый тест с нуля. Перед отправкой начисто стираем предыдущий
    тестовый прогон по этим номерам: сообщения, встречи, очередь опенера, отметку
    «уже отправлено» в этой кампании; статус — 'new'. Иначе после первого же теста
    у номера появлялась история, и старая защита «не шлём поверх диалога» глушила
    все следующие нажатия — оператор жал «Тест», а сообщения не приходили.

    Живых лидов это не касается физически: `is_test=1` — жёсткое условие выборки,
    зачищаем ровно те id, что в неё попали."""
    import subprocess
    import sys
    with database.get_conn() as conn:
        row = conn.execute("SELECT name, message_template, audience_tag FROM campaigns WHERE id=?", (cid,)).fetchone()
        if not row:
            return JSONResponse({"error": "кампания не найдена"}, status_code=404)
        if not (row["message_template"] or "").strip():
            return JSONResponse({"error": "сначала заполни текст первого сообщения"}, status_code=400)
        # Тест шлёт на свои номера, но смотреть, во что превратился промпт, надо в
        # предпросмотре, а не 15 сообщениями себе в Telegram по одному в 2 минуты.
        from channels import opener_lint
        block = opener_lint.blocking_message(opener_lint.lint(row["message_template"]))
        if block:
            return JSONResponse({"error": block}, status_code=400)
        # Свои тест-номера общие для всех кампаний: тегом аудитории их не отбираем
        # (см. campaign_send._audience). Иначе три родных номера владельца пришлось бы
        # заводить заново под каждую новую кампанию, а «Тест» до тех пор отвечал
        # «нет тест-номеров». Принадлежность, если она нужна, задаёт test_campaign_id.
        where_test = ("COALESCE(is_test,0)=1 AND (test_campaign_id IS NULL "
                      "OR test_campaign_id=?)")
        params_test: list = [cid]
        # Оператор мог выбрать в диалоге конкретные свои номера — тогда обнуляем и
        # шлём ровно им, остальные тест-номера не трогаем вовсе.
        picked_ids = [int(x) for x in (payload.get("contact_ids") or [])
                      if str(x).strip().isdigit() or isinstance(x, int)]
        if picked_ids:
            where_test += " AND id IN ({})".format(",".join("?" * len(picked_ids)))
            params_test.extend(picked_ids)
        test_ids = [r["id"] for r in conn.execute(
            f"SELECT id FROM contacts WHERE {where_test}", params_test).fetchall()]
        if not test_ids:
            if picked_ids:
                return JSONResponse({"error": "выбранные номера не найдены среди тест-контактов "
                                              "этой кампании"}, status_code=400)
            return JSONResponse({"error": "нет тест-номеров (is_test=1). Добавь свои "
                                          "номера в тест-контакты кампании."}, status_code=400)
        # Полное обнуление предыдущего прогона — то же, что делает «🔄 Обнулить тест»,
        # только теперь это часть самого теста, а не отдельная кнопка. Историю чистим
        # обязательно: без неё агент читает вчерашний диалог и здоровается второй раз.
        qmarks = ",".join("?" * len(test_ids))
        conn.execute(f"DELETE FROM messages WHERE contact_id IN ({qmarks})", test_ids)
        conn.execute(f"DELETE FROM deals WHERE contact_id IN ({qmarks})", test_ids)
        conn.execute(f"DELETE FROM opener_queue WHERE contact_id IN ({qmarks})", test_ids)
        conn.execute(f"DELETE FROM wa_outbox WHERE is_test=1 AND contact_id IN ({qmarks})",
                     test_ids)
        conn.execute(
            f"DELETE FROM campaign_contacts WHERE campaign_id=? AND contact_id IN ({qmarks})",
            (cid, *test_ids))
        # Отметки «голосовое уже отправлено»: без сброса второй тест молча пропускал
        # заготовки, ушедшие этому номеру в первом.
        conn.execute(f"DELETE FROM voice_sent WHERE contact_id IN ({qmarks})", test_ids)
        # hot_since ТОЖЕ снимаем. Без этого тест был неповторяем: первый удачный прогон
        # доводил контакт до горячего лида, метка оставалась — а по горячему лиду агент
        # молчит намеренно (см. listener._should_reply), передавая разговор владельцу.
        # Дальше сколько ни жми «Тест», опенер уходил, ответ сохранялся, и агент не
        # отвечал НИКОГДА, с любого аккаунта: 17.09.2026 так сгорело три прогона подряд,
        # и выглядело это как поломка агента, а не как сработавшая защита.
        # outreach_campaign_id тоже: свой номер, побывавший в тесте или аудитории другой
        # кампании, оставался за ней закреплён, и захват контакта в рассылке молча
        # отвечал «уже занят другим заходом» — тест уходил в «отправлено 0» (9431, 12.12).
        conn.execute(f"UPDATE contacts SET status='new', hot_since=NULL, lead_since=NULL, "
                     f"outreach_campaign_id=NULL WHERE id IN ({qmarks})", test_ids)
        n_test = len(test_ids)
        skipped: list = []
        note = (f"обнулено и заново запущено {n_test} тестовых контактов: "
                f"переписка, встречи и очередь удалены, статус new, отправка")
        database.add_event(conn, "campaign_test", f"🧪 Тест кампании «{row['name']}»",
                           note, level="good", campaign_id=cid)
    # Тест идёт на свои номера, но подключается теми же сессиями — слушателя
    # отпускаем так же, как на боевом заходе.
    #
    # Отправителей может быть несколько: оператор отмечает галочками, с каких номеров
    # прогнать один и тот же опенер, чтобы сравнить, как письмо выглядит с разных
    # аккаунтов. Каждый — отдельный заход campaign_send с --test-account, иначе
    # ротация внутри одного захода раздала бы контакты по одному на аккаунт.
    # account_id (одиночный) оставлен для совместимости со старым фронтом.
    acc_ids = [int(x) for x in (payload.get("account_ids") or [])
               if str(x).strip().isdigit() or isinstance(x, int)]
    if not acc_ids:
        one = payload.get("account_id")
        if str(one or "").strip().isdigit():
            acc_ids = [int(one)]
    # Пусто — прежнее поведение: команда кампании решает сама.
    if len(acc_ids) > 1:
        # ВАЖНО: заходы идут ПО ОЧЕРЕДИ, а не разом. На кампанию стоит файловый лок
        # (_CampaignLock), и параллельные процессы просто не стартуют — второй и
        # третий отправители молча ничего бы не прислали. Плюс контакт захватывается
        # атомарно ('new'→'messaged'): кто первый, того и контакт, остальным нечего
        # слать. Поэтому ждём завершения каждого захода и перед следующим возвращаем
        # тест-номера в 'new', чтобы письмо ушло с КАЖДОГО выбранного аккаунта.
        _spawn_campaign_send_chain(cid, max(10, n_test), acc_ids, test_ids)
    else:
        _spawn_campaign_send(cid, max(10, n_test), test=True,
                             test_account=(acc_ids[0] if acc_ids else None),
                             test_contacts=test_ids)
    return JSONResponse({"ok": True, "test_targets": n_test,
                         "senders": len(acc_ids) or 1,
                         "skipped_in_dialog": len(skipped)})


@app.post("/api/campaign/{cid}/test/reset_dialogs")
def campaign_test_reset_dialogs(cid: int) -> JSONResponse:
    """Обнулить переписку с ТЕСТОВЫМИ номерами этой кампании — чтобы гонять тест «с
    нуля», а не как продолжение вчерашнего разговора.

    Простой сброс статуса (кнопка «🧪 Тест») специально НЕ трогает историю сообщений
    (см. campaign_test выше) — на живом лиде их терять нельзя. Но для СВОИХ тестовых
    номеров это оборачивается обратной стороной: агент при следующем ответе читает
    всю историю целиком и путает старый диалог с новым («второе представление»,
    ссылка со вчерашней договорённости и т.п.) — оператор жаловался ровно на это.

    Поэтому здесь — полное удаление: сообщения, сделки (встречи), очередь опенера,
    запись «уже отправлено» в этой кампании. Статус — в 'new'. is_test=1 — ЖЁСТКОЕ
    условие запроса (не полагаемся на то, что в audience_tag случайно не окажется
    боевого контакта): без него один вызов мог бы стереть переписку живому лиду.
    """
    with database.get_conn() as conn:
        row = conn.execute("SELECT name, audience_tag FROM campaigns WHERE id=?", (cid,)).fetchone()
        if not row:
            return JSONResponse({"error": "кампания не найдена"}, status_code=404)
        where = "COALESCE(is_test,0)=1"
        params: list = []
        tag = (row["audience_tag"] or "").strip()
        if tag:
            where += " AND tags LIKE ?"
            params.append(f"%{tag}%")
        ids = [r["id"] for r in conn.execute(f"SELECT id FROM contacts WHERE {where}", params).fetchall()]
        if not ids:
            return JSONResponse({"error": "нет тестовых номеров у этой кампании"}, status_code=400)
        qmarks = ",".join("?" * len(ids))
        conn.execute(f"DELETE FROM messages WHERE contact_id IN ({qmarks})", ids)
        conn.execute(f"DELETE FROM deals WHERE contact_id IN ({qmarks})", ids)
        conn.execute(f"DELETE FROM opener_queue WHERE contact_id IN ({qmarks})", ids)
        conn.execute(f"DELETE FROM campaign_contacts WHERE campaign_id=? AND contact_id IN ({qmarks})",
                    (cid, *ids))
        # hot_since/lead_since — как и в campaign_test: иначе «обнулить» не обнуляет
        # главное, и агент продолжает молчать по метке горячего лида.
        conn.execute(f"UPDATE contacts SET status='new', hot_since=NULL, lead_since=NULL "
                     f"WHERE id IN ({qmarks})", ids)
        database.add_event(conn, "campaign_test", f"🔄 Обнулена переписка «{row['name']}»",
                           f"тестовых контактов: {len(ids)} — сообщения, встречи и очередь удалены, "
                           f"статус new", level="good", campaign_id=cid)
    return JSONResponse({"ok": True, "reset": len(ids)})


@app.post("/api/campaign/{cid}/archive")
def campaign_archive(cid: int, payload: dict = Body(default={})) -> JSONResponse:
    """В архив / из архива. Не удаляет ничего — просто прячет из основного списка
    кампаний, чтобы старые/неактуальные не путались под ногами. Достать обратно
    можно в любой момент — данные (лог, статистика) остаются нетронутыми."""
    archived = 1 if payload.get("archived", True) else 0
    with database.get_conn() as conn:
        conn.execute("UPDATE campaigns SET archived=? WHERE id=?", (archived, cid))
    return JSONResponse({"ok": True, "archived": bool(archived)})


@app.post("/api/campaign/{cid}/delete")
def campaign_delete(cid: int) -> JSONResponse:
    with database.get_conn() as conn:
        conn.execute("DELETE FROM campaigns WHERE id=?", (cid,))
        conn.execute("DELETE FROM campaign_contacts WHERE campaign_id=?", (cid,))
    return JSONResponse({"ok": True})


# --------------------------------------------------------------------------- #
def main() -> None:
    p = argparse.ArgumentParser(description="AXIOM веб-пульт")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    args = p.parse_args()
    import uvicorn
    print(f"AXIOM dashboard -> http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
