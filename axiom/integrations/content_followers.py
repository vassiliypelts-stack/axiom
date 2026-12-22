"""Подписчики площадок контент-завода — снимок раз в день в таблицу content_followers.

Источники бесплатные, официальные API, ключи — те же, что у самого завода
(CONTENT_FACTORY_DIR/autopost/config.json и .env):
  instagram — Graph API, поле followers_count аккаунта (токен страницы Meta);
  threads   — Threads API, метрика followers_count (threads_access_token);
  youtube   — YouTube Data API, statistics.subscriberCount (ключ или служебный аккаунт Google);
  telegram  — Bot API getChatMemberCount канала (бот завода, который туда постит);
  vk        — groups.getById с members_count (токен группы).
Площадка, которая не ответила, просто пропускается: остальные снимаются.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import requests

from db import database

YT_CHANNEL = "UCslPOOZ3ThXFUFcIiNFKcEg"   # @therealvassiliy — основной канал (решение Василия 12.12.2026)
IG_MAIN = "aivassiliy"                    # основной Instagram (решение Василия 22.12.2026)
IG_REAL = "therealvassiliy"               # прежний основной — оставлен для сравнения (токен Meta от него)
IG_SECOND = "abex.kz"                     # второй Instagram для сравнения
TIMEOUT = 30


def _factory() -> tuple[dict, dict, Path]:
    base = Path(os.getenv("CONTENT_FACTORY_DIR", ""))
    cfg, env = {}, {}
    try:
        cfg = json.loads((base / "autopost" / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    try:
        for line in (base / ".env").read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"')
    except OSError:
        pass
    return cfg, env, base


def _instagram(cfg: dict, env: dict, base: Path) -> int | None:
    """Основной Instagram (aivassiliy): подписчики через business_discovery токеном therealvassiliy."""
    bd = ig_discovery(cfg, IG_MAIN, media=1)
    return int(bd["followers_count"]) if bd and "followers_count" in bd else None


def _instagram_real(cfg: dict, env: dict, base: Path) -> int | None:
    if not (cfg.get("meta_ig_user_id") and cfg.get("meta_page_token")):
        return None
    ver = cfg.get("meta_graph_version") or "v27.0"
    d = requests.get(f"https://graph.facebook.com/{ver}/{cfg['meta_ig_user_id']}",
                     params={"fields": "followers_count", "access_token": cfg["meta_page_token"]},
                     timeout=TIMEOUT).json()
    return int(d["followers_count"]) if "followers_count" in d else None


def ig_discovery(cfg: dict, username: str, media: int = 50) -> dict | None:
    """Чужой (или свой второй) бизнес-аккаунт Instagram через business_discovery токеном
    основного: подписчики, публикации, лайки и комментарии. Просмотров API не даёт."""
    if not (cfg.get("meta_ig_user_id") and cfg.get("meta_page_token")):
        return None
    ver = cfg.get("meta_graph_version") or "v27.0"
    fields = (f"business_discovery.username({username}){{username,name,followers_count,media_count,"
              f"media.limit({media}){{timestamp,like_count,comments_count,media_type,permalink}}}}")
    d = requests.get(f"https://graph.facebook.com/{ver}/{cfg['meta_ig_user_id']}",
                     params={"fields": fields, "access_token": cfg["meta_page_token"]},
                     timeout=TIMEOUT).json()
    return d.get("business_discovery")


def _instagram_abex(cfg: dict, env: dict, base: Path) -> int | None:
    bd = ig_discovery(cfg, IG_SECOND, media=1)
    return int(bd["followers_count"]) if bd and "followers_count" in bd else None


def _threads(cfg: dict, env: dict, base: Path) -> int | None:
    tok = cfg.get("threads_access_token")
    if not tok:
        return None
    d = requests.get("https://graph.threads.net/v1.0/me/threads_insights",
                     params={"metric": "followers_count", "access_token": tok}, timeout=TIMEOUT).json()
    for m in d.get("data") or []:
        if m.get("name") == "followers_count":
            tv = m.get("total_value") or {}
            if "value" in tv:
                return int(tv["value"])
            vals = m.get("values") or []
            if vals:
                return int(vals[-1].get("value") or 0)
    return None


def _youtube(cfg: dict, env: dict, base: Path) -> int | None:
    s = requests.Session()
    key = (os.getenv("YOUTUBE_API_KEY") or env.get("YOUTUBE_API_KEY") or "").strip()
    if key:
        s.params = {"key": key}
    else:
        from google.auth.transport.requests import Request
        from google.oauth2.service_account import Credentials
        path = next((x for x in (base / "autopost" / "google_service.json", base / "google_service.json")
                     if x.exists()), None)
        if path is None:
            return None
        creds = Credentials.from_service_account_file(
            str(path), scopes=["https://www.googleapis.com/auth/youtube.readonly"])
        creds.refresh(Request())
        s.headers["Authorization"] = "Bearer " + creds.token
    d = s.get("https://www.googleapis.com/youtube/v3/channels",
              params={"part": "statistics", "id": cfg.get("youtube_channel_id") or YT_CHANNEL},
              timeout=TIMEOUT).json()
    items = d.get("items") or []
    st = (items[0].get("statistics") or {}) if items else {}
    return int(st["subscriberCount"]) if st.get("subscriberCount") is not None else None


def _telegram(cfg: dict, env: dict, base: Path) -> int | None:
    from integrations.channel_links import CHANNEL
    tok, ch = cfg.get("telegram_bot_token"), CHANNEL   # канал ИИ-Прорыв
    if not (tok and ch):
        return None
    d = requests.get(f"https://api.telegram.org/bot{tok}/getChatMemberCount",
                     params={"chat_id": ch}, timeout=TIMEOUT).json()
    return int(d["result"]) if d.get("ok") else None


def _vk(cfg: dict, env: dict, base: Path) -> int | None:
    tok, gid = cfg.get("vk_group_token"), cfg.get("vk_group_id")
    if not (tok and gid):
        return None
    d = requests.get("https://api.vk.com/method/groups.getById",
                     params={"group_id": str(gid).lstrip("-"), "fields": "members_count",
                             "access_token": tok, "v": "5.199"}, timeout=TIMEOUT).json()
    r = d.get("response")
    groups = r.get("groups") if isinstance(r, dict) else r
    if groups and groups[0].get("members_count") is not None:
        return int(groups[0]["members_count"])
    return None


TIKTOK = "therealvassiliy"


def _tiktok(cfg: dict, env: dict, base: Path) -> int | None:
    """Публичная страница профиля: в ней JSON с followerCount (без входа и ключей)."""
    import re as _re
    r = requests.get(f"https://www.tiktok.com/@{TIKTOK}", timeout=TIMEOUT, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"})
    m = _re.search(r'"followerCount":(\d+)', r.text)
    return int(m.group(1)) if m else None


SOURCES = {"instagram": _instagram, "instagram_real": _instagram_real, "tiktok": _tiktok, "instagram_abex": _instagram_abex, "threads": _threads, "youtube": _youtube,
           "telegram": _telegram, "vk": _vk}


def _ensure(conn) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS content_followers ("
                 "day TEXT NOT NULL, platform TEXT NOT NULL, n INTEGER, "
                 "ts TEXT DEFAULT (datetime('now')), PRIMARY KEY(day, platform))")
    # 22.12.2026: «instagram» теперь aivassiliy; прежняя история (therealvassiliy) переезжает в instagram_real
    if not conn.execute("SELECT 1 FROM content_followers WHERE platform='instagram_real' LIMIT 1").fetchone():
        conn.execute("UPDATE content_followers SET platform='instagram_real' WHERE platform='instagram'")


def collect() -> dict:
    """Снять подписчиков сейчас и записать за сегодня (UTC). Возвращает {площадка: число|ошибка}."""
    cfg, env, base = _factory()
    day = datetime.now(timezone.utc).date().isoformat()
    out: dict = {}
    for name, fn in SOURCES.items():
        try:
            n = fn(cfg, env, base)
        except Exception as e:  # noqa: BLE001 — одна площадка не должна мешать остальным
            out[name] = f"ошибка: {e}"[:200]
            continue
        if n is None:
            out[name] = "нет данных"
            continue
        out[name] = n
    with database.get_conn() as conn:
        _ensure(conn)
        for name, n in out.items():
            if isinstance(n, int):
                conn.execute("INSERT INTO content_followers (day, platform, n) VALUES (?,?,?) "
                             "ON CONFLICT(day, platform) DO UPDATE SET n=excluded.n, ts=datetime('now')",
                             (day, name, n))
    return out


def tick() -> None:
    """Раз в день: если за сегодня снимка ещё нет — снять."""
    day = datetime.now(timezone.utc).date().isoformat()
    with database.get_conn() as conn:
        _ensure(conn)
        have = conn.execute("SELECT COUNT(*) c FROM content_followers WHERE day=?", (day,)).fetchone()["c"]
    if not have:
        collect()


def summary() -> dict:
    """Сейчас / на начало месяца / прирост по площадкам и итого, плюс 30 дней итога для линии."""
    with database.get_conn() as conn:
        _ensure(conn)
        rows = conn.execute("SELECT day, platform, n FROM content_followers ORDER BY day").fetchall()
    if not rows:
        return {"platforms": [], "total": None}
    m0 = datetime.now(timezone.utc).date().replace(day=1).isoformat()
    per: dict = {}
    for r in rows:
        p = per.setdefault(r["platform"], {"platform": r["platform"], "now": None, "start": None, "since": None})
        p["now"] = r["n"]
        if p["start"] is None and r["day"] >= m0:
            p["start"], p["since"] = r["n"], r["day"]
    for p in per.values():
        if p["start"] is None:   # в этом месяце снимков нет — берём последний
            p["start"], p["since"] = p["now"], None
        p["delta"] = (p["now"] or 0) - (p["start"] or 0)
    days = sorted({r["day"] for r in rows})[-30:]
    last: dict = {}
    by_day = {}
    for r in rows:
        last[r["platform"]] = r["n"]
        by_day[r["day"]] = sum(last.values())
    plats = sorted(per.values(), key=lambda x: -(x["now"] or 0))
    return {"platforms": plats, "total": sum(p["now"] or 0 for p in plats),
            "delta": sum(p["delta"] for p in plats),
            "since": min((p["since"] for p in plats if p["since"]), default=None),
            "spark": [by_day[d] for d in days]}
