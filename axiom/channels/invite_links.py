"""Личная пригласительная ссылка в сообщество «Прогрессивные» у каждого аккаунта.

Зачем. Набор в сообщество идёт обычной кампанией: аккаунт пишет человеку, а
заинтересовавшемуся даёт ссылку (или она стоит у аккаунта в био). Чтобы видеть, какой
аккаунт реально приводит людей, у каждого своя ссылка t.me/+…: её создаёт бот-админ
сообщества (@progressive_global_bot, createChatInviteLink с названием «a<id> <аккаунт>»).
Бот пишет каждое вступление с использованной ссылкой в ~/progbot/joins.jsonl — отсюда
счёт «вступили по ссылке» у аккаунта.

Подстановка. В шаблоне первого сообщения и в сценарии агента кампании {ссылка} /
{invite} / {приглашение} заменяется ссылкой ТОГО аккаунта, который пишет (fill()).

Статистика в «Активности»:
  • invite_join — вступление в сообщество по ссылке аккаунта (account_activity, src=progbot);
  • my_story_views — прирост просмотров сторис аккаунта (account_activity, src=tgstats);
  • друзей в записной книжке, сторис сейчас, просмотров — снимок в account_tg_stats.
Книжку и сторис читаем клиентами СЛУШАТЕЛЯ (своих сессий не поднимаем), раз в 6 часов.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from db import database

PUBLIC_LINK = "https://t.me/progressive_global"
TOKEN_PATH = os.path.expanduser("~/.progbot_token")
BOT_DIR = os.path.expanduser("~/progbot")
JOINS_PATH = os.path.join(BOT_DIR, "joins.jsonl")
PLACEHOLDERS = ("ссылка", "invite", "приглашение")

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS account_invite_links (
        account_id  INTEGER PRIMARY KEY,
        link        TEXT NOT NULL,
        link_name   TEXT,
        created_at  TEXT DEFAULT (datetime('now'))
    )""",
    """CREATE TABLE IF NOT EXISTS invite_joins (
        user_id     INTEGER NOT NULL,
        link        TEXT NOT NULL,
        account_id  INTEGER,
        username    TEXT,
        name        TEXT,
        ts          TEXT,
        UNIQUE(user_id, link)
    )""",
    """CREATE TABLE IF NOT EXISTS account_tg_stats (
        account_id     INTEGER PRIMARY KEY,
        book_contacts  INTEGER,
        stories_active INTEGER,
        story_views    INTEGER,
        updated_at     TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS account_story_views (
        account_id  INTEGER NOT NULL,
        story_id    INTEGER NOT NULL,
        views       INTEGER DEFAULT 0,
        posted_at   TEXT,
        PRIMARY KEY (account_id, story_id)
    )""",
]

_last = {"links": 0.0, "joins": 0.0, "stats": 0.0}
LINKS_EVERY, JOINS_EVERY, STATS_EVERY = 3600, 300, 6 * 3600


def ensure(conn) -> None:
    for s in SCHEMA:
        conn.execute(s)


def _log(s: str) -> None:
    print(f"[invite_links] {s}", flush=True)


class BotFlood(RuntimeError):
    """Bot API ответил 429: ждать retry_after секунд."""
    def __init__(self, retry_after: int):
        super().__init__(f"429, ждать {retry_after} с")
        self.retry_after = retry_after


def _bot(method: str, **params):
    token = open(TOKEN_PATH).read().strip()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(params).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            res = json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            res = json.loads(e.read())
        except ValueError:
            raise RuntimeError(str(e)) from e
    if not res.get("ok"):
        ra = (res.get("parameters") or {}).get("retry_after")
        if ra:
            raise BotFlood(int(ra))
        raise RuntimeError(res.get("description"))
    return res["result"]


def _chat_id() -> int:
    return int(json.load(open(os.path.join(BOT_DIR, "config.json"), encoding="utf-8"))["chat_id"])


def available() -> bool:
    """Есть ли на этой машине бот сообщества (на сервере — да, локально — нет)."""
    return os.path.exists(TOKEN_PATH) and os.path.exists(os.path.join(BOT_DIR, "config.json"))


# ------------------------------------------------------------------ ссылки -----
def ensure_links(only_ids: list[int] | None = None, budget_sec: int = 900) -> int:
    """Создать ссылку каждому живому аккаунту, у которого её ещё нет. Возвращает, сколько создано.
    Сначала — аккаунты, стоящие в кампаниях. Telegram пускает ~20 ссылок подряд, дальше 429
    с паузой: выжидаем её, пока укладываемся в budget_sec, остальное доделает следующий тик."""
    if not available():
        return 0
    with database.get_conn() as conn:
        ensure(conn)
        sql = ("SELECT a.id, a.label, a.tg_name, a.phone FROM accounts a "
               "LEFT JOIN account_invite_links l ON l.account_id=a.id "
               "WHERE l.account_id IS NULL AND COALESCE(a.status,'')<>'archived'")
        order = (" ORDER BY (a.id IN (SELECT account_id FROM campaign_accounts)) DESC, "
                 "a.status='active' DESC, a.id")
        params: list = []
        if only_ids:
            sql += f" AND a.id IN ({','.join('?' * len(only_ids))})"
            params = list(only_ids)
        rows = conn.execute(sql + order, params).fetchall()
    chat, made, t0 = _chat_id(), 0, time.time()
    for a in rows:
        name = f"a{a['id']} {a['label'] or a['tg_name'] or a['phone'] or ''}".strip()[:32]
        res = None
        for _ in range(3):
            try:
                res = _bot("createChatInviteLink", chat_id=chat, name=name)
                break
            except BotFlood as e:
                if time.time() - t0 + e.retry_after > budget_sec:
                    _log(f"429, пауза {e.retry_after} с не влезает — остальное в следующий раз")
                    _log(f"создано ссылок: {made}")
                    return made
                time.sleep(e.retry_after + 1)
            except Exception as e:  # noqa: BLE001
                _log(f"ссылка для #{a['id']} не создана: {e}")
                break
        if res is None:
            continue
        with database.get_conn() as conn:
            conn.execute("INSERT OR REPLACE INTO account_invite_links (account_id, link, link_name) "
                         "VALUES (?,?,?)", (a["id"], res["invite_link"], name))
        made += 1
        time.sleep(1.2)                       # Bot API не любит очередь без пауз
    if made:
        _log(f"создано ссылок: {made}")
    return made


def link_for(acc_id: int | None) -> str:
    """Личная ссылка аккаунта; нет своей — общая публичная (чтобы {ссылка} не ушла скобками)."""
    if acc_id:
        try:
            with database.get_conn() as conn:
                ensure(conn)
                r = conn.execute("SELECT link FROM account_invite_links WHERE account_id=?",
                                 (acc_id,)).fetchone()
            if r:
                return r["link"]
        except Exception:  # noqa: BLE001
            pass
    return PUBLIC_LINK


def fill(text: str | None, acc_id: int | None) -> str | None:
    """{ссылка}/{invite}/{приглашение} → ссылка аккаунта. Без плейсхолдера текст не трогаем."""
    if not text or "{" not in text:
        return text
    low = text.lower()
    if not any("{" + p + "}" in low for p in PLACEHOLDERS):
        return text
    link = link_for(acc_id)
    import re
    return re.sub(r"\{\s*(" + "|".join(PLACEHOLDERS) + r")\s*\}", link, text, flags=re.I)


def account_of_client(client) -> int | None:
    try:
        from channels import listener
        for acc_id, c in listener.CLIENTS.items():
            if c is client:
                return acc_id
    except Exception:  # noqa: BLE001
        pass
    return None


# ------------------------------------------------------------------ био -----
BIO_DEFAULT = "Клуб предпринимателей «Прогрессивные» 👉 {ссылка}"
BIO_MAX = 70                                   # лимит био без Premium


def bio_text(template: str | None, acc_id: int) -> str:
    """Шаблон био → текст с личной ссылкой аккаунта (без https://, чтобы влезть в 70 знаков)."""
    link = link_for(acc_id).replace("https://", "")
    import re
    return re.sub(r"\{\s*(" + "|".join(PLACEHOLDERS) + r")\s*\}", link,
                  (template or BIO_DEFAULT).strip(), flags=re.I)


async def _set_about(client, about: str) -> None:
    from telethon.tl.functions.account import UpdateProfileRequest
    await client(UpdateProfileRequest(about=about))


def set_bio(acc_ids: list[int], template: str | None = None) -> list[dict]:
    """Поставить в био аккаунтов описание с ЛИЧНОЙ ссылкой. Ходит клиентами слушателя.
    Текст пишем и в accounts.description: из него прогрев берёт био, иначе при
    «перезаполнить профиль» ссылка пропала бы."""
    from channels import listener
    ensure_links(acc_ids)
    out = []
    for acc_id in acc_ids:
        about = bio_text(template, acc_id)
        if len(about) > BIO_MAX:
            out.append({"id": acc_id, "ok": False, "error": f"{len(about)} знаков, а можно {BIO_MAX}: {about}"})
            continue
        if "progressive_global" in about and link_for(acc_id) == PUBLIC_LINK:
            out.append({"id": acc_id, "ok": False, "error": "у аккаунта ещё нет личной ссылки"})
            continue
        client = listener.CLIENTS.get(acc_id)
        if client is None or listener._LOOP is None:
            out.append({"id": acc_id, "ok": False, "error": "аккаунт не подключён слушателем"})
            continue
        try:
            asyncio.run_coroutine_threadsafe(_set_about(client, about), listener._LOOP).result(timeout=60)
        except Exception as e:  # noqa: BLE001
            out.append({"id": acc_id, "ok": False, "error": f"{type(e).__name__}: {e}"})
            continue
        with database.get_conn() as conn:
            conn.execute("UPDATE accounts SET description=? WHERE id=?", (about, acc_id))
        out.append({"id": acc_id, "ok": True, "bio": about})
        time.sleep(4)
    _log(f"био: поставлено {sum(1 for r in out if r['ok'])} из {len(out)}")
    return out


# ------------------------------------------------------------- вступления -----
def _utc(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def sync_joins() -> int:
    """joins.jsonl бота → invite_joins + account_activity(invite_join). Возвращает новых."""
    if not os.path.exists(JOINS_PATH):
        return 0
    with database.get_conn() as conn:
        ensure(conn)
        by_link = {r["link"]: r["account_id"] for r in conn.execute(
            "SELECT link, account_id FROM account_invite_links")}
        new = 0
        for line in open(JOINS_PATH, encoding="utf-8"):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            link = r.get("link")
            if not link or link not in by_link:
                continue
            acc = by_link[link]
            cur = conn.execute(
                "INSERT OR IGNORE INTO invite_joins (user_id, link, account_id, username, name, ts) "
                "VALUES (?,?,?,?,?,?)",
                (r["user_id"], link, acc, r.get("username"), r.get("name"), _utc(r["ts"])))
            if cur.rowcount:
                who = (r.get("name") or "") + (f" @{r['username']}" if r.get("username") else "")
                conn.execute(
                    "INSERT INTO account_activity (account_id, kind, n, detail, src, ts) "
                    "VALUES (?, 'invite_join', 1, ?, 'progbot', ?)",
                    (acc, f"вступил в «Прогрессивные»: {who.strip()}", _utc(r["ts"])))
                new += 1
    if new:
        _log(f"новых вступлений по ссылкам: {new}")
    return new


# ------------------------------------------------- книжка и просмотры сторис -----
async def _tg_stats(client) -> tuple[int, list[tuple[int, int, str]]]:
    from telethon.tl.functions.contacts import GetContactsRequest
    from telethon.tl.functions.stories import GetPeerStoriesRequest
    book = await client(GetContactsRequest(hash=0))
    n_book = len(getattr(book, "contacts", None) or [])
    st = await client(GetPeerStoriesRequest(peer="me"))
    stories = []
    for s in (getattr(st.stories, "stories", None) or []):
        views = getattr(getattr(s, "views", None), "views_count", None)
        if views is None:
            continue
        date = getattr(s, "date", None)
        stories.append((s.id, int(views), date.strftime("%Y-%m-%d %H:%M:%S") if date else ""))
    return n_book, stories


def _mark_frozen(acc_id: int, frozen: bool) -> None:
    """Заморозку видно и без попытки рассылки: сторис-метод замороженному недоступен.
    frozen_at — то же поле, по которому campaign_send не берёт номер в холодную и
    пульт рисует «❄️ ЗАМОРОЖЕН». Метод прошёл у ранее замороженного — номер разморозили."""
    with database.get_conn() as conn:
        r = conn.execute("SELECT label, frozen_at FROM accounts WHERE id=?", (acc_id,)).fetchone()
        if not r:
            return
        if frozen:
            conn.execute("UPDATE accounts SET frozen_at=datetime('now') WHERE id=?", (acc_id,))
            if not r["frozen_at"]:
                database.add_event(conn, "ban", f"❄️ Заморожен Telegram: «{r['label']}»",
                                   "Telegram ограничил номер: писать новым людям, вступать в группы и "
                                   "выкладывать сторис нельзя. Из холодной рассылки выведен. Разморозка — "
                                   "апелляцией в самом Telegram или через @SpamBot.",
                                   level="warn", account_id=acc_id)
        elif r["frozen_at"]:
            conn.execute("UPDATE accounts SET frozen_at=NULL, freeze_since=NULL, freeze_until=NULL, "
                         "appeal_sent_at=NULL WHERE id=?", (acc_id,))
            database.add_event(conn, "account", f"✅ Разморожен: «{r['label']}»",
                               "Telegram снова пускает номер к закрытым для замороженных методам.",
                               level="good", account_id=acc_id)


async def _freeze_dates(client) -> dict:
    from telethon.tl.functions.help import GetAppConfigRequest
    cfg = await client(GetAppConfigRequest(hash=0))
    out = {}
    for item in getattr(getattr(cfg, "config", None), "value", None) or []:
        if item.key in ("freeze_since_date", "freeze_until_date"):
            ts = int(getattr(item.value, "value", 0) or 0)
            if ts > 0:
                out[item.key] = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return out


def _sync_freeze_dates(acc_id: int, client) -> None:
    """Когда Telegram заморозил номер и когда удалит. Не прислал дату — оставляем как было:
    пульт честно напишет «дата неизвестна», сами её не вычисляем."""
    from channels import listener
    try:
        d = asyncio.run_coroutine_threadsafe(_freeze_dates(client), listener._LOOP).result(timeout=30)
    except Exception as e:  # noqa: BLE001
        _log(f"#{acc_id}: даты заморозки не прочитаны: {type(e).__name__}: {e}")
        return
    if not d.get("freeze_until_date"):
        _log(f"#{acc_id}: Telegram не прислал дату удаления замороженного номера")
    with database.get_conn() as conn:
        conn.execute("UPDATE accounts SET freeze_since=COALESCE(?, freeze_since), "
                     "freeze_until=COALESCE(?, freeze_until) WHERE id=?",
                     (d.get("freeze_since_date"), d.get("freeze_until_date"), acc_id))


def sync_tg_stats() -> int:
    """По каждому подключённому аккаунту: друзей в книжке, сторис и их просмотры."""
    from channels import listener
    if listener._LOOP is None:
        return 0
    done = 0
    for acc_id, client in list(listener.CLIENTS.items()):
        try:
            fut = asyncio.run_coroutine_threadsafe(_tg_stats(client), listener._LOOP)
            n_book, stories = fut.result(timeout=60)
        except Exception as e:  # noqa: BLE001
            from channels.antiban import classify_error
            if classify_error(e) == "frozen":
                _mark_frozen(acc_id, True)
                _sync_freeze_dates(acc_id, client)
            else:
                _log(f"#{acc_id}: книжка/сторис не прочитаны: {type(e).__name__}: {e}")
            continue
        _mark_frozen(acc_id, False)
        now = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
        with database.get_conn() as conn:
            ensure(conn)
            gained = 0
            for sid, views, posted in stories:
                old = conn.execute("SELECT views FROM account_story_views WHERE account_id=? AND story_id=?",
                                   (acc_id, sid)).fetchone()
                delta = views - (old["views"] if old else 0)
                conn.execute("INSERT OR REPLACE INTO account_story_views (account_id, story_id, views, posted_at) "
                             "VALUES (?,?,?,?)", (acc_id, sid, views, posted))
                if delta > 0:
                    gained += delta
            if gained:
                conn.execute("INSERT INTO account_activity (account_id, kind, n, detail, src) "
                             "VALUES (?, 'my_story_views', ?, ?, 'tgstats')",
                             (acc_id, gained, f"просмотры своих сторис: +{gained}"))
            total = conn.execute("SELECT COALESCE(SUM(views),0) v FROM account_story_views WHERE account_id=?",
                                 (acc_id,)).fetchone()["v"]
            conn.execute("INSERT OR REPLACE INTO account_tg_stats (account_id, book_contacts, stories_active, "
                         "story_views, updated_at) VALUES (?,?,?,?,?)",
                         (acc_id, n_book, len(stories), total, now))
        done += 1
        time.sleep(3)                          # не дёргать Telegram пачкой
    _log(f"книжка и сторис обновлены у {done} аккаунтов")
    return done


def stats_by_account() -> dict[int, dict]:
    """Для «Активности»: ссылка, вступили всего, книжка, сторис — по каждому аккаунту."""
    with database.get_conn() as conn:
        ensure(conn)
        out: dict[int, dict] = {}
        for r in conn.execute("SELECT account_id, link FROM account_invite_links"):
            out.setdefault(r["account_id"], {})["invite_link"] = r["link"]
        for r in conn.execute("SELECT account_id, COUNT(*) n FROM invite_joins GROUP BY account_id"):
            out.setdefault(r["account_id"], {})["invite_joins_total"] = r["n"]
        for r in conn.execute("SELECT * FROM account_tg_stats"):
            out.setdefault(r["account_id"], {}).update(
                book_contacts=r["book_contacts"], stories_active=r["stories_active"],
                story_views_total=r["story_views"], tg_stats_at=r["updated_at"])
    return out


def tick() -> None:
    now = time.time()
    if not available():
        return
    if now - _last["links"] > LINKS_EVERY:
        _last["links"] = now
        ensure_links()
    if now - _last["joins"] > JOINS_EVERY:
        _last["joins"] = now
        sync_joins()
    if now - _last["stats"] > STATS_EVERY:
        _last["stats"] = now
        sync_tg_stats()
