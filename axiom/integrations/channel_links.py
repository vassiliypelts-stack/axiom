"""Своя ссылка на Telegram-канал «ИИ-Прорыв» (@winresult) у каждой соцсети — чтобы видеть,
какая площадка сколько людей приводит в канал.

Ссылки t.me/+… создаёт бот завода (@vassiliycontent_bot, админ канала) методом
createChatInviteLink с названием «src:<площадка>». Ссылки бессрочные, без лимита,
вступают сразу (без заявок). Сами вступления пишет бот завода (funnel/lead_bot.py,
chat_member) в ~/content-factory/funnel/state/channel_joins.jsonl — отсюда счёт.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import requests

from db import database
from integrations.content_followers import _factory

# Куда ведём из соцсетей: канал ИИ-Прорыв (решение Василия 12.12.2026; не @neiro24x7 из config завода)
CHANNEL = "@winresult"

SOURCES = [("instagram", "Instagram aivassiliy"), ("instagram_real", "Instagram therealvassiliy"), ("instagram_abex", "Instagram abex.kz"),
           ("youtube", "YouTube"), ("tiktok", "TikTok"), ("threads", "Threads"), ("vk", "VK")]


def _ensure(conn) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS channel_source_links ("
                 "source TEXT PRIMARY KEY, link TEXT NOT NULL, name TEXT, chat TEXT, "
                 "created_at TEXT DEFAULT (datetime('now')))")


def _joins_file() -> Path:
    return Path(os.getenv("CONTENT_FACTORY_DIR", "")) / "funnel" / "state" / "channel_joins.jsonl"


def ensure_links() -> dict:
    """Создать недостающие ссылки. Возвращает {площадка: ссылка | ошибка}."""
    cfg, _env, _base = _factory()
    tok, ch = cfg.get("telegram_bot_token"), CHANNEL
    out: dict = {}
    with database.get_conn() as conn:
        _ensure(conn)
        # ссылки на прежний канал (12.12 сначала создавались на @neiro24x7) — забыть
        conn.execute("DELETE FROM channel_source_links WHERE COALESCE(chat,'')<>?", (CHANNEL,))
        have = {r["source"]: r["link"] for r in conn.execute("SELECT source, link FROM channel_source_links")}
        for key, _title in SOURCES:
            if key in have:
                out[key] = have[key]
                continue
            if not (tok and ch):
                out[key] = "нет бота или канала в config.json завода"
                continue
            name = f"src:{key}"
            d = requests.post(f"https://api.telegram.org/bot{tok}/createChatInviteLink",
                              data={"chat_id": ch, "name": name}, timeout=30).json()
            if not d.get("ok"):
                out[key] = f"ошибка: {d.get('description')}"
                continue
            link = d["result"]["invite_link"]
            conn.execute("INSERT INTO channel_source_links (source, link, name, chat) VALUES (?,?,?,?)",
                         (key, link, name, ch))
            out[key] = link
    return out


def summary() -> dict:
    """Ссылки площадок и вступления по ним: всего / в этом месяце / вышли."""
    cfg, _env, _base = _factory()
    with database.get_conn() as conn:
        _ensure(conn)
        links = {r["source"]: dict(r) for r in conn.execute(
            "SELECT * FROM channel_source_links WHERE chat=?", (CHANNEL,))}
    by_link = {v["link"]: k for k, v in links.items()}
    m0 = datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()
    stat = {k: {"joins": 0, "month": 0, "left": 0} for k, _ in SOURCES}
    other = {"joins": 0, "month": 0, "left": 0}
    seen: dict = {}
    f = _joins_file()
    tracking = f.exists()
    if tracking:
        for line in f.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if (e.get("chat") or "").lower() != CHANNEL.lstrip("@").lower():
                continue    # вступления в другие каналы, где бот тоже админ
            uid = e.get("user_id")
            if e.get("event") == "join":
                src = by_link.get(e.get("link") or "") or {f"src:{k}": k for k, _ in SOURCES}.get(e.get("link_name") or "")
                if (uid, src) in seen:      # повторное вступление того же человека не считаем
                    continue
                seen[(uid, src)] = True
                st = stat.get(src, other)
                st["joins"] += 1
                if (e.get("ts") or 0) >= m0:
                    st["month"] += 1
                seen[uid] = src
            elif e.get("event") == "leave" and uid in seen:
                stat.get(seen[uid], other)["left"] += 1
    rows = [{"source": k, "title": t, "link": (links.get(k) or {}).get("link"), **stat[k]} for k, t in SOURCES]
    return {"channel": CHANNEL, "tracking": tracking, "links": rows, "other": other}
