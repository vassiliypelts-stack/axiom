"""Раздел «Контент завод»: текстовые посты (Threads/VK/Telegram) + видео (план).

Текстовый завод читает Google-таблицу проекта Kontent-zavod-traffic-machine
(см. integrations/content_sheet.py) — Axiom здесь только витрина, не источник
правды и не пишет туда. Исключение — «Тренды доноров» (integrations/content_trends.py):
оценка темы и добавление/пауза донора, только по явному нажатию в интерфейсе.

Видео-завод — отдельный подраздел, пока не подключен ни к какому источнику
данных (см. ROADMAP.md, волна «Контент завод»); ручка отдаёт заглушку, чтобы
пункт меню открывался и фронт не падал.
"""
from __future__ import annotations

import asyncio
import os
import json
import re
import subprocess
import sys
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import urlopen

from fastapi import APIRouter, Body, File, Form, UploadFile
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from integrations import content_sheet, content_writer, speech
from integrations import content_trends as content_trends_mod
from integrations import content_carousels
from integrations import content_stories
from integrations import content_resources
from integrations import content_ideas
from integrations import content_autodm
from integrations import content_videos
from integrations import content_video_plan as video_publish_plan
from agent import llm

router = APIRouter()


def _fail(e: Exception, code: int = 400) -> JSONResponse:
    return JSONResponse({"error": str(e)}, status_code=code)


@router.get("/api/content/text/summary")
def content_text_summary() -> JSONResponse:
    try:
        return JSONResponse(content_sheet.summary())
    except content_sheet.ContentSheetError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:  # noqa: BLE001 — таблица недоступна, ключ протух и т.п.
        return JSONResponse({"error": f"Не удалось прочитать таблицу: {e}"}, status_code=502)


# ---------- Охват за месяц для дашборда: цель по контенту (по умолчанию 1 млн) ----------

_REACH_CACHE: dict = {"ts": 0.0, "data": None}


def _reach_items() -> tuple[list, list]:
    """Все публикации контент-завода с датой и просмотрами: ролики (лист РОЛИКИ),
    текстовые посты Threads (МЕТРИКИ), посты/карусели Instagram (ИНСТАГРАМ).
    Одна публикация по ссылке считается один раз. Плюс заявки бота-магнита."""
    items: dict = {}

    def put(link, platform, date, views, extra=None):
        date = (date or "")[:10]
        if not date:
            return
        key = (link or "").split("?")[0].rstrip("/") or f"{platform}|{date}|{len(items)}"
        cur = items.get(key)
        if cur is None or views > cur["views"]:
            items[key] = {"platform": platform, "date": date, "views": int(views or 0), **(extra or {})}

    leads: list = []
    try:
        v = content_videos.summary()
        for x in v.get("videos") or []:
            put(x.get("link"), x.get("platform") or "video", x.get("date"), x.get("просмотры") or 0,
                {k: int(x.get(k) or 0) for k in ("комменты", "со словом", "в директ", "в бота", "подписались")})
        leads = v.get("leads") or []
    except Exception:  # noqa: BLE001 — лист недоступен: считаем по остальным
        pass
    try:
        for x in content_sheet.summary().get("posts") or []:
            put(x.get("link"), x.get("platform") or "threads", x.get("date"), x.get("views") or 0,
                {"комменты": int(x.get("replies") or 0)})
    except Exception:  # noqa: BLE001
        pass
    try:
        for x in content_carousels.summary().get("posts") or []:
            put(x.get("link"), "instagram", x.get("date"), x.get("views") or 0,
                {"комменты": int(x.get("comments") or 0)})
    except Exception:  # noqa: BLE001
        pass
    return list(items.values()), leads


def _ig_compare() -> list:
    """Три Instagram рядом (основной aivassiliy + два для сравнения) за текущий месяц: подписчики, публикации, лайки+комментарии
    (business_discovery), у основного ещё просмотры из листов завода."""
    from integrations import content_followers as cf
    cfg, _env, _base = cf._factory()
    m0 = datetime.now(timezone.utc).date().replace(day=1).isoformat()
    out = []
    for username in (cf.IG_MAIN, cf.IG_REAL, cf.IG_SECOND):
        row = {"username": username, "followers": None, "posts": 0, "likes": 0, "comments": 0, "views": None}
        try:
            bd = cf.ig_discovery(cfg, username) or {}
            row["followers"] = bd.get("followers_count")
            for m in (bd.get("media") or {}).get("data") or []:
                if (m.get("timestamp") or "")[:10] >= m0:
                    row["posts"] += 1
                    row["likes"] += int(m.get("like_count") or 0)
                    row["comments"] += int(m.get("comments_count") or 0)
        except Exception as e:  # noqa: BLE001
            row["error"] = str(e)[:150]
        out.append(row)
    return out


@router.get("/api/content/reach_month")
def content_reach_month(fresh: int = 0) -> JSONResponse:
    """Охват контента за текущий месяц против цели: просмотры публикаций, вышедших
    в этом месяце (по дате публикации), по площадкам и по дням; комментарии,
    кодовое слово, директ, бот, подписки, заявки бота-магнита. Кэш 10 минут —
    таблица Google отвечает секундами."""
    import time as _t
    from datetime import timedelta
    from db import database
    with database.get_conn() as conn:
        goal = int(database.get_setting(conn, "content_reach_goal", "1000000") or 1000000)
    try:
        from integrations import content_followers
        followers = content_followers.summary()
    except Exception as e:  # noqa: BLE001
        followers = {"platforms": [], "total": None, "error": str(e)[:200]}
    c = _REACH_CACHE
    if not fresh and c["data"] and _t.time() - c["ts"] < 600:
        return JSONResponse({**c["data"], "goal": goal, "followers": followers})
    ig_compare = _ig_compare()
    items, leads = _reach_items()
    today = datetime.now(timezone.utc).date()
    m0 = today.replace(day=1)
    pm0 = (m0 - timedelta(days=1)).replace(day=1)
    month = [i for i in items if i["date"] >= m0.isoformat()]
    prev = [i for i in items if pm0.isoformat() <= i["date"] < m0.isoformat()]
    days = [(today - timedelta(days=k)).isoformat() for k in range(29, -1, -1)]
    by_day = {d: 0 for d in days}
    for i in items:
        if i["date"] in by_day:
            by_day[i["date"]] += i["views"]
    plat: dict = {}
    for i in month:
        p = plat.setdefault(i["platform"], {"platform": i["platform"], "posts": 0, "views": 0})
        p["posts"] += 1
        p["views"] += i["views"]
    funnel = {k: sum(i.get(k, 0) for i in month) for k in ("комменты", "со словом", "в директ", "в бота", "подписались")}
    mleads = [x for x in leads if (x.get("date") or "")[:10] >= m0.isoformat()]
    funnel["заявки"] = len(mleads)
    # Лестница покупок — по колонке «Статус» листа ЗАЯВКИ, сумма — «Сумма ₽».
    # Слова в статусе: трипваер / основной / допродажа. Пишет их тот, кто ведёт продажу.
    def _money(v) -> float:
        try:
            return float(re.sub(r"[^0-9.,]", "", str(v or "")).replace(",", ".") or 0)
        except ValueError:
            return 0.0
    ladder = {k: {"n": 0, "sum": 0.0} for k in ("трипваер", "основной", "допродажа")}
    for x in mleads:
        st = f"{x.get('status') or ''} {x.get('step') or ''}".lower()
        for k, words in (("трипваер", ("трипваер", "tripwire", "трип")),
                         ("основной", ("основн", "курс купил", "купил курс")),
                         ("допродажа", ("допрод", "апсейл", "upsell"))):
            if any(w in st for w in words):
                ladder[k]["n"] += 1
                ladder[k]["sum"] += _money(x.get("sum"))
    for r in ig_compare:
        if r["username"] == cf.IG_MAIN:
            r["views"] = sum(i["views"] for i in month if i["platform"] == "instagram")
    data = {"month": m0.isoformat()[:7], "reach": sum(i["views"] for i in month), "posts": len(month),
            "prev_reach": sum(i["views"] for i in prev), "spark": [by_day[d] for d in days],
            "platforms": sorted(plat.values(), key=lambda x: -x["views"]), "funnel": funnel,
            "ladder": ladder, "ig_compare": ig_compare,
            "updated": datetime.now(timezone.utc).isoformat(timespec="minutes")}
    c.update(ts=_t.time(), data=data)
    return JSONResponse({**data, "goal": goal, "followers": followers})


@router.get("/api/content/channel_links")
def content_channel_links() -> JSONResponse:
    """Ссылки на TG-канал по соцсетям и сколько людей пришло по каждой."""
    from integrations import channel_links
    return JSONResponse(channel_links.summary())


@router.post("/api/content/channel_links/create")
def content_channel_links_create() -> JSONResponse:
    """Создать недостающие ссылки (бот завода, createChatInviteLink)."""
    from integrations import channel_links
    return JSONResponse({"ok": True, "result": channel_links.ensure_links(), **channel_links.summary()})


@router.post("/api/content/followers/collect")
def content_followers_collect() -> JSONResponse:
    """Снять подписчиков прямо сейчас (иначе — само раз в день)."""
    from integrations import content_followers
    return JSONResponse({"ok": True, "result": content_followers.collect()})


@router.post("/api/content/reach_goal")
def content_reach_goal(body: dict = Body(default={})) -> JSONResponse:
    from db import database
    try:
        n = int(body.get("goal") or 0)
    except (TypeError, ValueError):
        n = 0
    if n < 1:
        return JSONResponse({"ok": False, "error": "цель — целое число больше нуля"}, status_code=400)
    with database.get_conn() as conn:
        database.set_setting(conn, "content_reach_goal", str(n))
    return JSONResponse({"ok": True, "goal": n})


@router.get("/api/content/text/sources")
def content_text_sources() -> JSONResponse:
    try:
        return JSONResponse(content_sheet.sources())
    except content_sheet.ContentSheetError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": f"Не удалось прочитать таблицу: {e}"}, status_code=502)


@router.get("/api/content/text/trends")
def content_text_trends() -> JSONResponse:
    try:
        return JSONResponse(content_sheet.trends())
    except Exception as e:  # worksheet may not exist before first collector run
        return _fail(e, 502)


@router.get("/api/content/text/plan")
def content_text_plan(weeks: int = 4) -> JSONResponse:
    try:
        return JSONResponse(content_sheet.plan(weeks))
    except Exception as e:
        return _fail(e, 502)


@router.post("/api/content/text/trends/{trend_id}/take")
async def content_text_take_trend(trend_id: str, body: dict = Body(...)) -> JSONResponse:
    """Explicit click: create a draft, then mark this source as taken."""
    try:
        # «Угол» темы придумал дайджест, а не Василий: как его пожелание не передаём,
        # иначе агент снова уведёт пост от хука донора.
        draft = await run_in_threadpool(content_writer.from_source, body.get("title", ""),
            body.get("excerpt", ""), body.get("author", ""), "", body.get("link", ""))
        await run_in_threadpool(content_sheet.mark_trend_taken, trend_id)
        return JSONResponse({"draft": draft})
    except Exception as e:
        return _fail(e, 502)


# ---------- Тренды доноров (видео-завод): лист ТРЕНДЫ + ДОНОРЫ + ПРОГОНЫ ----------

@router.get("/api/content/trends")
def content_trends() -> JSONResponse:
    try:
        return JSONResponse(content_trends_mod.trends())
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.post("/api/content/trends/rate")
def content_trends_rate(body: dict = Body(...)) -> JSONResponse:
    try:
        content_trends_mod.rate(str(body.get("link", "")), str(body.get("rating", "")), body.get("comment"))
        return JSONResponse({"ok": True})
    except ValueError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.get("/api/content/trends/donors")
def content_trends_donors() -> JSONResponse:
    try:
        return JSONResponse(content_trends_mod.donors())
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.post("/api/content/trends/donors")
def content_trends_add_donor(body: dict = Body(...)) -> JSONResponse:
    try:
        content_trends_mod.add_donor(str(body.get("url", "")), str(body.get("platform", "")), str(body.get("note", "")))
        return JSONResponse(content_trends_mod.donors())
    except ValueError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.post("/api/content/trends/donors/status")
def content_trends_donor_status(body: dict = Body(...)) -> JSONResponse:
    try:
        content_trends_mod.set_donor_status(str(body.get("url", "")), str(body.get("status", "")))
        return JSONResponse(content_trends_mod.donors())
    except ValueError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.get("/api/content/trends/thumb")
def content_trends_thumb(u: str = "") -> Response:
    data = content_trends_mod.thumb(u)
    if not data:
        return Response(status_code=404)
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


# ---------- Мои ресурсы: лист РЕСУРСЫ (ссылки на все страницы Василия) ----------

@router.get("/api/content/resources")
def content_resources_list() -> JSONResponse:
    try:
        return JSONResponse(content_resources.resources())
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.post("/api/content/resources")
def content_resources_add(body: dict = Body(...)) -> JSONResponse:
    try:
        content_resources.add(str(body.get("url", "")), str(body.get("title", "")),
                              str(body.get("note", "")))
        return JSONResponse(content_resources.resources())
    except ValueError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.post("/api/content/resources/remove")
def content_resources_remove(body: dict = Body(...)) -> JSONResponse:
    try:
        content_resources.remove(str(body.get("url", "")))
        return JSONResponse(content_resources.resources())
    except ValueError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


# ---------- Автоответы Instagram: листы АВТООТВЕТЫ и ДИРЕКТ (слово → директ → бот) ----------

@router.get("/api/content/autodm")
def content_autodm_summary() -> JSONResponse:
    try:
        return JSONResponse(content_autodm.summary())
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.post("/api/content/autodm")
def content_autodm_save(body: dict = Body(...)) -> JSONResponse:
    try:
        content_autodm.save(str(body.get("word", "")), str(body.get("dm", "")), str(body.get("link", "")),
                            str(body.get("public", "")), str(body.get("note", "")))
        return JSONResponse(content_autodm.summary())
    except ValueError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.post("/api/content/autodm/toggle")
def content_autodm_toggle(body: dict = Body(...)) -> JSONResponse:
    try:
        content_autodm.toggle(str(body.get("word", "")), bool(body.get("on")))
        return JSONResponse(content_autodm.summary())
    except ValueError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


# ---------- Идеи: лист ИДЕИ (ссылки из пульта, очередь на производство) ----------

@router.get("/api/content/ideas")
def content_ideas_list() -> JSONResponse:
    try:
        return JSONResponse(content_ideas.ideas())
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.post("/api/content/ideas/status")
def content_ideas_status(body: dict = Body(...)) -> JSONResponse:
    try:
        content_ideas.set_status(str(body.get("id", "")), str(body.get("status", "")))
        return JSONResponse(content_ideas.ideas())
    except ValueError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.post("/api/content/ideas/donor")
def content_ideas_donor(body: dict = Body(...)) -> JSONResponse:
    try:
        content_ideas.toggle_donor(str(body.get("id", "")))
        return JSONResponse(content_ideas.ideas())
    except ValueError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


# ---------- Сторис контент завод: лист СТОРИС (пишет пульт, цифры — autopost/stories.py) ----------

@router.get("/api/content/stories/summary")
def content_stories_summary() -> JSONResponse:
    try:
        return JSONResponse(content_stories.summary())
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


# ---------- Мои ролики: лист РОЛИКИ (autopost/videos.py) + ЗАЯВКИ ----------

@router.get("/api/content/videos/summary")
def content_videos_summary() -> JSONResponse:
    try:
        return JSONResponse(content_videos.summary())
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.get("/api/content/video/publish-plan")
def content_video_publish_plan() -> JSONResponse:
    """План выхода роликов по аккаунтам (лист ПЛАН-РОЛИКОВ, только чтение)."""
    try:
        return JSONResponse(video_publish_plan.summary())
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.post("/api/content/videos/refresh-ig")
def content_videos_refresh_ig() -> JSONResponse:
    try:
        return JSONResponse({"ok": True, "message": content_videos.refresh_instagram()})
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


# ---------- Карусели контент завод: листы АККАУНТЫ + ИНСТАГРАМ, карусели доноров из ТРЕНДЫ ----------

@router.get("/api/content/carousel/summary")
def content_carousel_summary() -> JSONResponse:
    try:
        return JSONResponse(content_carousels.summary())
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.get("/api/content/carousel/sources")
def content_carousel_sources() -> JSONResponse:
    try:
        return JSONResponse(content_carousels.sources())
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.get("/api/content/carousel/accounts")
def content_carousel_accounts() -> JSONResponse:
    try:
        return JSONResponse(content_carousels.accounts())
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.post("/api/content/carousel/accounts")
def content_carousel_add_account(body: dict = Body(...)) -> JSONResponse:
    try:
        content_carousels.add_account(str(body.get("url", "")), str(body.get("note", "")))
        return JSONResponse(content_carousels.accounts())
    except ValueError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.post("/api/content/carousel/accounts/status")
def content_carousel_account_status(body: dict = Body(...)) -> JSONResponse:
    try:
        content_carousels.set_account_status(str(body.get("url", "")), str(body.get("status", "")))
        return JSONResponse(content_carousels.accounts())
    except ValueError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.post("/api/content/text/write")
async def content_text_write(body: dict = Body(...)) -> JSONResponse:
    """Черновик поста: из находок дайджеста либо из своей мысли."""
    note = (body.get("note") or "").strip()
    idea = (body.get("idea") or "").strip()
    picked = body.get("sources") or []

    jobs = []
    if idea:
        jobs.append(run_in_threadpool(content_writer.from_idea, idea, note))
    for s in picked[:5]:              # больше пяти за раз — это уже не черновик, а поток
        jobs.append(run_in_threadpool(
            content_writer.from_source,
            (s.get("title") or "").strip(),
            (s.get("excerpt") or s.get("text") or "").strip(),
            (s.get("channel") or "").strip(), note,
            (s.get("link") or "").strip()))
    if not jobs:
        return JSONResponse({"error": "Нечего писать: отметьте находки или продиктуйте мысль."},
                            status_code=400)

    try:
        # Первый черновик пишется один: он кладёт правила (около 40 тыс. токенов)
        # в кэш Claude, и остальные читают их в десять раз дешевле. Запусти все
        # разом — каждый заплатил бы за запись кэша сам. Остальные — параллельно:
        # один черновик агент пишет около минуты.
        # Сорвался один — остальные всё равно отдаём, ошибку показываем рядом.
        done = await asyncio.gather(jobs[0], return_exceptions=True)
        if len(jobs) > 1:
            done += await asyncio.gather(*jobs[1:], return_exceptions=True)
        drafts = [d for d in done if not isinstance(d, BaseException)]
        failed = [str(d)[:200] for d in done if isinstance(d, BaseException)]
        if not drafts:
            return JSONResponse({"error": failed[0]}, status_code=502)
        return JSONResponse({"drafts": drafts, "failed": failed})
    except content_writer.WriterError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.post("/api/content/text/shorten")
async def content_text_shorten(body: dict = Body(...)) -> JSONResponse:
    """Ужать черновик до лимита площадки."""
    text = (body.get("text") or "").strip()
    if not text:
        return JSONResponse({"error": "Пустой текст."}, status_code=400)
    try:
        return JSONResponse(await run_in_threadpool(
            content_writer.shorten, text, int(body.get("limit") or 500)))
    except content_writer.WriterError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.post("/api/content/text/transcribe")
async def content_text_transcribe(file: UploadFile = File(...)) -> JSONResponse:
    """Расшифровать надиктованную мысль."""
    try:
        data = await file.read()
        text = await run_in_threadpool(speech.transcribe, data, file.filename or "voice.ogg")
        return JSONResponse({"text": text})
    except speech.SpeechError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.post("/api/content/text/queue")
async def content_text_queue(body: dict = Body(...)) -> JSONResponse:
    """Одобренный черновик — в очередь публикации."""
    try:
        res = await run_in_threadpool(
            content_sheet.add_to_queue,
            body.get("text") or "", (body.get("kind") or "").strip(),
            (body.get("platforms") or "threads,vk,tg").strip(),
            (body.get("image") or "").strip())
        return JSONResponse(res)
    except content_sheet.ContentSheetError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.get("/api/content/text/inbox")
def content_text_inbox() -> JSONResponse:
    """Что Василий прислал боту с телефона и что с этим стало."""
    try:
        return JSONResponse(content_sheet.inbox())
    except content_sheet.ContentSheetError as e:
        return _fail(e)
    except Exception as e:  # noqa: BLE001
        return _fail(e, 502)


@router.get("/api/content/text/images")
def content_text_images() -> JSONResponse:
    """Что лежит в папке с фото — чтобы выбрать картинку, а не вспоминать имя файла."""
    base = os.getenv("CONTENT_FACTORY_DIR", "")
    if not base:
        return JSONResponse({"images": [], "note": "CONTENT_FACTORY_DIR не задан"})
    folder = Path(base) / "autopost" / "images"
    if not folder.exists():
        return JSONResponse({"images": [], "note": f"нет папки {folder}"})
    names = sorted(p.name for p in folder.iterdir()
                   if p.is_file() and p.suffix.lower() in
                   (".jpg", ".jpeg", ".png", ".webp", ".gif"))
    return JSONResponse({"images": names, "folder": str(folder)})


@router.post("/api/content/text/upload_image")
async def content_text_upload_image(file: UploadFile = File(...)) -> JSONResponse:
    """Фото с компьютера — сразу в папку картинок контент-завода."""
    base = os.getenv("CONTENT_FACTORY_DIR", "")
    if not base:
        return JSONResponse({"error": "CONTENT_FACTORY_DIR не задан"}, status_code=400)
    folder = Path(base) / "autopost" / "images"
    folder.mkdir(parents=True, exist_ok=True)

    name = os.path.basename(file.filename or "")
    ext = Path(name).suffix.lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        return JSONResponse({"error": "Только jpg, png, webp или gif."}, status_code=400)

    data = await file.read()
    if len(data) > 15 * 1024 * 1024:
        return JSONResponse({"error": "Файл больше 15 МБ."}, status_code=400)

    # Одноимённый файл не затираем: та картинка может стоять у поста в очереди.
    stem = Path(name).stem or "photo"
    target = folder / f"{stem}{ext}"
    n = 2
    while target.exists():
        target = folder / f"{stem}-{n}{ext}"
        n += 1
    target.write_bytes(data)
    return JSONResponse({"name": target.name})


@router.get("/api/content/video/summary")
def content_video_summary() -> JSONResponse:
    base = _video_factory_dir()
    if base is None:
        return JSONResponse({"not_configured": True, "message": "Задайте VIDEO_FACTORY_DIR в .env Axiom.",
                             "queue": [], "counts": {}, "deepseek_ready": bool(os.getenv("DEEPSEEK_API_KEY"))})
    queue = _read_json(base / "data" / "queue-state.json", {"items": []})
    items = queue.get("items", [])
    counts: dict[str, int] = {}
    for item in items:
        status = str(item.get("status", "unknown"))
        counts[status] = counts.get(status, 0) + 1
    return JSONResponse({"not_configured": False, "base": str(base), "queue": items[-12:][::-1],
                         "counts": counts, "total": len(items),
                         "deepseek_ready": bool(os.getenv("DEEPSEEK_API_KEY")),
                         "editorial_model": os.getenv("DEEPSEEK_EDITORIAL_MODEL", "deepseek-v4-pro")})


@router.post("/api/content/video/upload")
async def content_video_upload(file: UploadFile = File(...), title: str = Form(""), production_id: str = Form("")) -> JSONResponse:
    """Загрузить собственный MP4 в очередь. Публикация здесь невозможна."""
    base = _video_factory_dir()
    if base is None:
        return JSONResponse({"error": "Задайте VIDEO_FACTORY_DIR в .env Axiom."}, status_code=400)
    filename = Path(file.filename or "").name
    if Path(filename).suffix.lower() != ".mp4":
        return JSONResponse({"error": "Загрузите MP4-файл."}, status_code=400)
    if file.content_type and file.content_type not in {"video/mp4", "application/octet-stream"}:
        return JSONResponse({"error": "Поддерживается только видео MP4."}, status_code=400)

    uploads = base / "intake" / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    source_id = f"upload-{uuid.uuid4().hex[:12]}"
    target = uploads / f"{source_id}.mp4"
    try:
        with target.open("wb") as output:
            shutil.copyfileobj(file.file, output, length=1024 * 1024)
        size = target.stat().st_size
        if size == 0:
            target.unlink(missing_ok=True)
            return JSONResponse({"error": "Файл пустой."}, status_code=400)
        if size > 1024 * 1024 * 1024:
            target.unlink(missing_ok=True)
            return JSONResponse({"error": "Для первого запуска лимит файла — 1 ГБ."}, status_code=400)
    finally:
        await file.close()

    path = base / "data" / "queue-state.json"
    queue = _read_json(path, {"next_sequence": 1, "items": []})
    sequence = int(queue.get("next_sequence") or 1)
    production_id = production_id.strip()
    jobs_path = base / "data" / "production-jobs.json"
    jobs = _read_json(jobs_path, {"items": []})
    job = next((x for x in jobs.get("items", []) if x.get("id") == production_id), None) if production_id else None
    if production_id and job is None:
        target.unlink(missing_ok=True)
        return JSONResponse({"error": "Задача на монтаж не найдена."}, status_code=404)
    item = {
        "sequence": sequence,
        "source": "upload",
        "channel": "Оригинальное производство" if job else "Свой ролик",
        "source_id": source_id,
        "source_url": str(job.get("source_url", "")) if job else "",
        "title": (title.strip() or str(job.get("title", "")).strip() or str(job.get("brief", {}).get("topic", "")).strip() or Path(filename).stem),
        "local_path": str(target.relative_to(base)).replace("\\", "/"),
        "status": "rendered",
        "approved": False,
        "published": False,
    }
    if job:
        item["production_id"] = job["id"]
        item["script_id"] = job["script_id"]
        job["status"] = "review_mp4"
        job["queue_sequence"] = sequence
        job["uploaded_at"] = datetime.now(timezone.utc).isoformat()
        _write_json(jobs_path, jobs)
    items = queue.get("items", [])
    items.append(item)
    queue["items"] = items
    queue["next_sequence"] = sequence + 1
    _write_json(path, queue)
    return JSONResponse({"ok": True, "item": item})


@router.get("/api/content/video/sources")
def content_video_sources() -> JSONResponse:
    base = _video_factory_dir()
    if base is None:
        return JSONResponse({"error": "Задайте VIDEO_FACTORY_DIR в .env Axiom."}, status_code=400)
    sources = _read_json(base / "config" / "sources.json", {"youtube_channels": [], "donors": []})
    queue = _read_json(base / "data" / "queue-state.json", {"items": []})
    legacy = [
        {"platform": "youtube", "name": x.get("name", "Без имени"),
         "url": x.get("shorts_url", ""), "daily_limit": x.get("daily_limit", 0),
         "enabled": x.get("enabled", True)}
        for x in sources.get("youtube_channels", [])
    ]
    return JSONResponse({"channels": [*legacy, *sources.get("donors", [])],
                         "donors": queue.get("items", [])[::-1]})


@router.post("/api/content/video/sources")
def content_video_add_source(body: dict = Body(...)) -> JSONResponse:
    """Save a donor account. Adding it does not download or reuse any video."""
    base = _video_factory_dir()
    if base is None:
        return JSONResponse({"error": "Задайте VIDEO_FACTORY_DIR в .env Axiom."}, status_code=400)
    platform = str(body.get("platform", "")).strip().lower()
    name = str(body.get("name", "")).strip()
    url = str(body.get("url", "")).strip()
    if platform not in {"youtube", "instagram"}:
        return JSONResponse({"error": "Выберите YouTube или Instagram."}, status_code=400)
    if not name or not url.startswith(("https://", "http://")):
        return JSONResponse({"error": "Укажите название и корректную ссылку https://."}, status_code=400)
    if platform == "youtube" and "youtube." not in url and "youtu.be" not in url:
        return JSONResponse({"error": "Для YouTube нужна ссылка на YouTube."}, status_code=400)
    if platform == "instagram" and "instagram.com" not in url:
        return JSONResponse({"error": "Для Instagram нужна ссылка на Instagram."}, status_code=400)
    try:
        daily_limit = max(1, min(20, int(body.get("daily_limit", 3))))
    except (TypeError, ValueError):
        daily_limit = 3
    path = base / "config" / "sources.json"
    sources = _read_json(path, {"youtube_channels": [], "donors": []})
    entries = sources.setdefault("donors", [])
    if any(str(x.get("url", "")).rstrip("/") == url.rstrip("/") for x in entries):
        return JSONResponse({"error": "Этот донор уже есть в списке."}, status_code=409)
    item = {"id": f"{platform}-{uuid.uuid4().hex[:10]}", "platform": platform,
            "name": name, "url": url, "daily_limit": daily_limit, "enabled": True}
    entries.append(item)
    _write_json(path, sources)
    return JSONResponse({"ok": True, "item": item})


def _youtube_json(url: str) -> dict:
    """Small dependency-free client for public YouTube Data API reads."""
    try:
        with urlopen(url, timeout=18) as response:  # noqa: S310 -- Google API URL built below
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"YouTube API вернул {exc.code}: {detail}") from exc
    except URLError as exc:
        raise RuntimeError(f"Не удалось соединиться с YouTube API: {exc.reason}") from exc


def _script_section(script: str, heading: str) -> str:
    """Read a bounded editor section from the deliberately headed AI deliverable."""
    marker = r"(?:#+\s*)?(?:\d+\)\s*)?"
    pattern = rf"(?:^|\n)\s*{marker}{re.escape(heading)}\s*[:—-]?\s*(.*?)(?=\n\s*{marker}[А-ЯЁA-Z][А-ЯЁA-Z /_-]{{2,}}\s*[:—-]?|\Z)"
    match = re.search(pattern, script, flags=re.IGNORECASE | re.DOTALL)
    return match.group(1).strip() if match else ""


def _youtube_channel_id(source_url: str, api_key: str) -> str:
    parsed = urlparse(source_url)
    bits = [x for x in parsed.path.split("/") if x]
    if len(bits) >= 2 and bits[0] == "channel":
        return bits[1]
    handle = next((x[1:] for x in bits if x.startswith("@")), "")
    if not handle:
        raise RuntimeError("Для YouTube-радара укажите ссылку вида youtube.com/@имя или /channel/ID.")
    endpoint = "https://www.googleapis.com/youtube/v3/channels?part=contentDetails,snippet&forHandle=" + quote(handle) + "&key=" + quote(api_key)
    items = _youtube_json(endpoint).get("items", [])
    if not items:
        raise RuntimeError("YouTube-канал не найден по этой ссылке.")
    return str(items[0]["id"])


@router.get("/api/content/video/donor-radar")
def content_video_donor_radar(days: int = 7) -> JSONResponse:
    """Return recent public YouTube uploads ranked against the donor's own baseline.

    Instagram deliberately is not scraped: its data needs an authorised Meta connection.
    """
    base = _video_factory_dir()
    if base is None:
        return JSONResponse({"error": "Задайте VIDEO_FACTORY_DIR в .env Axiom."}, status_code=400)
    days = max(1, min(15, int(days)))
    sources = _read_json(base / "config" / "sources.json", {"youtube_channels": [], "donors": []})
    donors = [x for x in sources.get("donors", []) if x.get("enabled", True)]
    donors += [{"platform": "youtube", "name": x.get("name", "Без имени"), "url": x.get("shorts_url", ""), "enabled": x.get("enabled", True)} for x in sources.get("youtube_channels", []) if x.get("enabled", True)]
    api_key = os.getenv("YOUTUBE_DATA_API_KEY", "").strip()
    result: dict = {"period_days": days, "youtube_ready": bool(api_key), "instagram_ready": False,
                    "candidates": [], "warnings": []}
    if any(x.get("platform") == "instagram" for x in donors):
        result["warnings"].append("Instagram: для метрик и свежих Reels подключите профессиональный аккаунт через Meta. Публичные страницы не сканируем.")
    youtube = [x for x in donors if x.get("platform") == "youtube"]
    if youtube and not api_key:
        result["warnings"].append("YouTube: добавьте YOUTUBE_DATA_API_KEY на сервере, чтобы радар получил последние загрузки и публичные метрики.")
        return JSONResponse(result)
    now = datetime.now(timezone.utc)
    for donor in youtube:
        try:
            channel_id = _youtube_channel_id(str(donor.get("url", "")), api_key)
            channel = _youtube_json("https://www.googleapis.com/youtube/v3/channels?part=contentDetails&id=" + quote(channel_id) + "&key=" + quote(api_key))
            uploads = channel.get("items", [])[0]["contentDetails"]["relatedPlaylists"]["uploads"]
            page = _youtube_json("https://www.googleapis.com/youtube/v3/playlistItems?part=snippet,contentDetails&maxResults=12&playlistId=" + quote(uploads) + "&key=" + quote(api_key))
            raw = page.get("items", [])
            ids = [str(x.get("contentDetails", {}).get("videoId", "")) for x in raw if x.get("contentDetails", {}).get("videoId")]
            stats_data = _youtube_json("https://www.googleapis.com/youtube/v3/videos?part=statistics&id=" + quote(",".join(ids)) + "&key=" + quote(api_key)) if ids else {"items": []}
            stats = {str(x["id"]): x.get("statistics", {}) for x in stats_data.get("items", [])}
            all_items = []
            for row in raw:
                snippet = row.get("snippet", {})
                video_id = str(row.get("contentDetails", {}).get("videoId", ""))
                published = snippet.get("publishedAt", "")
                try:
                    published_dt = datetime.fromisoformat(published.replace("Z", "+00:00"))
                except ValueError:
                    continue
                views = int(stats.get(video_id, {}).get("viewCount", 0))
                age_hours = max((now - published_dt).total_seconds() / 3600, 1)
                all_items.append({"video_id": video_id, "title": snippet.get("title", "Без названия"), "url": f"https://www.youtube.com/watch?v={video_id}", "published_at": published, "views": views, "likes": int(stats.get(video_id, {}).get("likeCount", 0)), "age_hours": round(age_hours, 1), "velocity": round(views / age_hours, 1)})
            baseline = median([x["views"] for x in all_items] or [1])
            for x in all_items[:3]:
                age = now - datetime.fromisoformat(x["published_at"].replace("Z", "+00:00"))
                if age.total_seconds() <= days * 86400:
                    x.update({"platform": "youtube", "donor": donor.get("name", "YouTube"), "outlier_score": round(x["views"] / max(baseline, 1), 2), "recommended": False})
                    result["candidates"].append(x)
        except Exception as exc:  # one donor must not break the radar
            result["warnings"].append(f"{donor.get('name', 'YouTube')}: {exc}")
    if result["candidates"]:
        max(result["candidates"], key=lambda x: (x["outlier_score"], x["velocity"]))["recommended"] = True
    return JSONResponse(result)


@router.get("/api/content/video/plan")
def content_video_plan() -> JSONResponse:
    base = _video_factory_dir()
    if base is None:
        return JSONResponse({"error": "Задайте VIDEO_FACTORY_DIR в .env Axiom."}, status_code=400)
    plan = _read_json(base / "data" / "editorial-plan.json", {"items": []})
    return JSONResponse({"items": plan.get("items", [])})


@router.post("/api/content/video/plan")
def content_video_plan_save(body: dict = Body(...)) -> JSONResponse:
    """Save a manually approved production/publication calendar entry."""
    base = _video_factory_dir()
    if base is None:
        return JSONResponse({"error": "Задайте VIDEO_FACTORY_DIR в .env Axiom."}, status_code=400)
    title = str(body.get("title", "")).strip()
    if not title:
        return JSONResponse({"error": "Укажите название материала."}, status_code=400)
    allowed_statuses = {"brief", "production", "review", "scheduled", "published"}
    status = str(body.get("status", "brief"))
    if status not in allowed_statuses:
        return JSONResponse({"error": "Неизвестный статус плана."}, status_code=400)
    path = base / "data" / "editorial-plan.json"
    plan = _read_json(path, {"items": []})
    existing = next((x for x in plan.get("items", []) if str(x.get("id")) == str(body.get("id"))), {})
    item = {
        "id": str(body.get("id") or datetime.now(timezone.utc).strftime("video-%Y%m%d-%H%M%S-%f")),
        "title": title, "platform": str(body.get("platform", "YouTube Shorts")).strip() or "YouTube Shorts",
        "production_date": str(body.get("production_date", "")).strip(),
        "publish_date": str(body.get("publish_date", "")).strip(), "status": status,
        "source_url": str(body.get("source_url", "")).strip(),
        "caption": str(body.get("caption", existing.get("caption", ""))).strip(),
        "destination": str(body.get("destination", existing.get("destination", ""))).strip(),
        "local_path": str(body.get("local_path", existing.get("local_path", ""))).strip(),
        "video_sequence": body.get("video_sequence", existing.get("video_sequence")),
    }
    items = [x for x in plan.get("items", []) if str(x.get("id")) != item["id"]]
    items.append(item)
    path.write_text(json.dumps({"items": items}, ensure_ascii=False, indent=2), encoding="utf-8")
    return JSONResponse({"ok": True, "item": item})


@router.post("/api/content/video/plan/{item_id}/approve")
def content_video_plan_approve(item_id: str) -> JSONResponse:
    """Explicit approval of title/caption before a card enters the publish queue."""
    base = _video_factory_dir()
    if base is None:
        return JSONResponse({"error": "Задайте VIDEO_FACTORY_DIR в .env Axiom."}, status_code=400)
    path = base / "data" / "editorial-plan.json"
    plan = _read_json(path, {"items": []})
    item = next((x for x in plan.get("items", []) if x.get("id") == item_id), None)
    if item is None:
        return JSONResponse({"error": "Карточка публикации не найдена."}, status_code=404)
    if not str(item.get("caption", "")).strip():
        return JSONResponse({"error": "Сначала добавьте описание к ролику."}, status_code=400)
    item["status"] = "scheduled"
    item["approved_at"] = datetime.now(timezone.utc).isoformat()
    _write_json(path, plan)
    return JSONResponse({"ok": True, "item": item})


@router.post("/api/content/video/editorial-pack")
def content_video_editorial_pack(body: dict = Body(...)) -> JSONResponse:
    """Create a local editorial pack. This never calls DeepSeek or publishes a video."""
    base = _video_factory_dir()
    if base is None:
        return JSONResponse({"error": "Задайте VIDEO_FACTORY_DIR в .env Axiom."}, status_code=400)
    required = ("topic", "audience", "goal", "format", "cta")
    brief = {key: str(body.get(key, "")).strip() for key in required}
    missing = [key for key, value in brief.items() if not value]
    if missing:
        return JSONResponse({"error": f"Заполните: {', '.join(missing)}"}, status_code=400)
    source_url = str(body.get("source_url", "")).strip()
    if source_url:
        brief["source_url"] = source_url
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    briefs = base / "intake" / "editorial-briefs"
    briefs.mkdir(parents=True, exist_ok=True)
    brief_path = briefs / f"brief-{stamp}.json"
    brief_path.write_text(json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        result = subprocess.run(
            [sys.executable, "-m", "app.spike.cli", "editorial-pack", str(brief_path), "--output", str(base / "artifacts" / "editorial")],
            cwd=base, capture_output=True, text=True, encoding="utf-8", timeout=20, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return JSONResponse({"error": f"Не удалось собрать пакет: {exc}"}, status_code=502)
    if result.returncode != 0:
        return JSONResponse({"error": result.stderr.strip() or "Сборка пакета завершилась с ошибкой."}, status_code=502)
    manifest = json.loads(result.stdout)
    return JSONResponse({"ok": True, "brief": str(brief_path), "manifest": manifest,
                         "note": "Созданы задания для 11 скиллов. DeepSeek ещё не запускался."})


@router.post("/api/content/video/generate-script")
def content_video_generate_script(body: dict = Body(...)) -> JSONResponse:
    """Explicit paid call: generate a reviewable short-video script, never publish."""
    base = _video_factory_dir()
    if base is None:
        return JSONResponse({"error": "Задайте VIDEO_FACTORY_DIR в .env Axiom."}, status_code=400)
    topic = str(body.get("topic", "")).strip()
    if not topic:
        return JSONResponse({"error": "Укажите тему ролика."}, status_code=400)
    model = os.getenv("DEEPSEEK_EDITORIAL_MODEL", "deepseek:deepseek-chat")
    if ":" not in model:
        model = f"deepseek:{model}"
    if not llm.available(model):
        return JSONResponse({"error": "DeepSeek не подключён: добавьте ключ в .env Axiom."}, status_code=400)
    brief = {key: str(body.get(key, "")).strip() for key in ("topic", "audience", "goal", "format", "cta", "source_url", "donor_analysis")}
    prompt = f"""Создай оригинальный сценарий вертикального ролика на русском. Не копируй источник буквально.
Тема: {brief['topic']}
Аудитория: {brief['audience']}
Цель: {brief['goal']}
Формат: {brief['format']}
CTA: {brief['cta']}
Вывод разбора донора (используй только как механизм, не копируй текст или структуру буквально): {brief['donor_analysis'] or 'нет'}
Верни строго по разделам: 1) ХУК 0–3 сек, 2) СЦЕНАРИЙ ОЗВУЧКИ с таймкодами до 45 сек, 3) МОНТАЖНОЕ ТЗ: AI-аватар, скринкаст, B-roll, субтитры и переходы для каждого блока, 4) ЗАГОЛОВОК, 5) ОПИСАНИЕ для YouTube Shorts и Instagram Reels, 6) ФИНАЛЬНЫЙ CTA, 7) ПЕРВЫЙ ОТВЕТ В ЛС человеку, который написал кодовое слово. Не копируй формулировки источника.
"""
    try:
        script = llm.text(model, system="Ты редактор коротких видео. Пиши конкретно, честно и без обещаний результата.",
                          messages=[{"role": "user", "content": prompt}], max_tokens=1100, timeout=90)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": f"Не удалось получить сценарий: {exc}"}, status_code=502)
    path = base / "data" / "scripts.json"
    saved = _read_json(path, {"items": []})
    item = {"id": f"script-{uuid.uuid4().hex[:12]}", "created_at": datetime.now(timezone.utc).isoformat(),
            "brief": brief, "script": script, "model": model, "status": "review"}
    saved.setdefault("items", []).append(item)
    _write_json(path, saved)
    return JSONResponse({"ok": True, "item": item, "script": script})


@router.post("/api/content/video/analyze-donor")
def content_video_analyze_donor(body: dict = Body(...)) -> JSONResponse:
    """Explicit editorial analysis of a donor link; never downloads or copies it."""
    base = _video_factory_dir()
    if base is None:
        return JSONResponse({"error": "Задайте VIDEO_FACTORY_DIR в .env Axiom."}, status_code=400)
    url = str(body.get("url", "")).strip()
    notes = str(body.get("notes", "")).strip()
    if not url.startswith(("https://", "http://")):
        return JSONResponse({"error": "Добавьте ссылку на конкретный ролик донора."}, status_code=400)
    model = os.getenv("DEEPSEEK_EDITORIAL_MODEL", "deepseek:deepseek-chat")
    if ":" not in model:
        model = f"deepseek:{model}"
    if not llm.available(model):
        return JSONResponse({"error": "DeepSeek не подключён."}, status_code=400)
    prompt = f"""Разбери донорский короткий ролик только по описанию и заметкам ниже. Не выдумывай, что видел ролик; неизвестное помечай «нужна проверка». Не копируй фразы и сценарий.
Ссылка: {url}
Заметки пользователя: {notes or 'нет'}
Верни компактно по разделам: ТЕМА; HOOK первых 3 секунд; СТРУКТУРА удержания; ВИЗУАЛ/МОНТАЖ; CTA/ВОРОНКА; ЧТО БЕРЁМ КАК МЕХАНИКУ; ЧТО НЕЛЬЗЯ КОПИРОВАТЬ; ОРИГИНАЛЬНЫЙ УГОЛ для Axiom."""
    try:
        analysis = llm.text(model, system="Ты редактор-аналитик коротких видео. Анализируй механику, а не копируй чужое произведение.", messages=[{"role": "user", "content": prompt}], max_tokens=1000, timeout=90)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": f"Не удалось разобрать донора: {exc}"}, status_code=502)
    path = base / "data" / "donor-analyses.json"
    saved = _read_json(path, {"items": []})
    item = {"id": f"donor-{uuid.uuid4().hex[:12]}", "created_at": datetime.now(timezone.utc).isoformat(), "url": url, "notes": notes, "analysis": analysis, "model": model}
    saved.setdefault("items", []).append(item)
    _write_json(path, saved)
    return JSONResponse({"ok": True, "item": item})


@router.post("/api/content/video/analyze-donor-file")
async def content_video_analyze_donor_file(file: UploadFile = File(...), source_url: str = Form(""), visual_notes: str = Form("")) -> JSONResponse:
    """Transcribe an authorised donor MP4 before analysis; it never republishes the source."""
    base = _video_factory_dir()
    if base is None:
        return JSONResponse({"error": "Задайте VIDEO_FACTORY_DIR в .env Axiom."}, status_code=400)
    filename = Path(file.filename or "donor.mp4").name
    if Path(filename).suffix.lower() != ".mp4":
        return JSONResponse({"error": "Для фактического разбора загрузите MP4."}, status_code=400)
    incoming = base / "intake" / "donor-analysis"
    incoming.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex[:12]
    video_path = incoming / f"donor-{token}.mp4"
    try:
        with video_path.open("wb") as output:
            shutil.copyfileobj(file.file, output, length=1024 * 1024)
    finally:
        await file.close()
    if not video_path.exists() or video_path.stat().st_size == 0:
        video_path.unlink(missing_ok=True)
        return JSONResponse({"error": "Файл пустой."}, status_code=400)
    if video_path.stat().st_size > 500 * 1024 * 1024:
        video_path.unlink(missing_ok=True)
        return JSONResponse({"error": "Лимит MP4 для разбора — 500 МБ."}, status_code=400)
    transcript_path = base / "artifacts" / "transcripts" / f"donor-{token}.json"
    try:
        result = await run_in_threadpool(subprocess.run,
            [sys.executable, "-m", "app.media.transcribe", str(video_path), str(transcript_path), "--model", "base"],
            cwd=base, capture_output=True, text=True, encoding="utf-8", timeout=600, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return JSONResponse({"error": f"Не удалось запустить расшифровку: {exc}"}, status_code=502)
    if result.returncode != 0 or not transcript_path.exists():
        return JSONResponse({"error": f"Расшифровка не завершилась: {(result.stderr or result.stdout).strip()[-700:]}"}, status_code=502)
    transcript_payload = _read_json(transcript_path, {})
    transcript = " ".join(str(x.get("text", "")).strip() for x in transcript_payload.get("segments", [])).strip()
    if not transcript:
        return JSONResponse({"error": "В речи ролика не найден текст. Добавьте визуальные заметки и разберите ссылкой."}, status_code=400)
    model = os.getenv("DEEPSEEK_EDITORIAL_MODEL", "deepseek:deepseek-chat")
    if ":" not in model:
        model = f"deepseek:{model}"
    if not llm.available(model):
        return JSONResponse({"error": "DeepSeek не подключён."}, status_code=400)
    origin = source_url.strip() or f"локальный MP4: {filename}"
    notes = f"ФАКТИЧЕСКАЯ РАСШИФРОВКА: {transcript}\nВИЗУАЛЬНЫЕ ЗАМЕТКИ: {visual_notes.strip() or 'не добавлены'}"
    prompt = f"""Разбери донорский короткий ролик по фактической расшифровке и визуальным заметкам. Не выдумывай невидимые кадры. Не копируй фразы и сценарий.
Источник: {origin}
{notes}
Верни компактно по разделам: ТЕМА; HOOK первых 3 секунд; СТРУКТУРА удержания; ВИЗУАЛ/МОНТАЖ; CTA/ВОРОНКА; ЧТО БЕРЁМ КАК МЕХАНИКУ; ЧТО НЕЛЬЗЯ КОПИРОВАТЬ; ОРИГИНАЛЬНЫЙ УГОЛ для Axiom."""
    try:
        analysis = await run_in_threadpool(llm.text, model, system="Ты редактор-аналитик коротких видео. Анализируй механику, а не копируй чужое произведение.", messages=[{"role": "user", "content": prompt}], max_tokens=1000, timeout=90)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": f"Не удалось разобрать донора: {exc}"}, status_code=502)
    path = base / "data" / "donor-analyses.json"
    saved = _read_json(path, {"items": []})
    item = {"id": f"donor-{uuid.uuid4().hex[:12]}", "created_at": datetime.now(timezone.utc).isoformat(), "url": source_url.strip(), "notes": visual_notes.strip(), "analysis": analysis, "model": model, "transcript_path": str(transcript_path.relative_to(base)), "transcript": transcript}
    saved.setdefault("items", []).append(item)
    _write_json(path, saved)
    return JSONResponse({"ok": True, "item": item, "analysis": analysis})


@router.get("/api/content/video/donor-analyses")
def content_video_donor_analyses() -> JSONResponse:
    base = _video_factory_dir()
    if base is None:
        return JSONResponse({"error": "Задайте VIDEO_FACTORY_DIR в .env Axiom."}, status_code=400)
    return JSONResponse({"items": _read_json(base / "data" / "donor-analyses.json", {"items": []}).get("items", [])[-12:][::-1]})


@router.get("/api/content/video/scripts")
def content_video_scripts() -> JSONResponse:
    base = _video_factory_dir()
    if base is None:
        return JSONResponse({"error": "Задайте VIDEO_FACTORY_DIR в .env Axiom."}, status_code=400)
    scripts = _read_json(base / "data" / "scripts.json", {"items": []})
    return JSONResponse({"items": scripts.get("items", [])[-20:][::-1]})


@router.get("/api/content/video/production-jobs")
def content_video_production_jobs() -> JSONResponse:
    base = _video_factory_dir()
    if base is None:
        return JSONResponse({"error": "Задайте VIDEO_FACTORY_DIR в .env Axiom."}, status_code=400)
    jobs = _read_json(base / "data" / "production-jobs.json", {"items": []})
    return JSONResponse({"items": jobs.get("items", [])[-20:][::-1]})


@router.post("/api/content/video/scripts/{script_id}/approve-production")
def content_video_approve_script_for_production(script_id: str, body: dict = Body(default={})) -> JSONResponse:
    """Human gate between original editorial output and any montage work."""
    base = _video_factory_dir()
    if base is None:
        return JSONResponse({"error": "Задайте VIDEO_FACTORY_DIR в .env Axiom."}, status_code=400)
    scripts_path = base / "data" / "scripts.json"
    scripts = _read_json(scripts_path, {"items": []})
    script = next((x for x in scripts.get("items", []) if x.get("id") == script_id), None)
    if script is None:
        return JSONResponse({"error": "Сценарий не найден."}, status_code=404)
    jobs_path = base / "data" / "production-jobs.json"
    jobs = _read_json(jobs_path, {"items": []})
    existing = next((x for x in jobs.get("items", []) if x.get("script_id") == script_id), None)
    if existing:
        return JSONResponse({"ok": True, "item": existing, "already_exists": True})
    script["status"] = "approved_for_production"
    script["approved_at"] = datetime.now(timezone.utc).isoformat()
    _write_json(scripts_path, scripts)
    chosen_title = str(body.get("title", "")).strip()
    job = {
        "id": f"production-{uuid.uuid4().hex[:12]}", "script_id": script_id,
        "created_at": datetime.now(timezone.utc).isoformat(), "status": "waiting_mp4",
        "brief": script.get("brief", {}), "script": script.get("script", ""), "title": chosen_title,
        "source_url": script.get("brief", {}).get("source_url", ""),
    }
    jobs.setdefault("items", []).append(job)
    _write_json(jobs_path, jobs)
    return JSONResponse({"ok": True, "item": job})


@router.post("/api/content/video/queue/{sequence}/approve")
def content_video_approve(sequence: int) -> JSONResponse:
    """Explicit human approval. It never sends video to a social network."""
    base = _video_factory_dir()
    if base is None:
        return JSONResponse({"error": "Задайте VIDEO_FACTORY_DIR в .env Axiom."}, status_code=400)
    path = base / "data" / "queue-state.json"
    queue = _read_json(path, {"items": []})
    for item in queue.get("items", []):
        if int(item.get("sequence", -1)) == sequence:
            if not item.get("local_path"):
                return JSONResponse({"error": "Сначала загрузите готовый MP4 ролик."}, status_code=400)
            item["approved"] = True
            item["status"] = "approved"
            _write_json(path, queue)
            return JSONResponse({"ok": True, "item": item})
    return JSONResponse({"error": "Ролик не найден."}, status_code=404)


@router.post("/api/content/video/queue/{sequence}/prepare-publish")
def content_video_prepare_publish(sequence: int) -> JSONResponse:
    """Create editable publication cards; never uploads to social platforms."""
    base = _video_factory_dir()
    if base is None:
        return JSONResponse({"error": "Задайте VIDEO_FACTORY_DIR в .env Axiom."}, status_code=400)
    queue = _read_json(base / "data" / "queue-state.json", {"items": []})
    video = next((x for x in queue.get("items", []) if int(x.get("sequence", -1)) == sequence), None)
    if not video or not video.get("approved") or not video.get("local_path"):
        return JSONResponse({"error": "Нужен одобренный загруженный MP4."}, status_code=400)
    path = base / "data" / "editorial-plan.json"
    plan = _read_json(path, {"items": []})
    title = str(video.get("title") or "Новый ролик")
    script = ""
    if video.get("production_id"):
        jobs = _read_json(base / "data" / "production-jobs.json", {"items": []})
        job = next((x for x in jobs.get("items", []) if x.get("id") == video.get("production_id")), {})
        script = str(job.get("script", ""))
    generated_title = _script_section(script, "ЗАГОЛОВОК")
    generated_caption = _script_section(script, "ОПИСАНИЕ")
    if generated_title:
        title = generated_title.splitlines()[0][:120]
    caption = generated_caption or f"{title}\n\nНапиши «КЛУБ» в комментариях — пришлю видео с AI-клубом изнутри."
    created = []
    for platform in ("YouTube Shorts", "Instagram Reels"):
        if any(int(x.get("video_sequence", -1)) == sequence and x.get("platform") == platform for x in plan.get("items", [])):
            continue
        card = {"id": f"publish-{uuid.uuid4().hex[:12]}", "video_sequence": sequence, "title": title,
                "caption": caption, "platform": platform, "production_date": "", "publish_date": "",
                "status": "review", "source_url": "", "local_path": video["local_path"],
                "destination": "https://studio.youtube.com/" if platform == "YouTube Shorts" else "https://www.instagram.com/"}
        plan.setdefault("items", []).append(card)
        created.append(card)
    _write_json(path, plan)
    return JSONResponse({"ok": True, "items": created})


def _video_factory_dir() -> Path | None:
    value = os.getenv("VIDEO_FACTORY_DIR", "").strip()
    if not value:
        return None
    path = Path(value).expanduser()
    return path if path.exists() else None


def _read_json(path: Path, fallback: dict) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else fallback
    except (OSError, json.JSONDecodeError):
        return fallback


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)
