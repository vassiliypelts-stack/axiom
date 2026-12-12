"""Личные переписки Telegram своего аккаунта → выбор галочками → аудитория кампании.

Зачем. Знакомых удобнее всего брать из своих же диалогов (в Telegram это папка
«Личные»), но писать надо не всем: оператор глазами отмечает, кого звать. Окно —
web/tg-dialogs.js, кнопка «➕ из переписок TG» в «Кто в рассылке».

Читаем ТОЛЬКО подключением слушателя (listener.CLIENTS + run_coroutine_threadsafe):
вторая сессия того же аккаунта в другом процессе = AuthKeyDuplicated, так горели ключи.
Аккаунт не подключён слушателем — честная ошибка, своего клиента не поднимаем.

Отправку окно не запускает: люди получают тег аудитории кампании и закрепляются за
ней (outreach_campaign_id), дальше пишет сама кампания по своим лимитам.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import threading
import time
from pathlib import Path

from fastapi import APIRouter, Body
from fastapi.responses import FileResponse, JSONResponse

from db import database

router = APIRouter()
_cache: dict = {}            # account_id -> {"at": ts, "items": [...]}; повторное открытие окна без похода в TG
_lock = threading.Lock()
TTL = 20 * 60
MAX_DIALOGS = 3000


class DialogsError(Exception):
    pass


def _err(exc) -> JSONResponse:
    msg = str(exc) if isinstance(exc, DialogsError) else f"Не удалось прочитать переписки: {exc}"
    return JSONResponse({"error": msg}, status_code=400)


def _read_dialogs(acc_id: int, timeout: float = 150.0) -> list[dict]:
    from channels import listener
    loop = listener._LOOP
    client = listener.CLIENTS.get(acc_id)
    if loop is None or client is None:
        raise DialogsError(f"Аккаунт #{acc_id} сейчас не подключён слушателем. Включите слушатель "
                           f"или выберите другой аккаунт: вторую сессию ради списка не открываем.")

    async def _go():
        out = []
        async for d in client.iter_dialogs(limit=MAX_DIALOGS):
            if not d.is_user:
                continue
            u = d.entity
            if getattr(u, "bot", False) or getattr(u, "deleted", False) or getattr(u, "is_self", False):
                continue
            if getattr(u, "support", False) or u.id == 777000:
                continue
            first = (getattr(u, "first_name", None) or "").strip()
            last = (getattr(u, "last_name", None) or "").strip()
            msg = d.message
            out.append({
                "tg_user_id": int(u.id),
                "first_name": first,
                "last_name": last,
                "name": (first + " " + last).strip(),
                "username": getattr(u, "username", None) or "",
                "phone": ("+" + u.phone) if getattr(u, "phone", None) else "",
                "contact": bool(getattr(u, "contact", False)),
                "archived": d.folder_id == 1,
                "last_at": d.date.isoformat() if d.date else "",
                "last_out": bool(getattr(msg, "out", False)) if msg else False,
                "last_text": ((getattr(msg, "message", None) or "")[:90]) if msg else "",
            })
        return out

    fut = asyncio.run_coroutine_threadsafe(_go(), loop)
    try:
        return fut.result(timeout=timeout)
    except concurrent.futures.TimeoutError:
        fut.cancel()
        raise DialogsError("Telegram отвечает слишком долго, попробуйте ещё раз через минуту.")


def _crm_state(conn, items: list[dict]) -> None:
    """Для каждого диалога — есть ли человек в CRM и можно ли его добавить."""
    by_uid, by_user = {}, {}
    for r in conn.execute(
            "SELECT id,tg_user_id,username,status,deleted_at,is_test,outreach_campaign_id,tags "
            "FROM contacts WHERE tg_user_id IS NOT NULL OR COALESCE(username,'')<>''"):
        if r["tg_user_id"]:
            by_uid.setdefault(str(r["tg_user_id"]), []).append(dict(r))
        if r["username"]:
            by_user.setdefault(r["username"].lstrip("@").lower(), []).append(dict(r))
    for it in items:
        found = {m["id"]: m for m in by_uid.get(str(it["tg_user_id"]), [])}
        if it["username"]:
            found.update({m["id"]: m for m in by_user.get(it["username"].lower(), [])})
        it["crm"] = list(found.values())


def _block(it: dict, campaign_id: int | None) -> str:
    crm = it.get("crm") or []
    if len(crm) > 1:
        return "несколько карточек в CRM"
    if not crm:
        return ""
    c = crm[0]
    if c["deleted_at"]:
        return "в корзине CRM"
    if c["is_test"]:
        return "тестовый"
    if c["outreach_campaign_id"] and c["outreach_campaign_id"] != campaign_id:
        return "закреплён за другой кампанией"
    if c["status"] != "new":
        return f"уже в работе ({c['status']})"
    return ""


@router.get("/assets/tg-dialogs.js")
def script():
    return FileResponse(Path(__file__).with_name("tg-dialogs.js"),
                        media_type="application/javascript", headers={"Cache-Control": "no-cache"})


@router.get("/api/tg-dialogs/accounts")
def accounts():
    """Свои (родные) аккаунты, подключённые слушателем, — из чьих переписок берём."""
    from channels import listener
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT id,label,phone,tg_name,acc_role,kind FROM accounts "
            "WHERE status='active' AND (acc_role='own' OR kind='personal' OR COALESCE(protected,0)=1) "
            "ORDER BY id").fetchall()
    return [dict(id=r["id"], label=r["label"] or r["tg_name"] or r["phone"], phone=r["phone"],
                 connected=r["id"] in listener.CLIENTS) for r in rows]


@router.post("/api/tg-dialogs/list")
def list_dialogs(payload: dict = Body(...)):
    try:
        acc_id = int(payload.get("account_id") or 0)
        if not acc_id:
            raise DialogsError("Выберите аккаунт.")
        campaign_id = int(payload["campaign_id"]) if payload.get("campaign_id") else None
        with _lock:
            hit = _cache.get(acc_id)
        if payload.get("refresh") or not hit or time.time() - hit["at"] > TTL:
            items = _read_dialogs(acc_id)
            hit = {"at": time.time(), "items": items}
            with _lock:
                _cache[acc_id] = hit
        items = [dict(x) for x in hit["items"]]
        with database.get_conn() as conn:
            _crm_state(conn, items)
        for it in items:
            it["block"] = _block(it, campaign_id)
            c = (it.pop("crm") or [None])[0]
            it["crm_status"] = c["status"] if c else ""
        return {"ok": True, "items": items, "read_at": hit["at"]}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)


@router.post("/api/tg-dialogs/import")
def import_dialogs(payload: dict = Body(...)):
    try:
        acc_id = int(payload.get("account_id") or 0)
        campaign_id = int(payload.get("campaign_id") or 0)
        choices = payload.get("selected") or []
        if not campaign_id:
            raise DialogsError("Не выбрана кампания.")
        if not isinstance(choices, list) or not 1 <= len(choices) <= 500:
            raise DialogsError("Выберите от 1 до 500 человек.")
        with _lock:
            hit = _cache.get(acc_id)
        if not hit:
            raise DialogsError("Список переписок устарел — откройте окно заново.")
        known = {x["tg_user_id"]: x for x in hit["items"]}
        with database.get_conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            camp = conn.execute("SELECT * FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
            if not camp or camp["archived"]:
                raise DialogsError("Кампания не найдена или в архиве.")
            if camp["status"] == "running" and not payload.get("allow_running"):
                raise DialogsError("Кампания сейчас рассылает — подтвердите добавление в окне.")
            tag = (camp["audience_tag"] or "").strip()
            if not tag:
                raise DialogsError("У кампании не задан тег аудитории.")
            added = existing = 0
            skipped = []
            for ch in choices:
                it = known.get(int(ch.get("tg_user_id") or 0))
                if not it:
                    skipped.append({"name": str(ch.get("tg_user_id")), "reason": "нет в списке переписок"})
                    continue
                it = dict(it)
                _crm_state(conn, [it])
                reason = _block(it, campaign_id)
                if reason:
                    skipped.append({"name": it["name"], "reason": reason})
                    continue
                person = str(ch.get("person_name") or "").strip()[:100] or it["first_name"] or None
                if it["crm"]:
                    c = it["crm"][0]
                    conn.execute(
                        "UPDATE contacts SET tags=?, outreach_campaign_id=?, "
                        "tg_user_id=COALESCE(tg_user_id,?), username=COALESCE(NULLIF(username,''),?), "
                        "person_name=COALESCE(?,person_name), has_tg='yes', updated_at=datetime('now') WHERE id=?",
                        (database._merge_tags(c["tags"], tag), campaign_id, it["tg_user_id"],
                         it["username"] or None, person, c["id"]))
                    existing += 1
                else:
                    phone = it["phone"] or None
                    if phone and conn.execute("SELECT 1 FROM contacts WHERE phone=?", (phone,)).fetchone():
                        phone = None      # UNIQUE(phone): номер уже у другой карточки — не дублируем
                    conn.execute(
                        "INSERT INTO contacts (source,tg_user_id,username,phone,name,person_name,tags,"
                        "has_tg,outreach_campaign_id,outreach_account_id) VALUES ('tg_dialogs',?,?,?,?,?,?, 'yes',?,?)",
                        (it["tg_user_id"], it["username"] or None, phone, it["name"] or it["username"],
                         person, tag, campaign_id, acc_id))
                    added += 1
        return {"ok": True, "added": added, "existing": existing, "skipped": skipped}
    except Exception as exc:  # noqa: BLE001
        return _err(exc)
