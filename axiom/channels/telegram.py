"""Telegram-адаптер AXIOM (Telethon / MTProto). Основной канал гибрида.

Делает три вещи:
  • outreach — рассылает персональное первое сообщение по новым контактам (антибан-лимит);
  • listen   — ловит входящие ответы, отдаёт их ИИ-агенту, отвечает и пишет в книжку;
  • run      — то и другое вместе (боевой режим).

Браузер НЕ используется: Telethon говорит с Telegram по родному протоколу MTProto.

Запуск (нужны TG_API_ID/TG_API_HASH в .env + прогретый аккаунт; при первом старте
Telethon спросит номер и код подтверждения в консоли — это нормально):

    python -m channels.telegram --outreach 10   # разослать до 10 первых сообщений
    python -m channels.telegram --listen        # только слушать и отвечать
    python -m channels.telegram --run 10         # разослать 10 и остаться слушать
"""
from __future__ import annotations

import argparse
import asyncio
import random
import re
from datetime import datetime, timedelta

from telethon import TelegramClient, events
from telethon.errors import FloodWaitError
from telethon.tl.functions.contacts import ImportContactsRequest, AddContactRequest
from telethon.tl.types import InputPhoneContact, InputUser, PeerUser

import config
from agent.agent import generate_reply, owner_books_call
from channels import antiban, deslop, voice_notes
from db import database
from integrations import meetings

# Папка с файлами КП (коммерческих предложений), прикреплёнными к кампаниям.
KP_DIR = config.DB_PATH.parent / "kp"
# Презентацию и бизнес-план отправляет только человек вручную. Даже если файл
# прикреплён к кампании, агенту запрещено высылать его автоматически.
AUTO_SEND_KP = False


def _kp_path(kp_file: str | None):
    """Путь к существующему файлу КП кампании или None."""
    if not kp_file:
        return None
    p = KP_DIR / kp_file
    return p if p.exists() else None

# ⚠️ ПРАВЬ ПОД СЕБЯ. Первое сообщение знакомому (тема: разработка ИИ / автоматизация).
# Уходит несколькими сообщениями по очереди (как живая личка). Цель — мягко вывести на созвон.
def _first_message_parts(row) -> list[str]:
    name = (row["name"] or "").strip()
    return [
        f"привет, {name})" if name else "привет)",
        "слушай, я тут плотно занялся разработкой ии и автоматизацией для бизнеса. боты, приложения, снятие рутины",
        "хотел посоветоваться: есть задачи, которые каждый день руками делаешь? накидаешь штуки 3? или может знаешь кого, кому такое зайдёт",
    ]

# Антибан: паузы между ПЕРВЫМИ сообщениями (сек). Рандомизируем «человеческий» темп.
OUTREACH_PAUSE = (40, 130)
# Задержка перед ответом в диалоге (сек) — будто человек печатает, а не бот-молния.
REPLY_DELAY = (4, 18)
# Человекоподобная отправка по частям (B1):
TYPING_CPS = (12, 22)     # «скорость печати» — знаков/сек, время набора ∝ длине сообщения
MAX_TYPING_SEC = 9.0      # потолок имитации набора одного сообщения
PART_PAUSE = (5.0, 15.0)  # обычная пауза между соседними сообщениями
# Человекоподобная РЕАКЦИЯ на входящее (как реальный человек, не бот-молния):
# диапазон настраивается в пульте (Аккаунты → «⏱ скорость ответа»), см. _reply_delay_range().
# По умолчанию 30-60с — быстро для лида (не теряет теплоту диалога), но не мгновенно.
REPLY_DELAY_DEFAULT = (30.0, 60.0)


def _default_slots() -> list[str]:
    """Слоты для встречи. Заглушка под пилот — позже возьмём из Google Calendar.
    Возвращает пару ближайших удобных вариантов в человеческом виде."""
    base = datetime.now()
    d1 = base + timedelta(days=1)
    d2 = base + timedelta(days=2)
    return [f"{d1:%d.%m} в 11:00", f"{d1:%d.%m} в 16:00", f"{d2:%d.%m} в 12:00"]


def _slots_for(contact) -> list[str]:
    """Окна для встречи: личные окна контакта (contacts.agent_slots, по одному в строке —
    их задал Василий, напр. на нетворкинге), иначе общая заглушка."""
    try:
        raw = contact["agent_slots"] if "agent_slots" in contact.keys() else None
    except Exception:  # noqa: BLE001
        raw = None
    own = [x.strip() for x in str(raw or "").splitlines() if x.strip()]
    return own or _default_slots()


def _parse_raw_hostport(raw: str) -> dict | None:
    """Сырой прокси БЕЗ scheme:// — так отдают многие панели (lzt.market и т.п.):
    «host:port:user:pass», «host:port» или «user:pass@host:port». Раньше такое тихо
    ломало addr/port в None (urlparse считает часть до первого «:» схемой) — аккаунт
    физически не мог подключиться к Telegram, без явной ошибки в интерфейсе."""
    s = raw
    user = password = None
    if "@" in s:                              # user:pass@host:port
        creds, _, hostport = s.rpartition("@")
        s = hostport
        if ":" in creds:
            user, _, password = creds.partition(":")
    parts = s.split(":")
    if len(parts) == 4:                       # host:port:user:pass (частый формат панелей)
        host, port_s, user, password = parts
    elif len(parts) == 2:                     # host:port
        host, port_s = parts
    else:
        return None
    if not host or not port_s.isdigit():
        return None
    proxy = {"proxy_type": "socks5", "addr": host, "port": int(port_s), "rdns": True}
    if user:
        proxy["username"] = user
    if password:
        proxy["password"] = password
    return proxy


def parse_proxy_str(raw: str | None) -> dict | None:
    """socks5://user:pass@host:port → dict для python-socks. Пусто → None.
    tg:// (MTProto) и любые не-socks/http схемы → None (их обрабатывает parse_mtproxy,
    а как socks их совать нельзя — иначе ValueError: Unknown proxy protocol type).
    Без scheme:// (сырой «host:port[:user:pass]» из панелей) — см. _parse_raw_hostport."""
    raw = (raw or "").strip()
    if not raw:
        return None
    if "://" not in raw:
        return _parse_raw_hostport(raw)
    from urllib.parse import urlparse

    p = urlparse(raw)
    scheme = (p.scheme or "socks5").lower()
    if scheme not in ("socks5", "socks4", "http", "https"):
        return None
    if not p.hostname or not p.port:          # битый URL (напр. лишние «:» в netloc) — не отдаём мусор
        return None
    proxy = {"proxy_type": scheme, "addr": p.hostname, "port": p.port, "rdns": True}
    if p.username:
        proxy["username"] = p.username
    if p.password:
        proxy["password"] = p.password
    return proxy


def _parse_proxy() -> dict | None:
    """Прокси основного аккаунта из TG_PROXY (.env)."""
    return parse_proxy_str(config.TG_PROXY)


def parse_mtproxy(raw: str | None):
    """tg://proxy?server=&port=&secret= → (server, port, secret) для Telethon MTProxy.
    Telethon умеет только «чистый» (32 hex) или «секьюрный» dd-секрет (dd+32 hex). Faketls
    (ee…) и битые секреты telethon не поддерживает — для них возвращаем None, чтобы клиент
    шёл напрямую, а не падал с «MTProxy secret must be 16 bytes»."""
    raw = (raw or "").strip()
    if "proxy?" not in raw or "secret=" not in raw:
        return None
    from urllib.parse import parse_qs, urlparse
    q = parse_qs(urlparse(raw).query)
    server = (q.get("server") or [None])[0]
    port = (q.get("port") or [None])[0]
    secret = (q.get("secret") or [None])[0]
    if not (server and port and secret):
        return None
    try:
        port = int(port)
    except ValueError:
        return None
    s = secret.lower()
    is_hex = all(c in "0123456789abcdef" for c in s)
    if is_hex and (len(s) == 32 or (s.startswith("dd") and len(s) == 34)):
        return (server, port, secret)
    return None   # faketls (ee…) / нестандартный — telethon не потянет, идём напрямую


# ЗАКРЕПЛЕНИЕ MTProto-ПРОКСИ ЗА ОДНИМ СЕРВЕРОМ. Бесплатные tg://proxy почти все раздаются
# доменом, за которым стоит 2–16 серверов (на 03.10.2026 — у 55 из 77 живых аккаунтов).
# Каждое подключение заново резолвит домен и попадает на случайный сервер, то есть на
# другой IP. Слушатель отдаёт аккаунт прогреву/защите/обслуживанию и забирает обратно по
# многу раз в сутки, и каждая передача — лотерея: Telegram видит ключ с нового IP, пока
# старое соединение у него ещё не закрыто, и жжёт ключ навсегда. Так 02.10 в 21:36 сгорел
# #9416: обрыв, переподключение через 2 с — AuthKeyDuplicatedError. Поэтому после первого
# удачного входа ссылка переписывается на IP того сервера, через который вошли, а домен
# остаётся в параметре host — по нему пул узнаёт, что прокси занят (proxy_key).

def pin_mtproxy(raw: str | None, ip: str) -> str | None:
    """tg://proxy?server=<домен>… → та же ссылка с server=<ip>&host=<домен>.
    None — если закреплять нечего: не MTProto или server уже IP."""
    import ipaddress
    mt = parse_mtproxy(raw)
    if not mt or not ip:
        return None
    server, port, secret = mt
    try:
        ipaddress.ip_address(server)
        return None
    except ValueError:
        pass
    return f"tg://proxy?server={ip}&port={port}&secret={secret}&host={server}"


def proxy_key(raw: str | None) -> str:
    """Ссылка, под которой прокси лежит в пуле: у закреплённой — с доменом вместо IP.
    Пул считает прокси занятым по точному совпадению строки, и без этого закреплённый
    адрес выглядел бы свободным и уехал бы второму аккаунту."""
    raw = (raw or "").strip()
    if "proxy?" not in raw or "host=" not in raw:
        return raw
    from urllib.parse import parse_qs, urlparse
    q = parse_qs(urlparse(raw).query)
    host = (q.get("host") or [None])[0]
    mt = parse_mtproxy(raw)
    if not host or not mt:
        return raw
    return f"tg://proxy?server={host}&port={mt[1]}&secret={mt[2]}"


# Как часто подключённый клиент сверяет, что бронь всё ещё его: потерявший бронь
# клиент уходит из эфира не позже чем через столько секунд.
LEASE_GUARD_SEC = 5


class LeasedClient(TelegramClient):
    """TelegramClient, который перед подключением бронирует сессию аккаунта
    (channels.session_lease) и снимает бронь при отключении.

    Зачем: ключ сессии сгорает навсегда, если он в эфире одновременно с двух IP. Бронь
    гарантирует одно подключение на аккаунт на весь сервер — слушатель на время брони
    отпускает этот аккаунт, другие модули ждут своей очереди. Сессия не из базы
    (пустая при первом входе) не бронируется. lease=False — только для самого слушателя:
    это он уступает бронирующим, а не наоборот."""

    def __init__(self, *a, account_id: int | None = None, lease: bool = True,
                 lease_owner: str | None = None, **kw):
        super().__init__(*a, **kw)
        self._ax_acc = account_id
        self._ax_lease_on = lease
        self._ax_owner = lease_owner
        self._ax_leased: int | None = None
        self._ax_guard: asyncio.Task | None = None
        self._ax_proxy_raw: str | None = None   # ставит build_client, нужен для pin

    async def connect(self):
        if self._ax_lease_on and self._ax_leased is None:
            from channels import session_lease
            acc = self._ax_acc or session_lease.account_for_session(self.session)
            if acc:
                import os
                import sys
                owner = self._ax_owner or (" ".join(sys.argv[1:3]) or "web") + f" pid {os.getpid()}"
                await session_lease.acquire(acc, owner)
                self._ax_leased = acc
        try:
            res = await super().connect()
        except BaseException:
            self._ax_release()
            raise
        if self._ax_leased is not None and self._ax_guard is None:
            self._ax_guard = asyncio.get_running_loop().create_task(self._ax_guard_loop())
        await self._ax_pin_proxy()
        return res

    async def _ax_pin_proxy(self) -> None:
        """Закрепить доменный MTProto-прокси аккаунта за сервером, через который вошли
        (см. pin_mtproxy). Правит и базу — для всех следующих подключений любым модулем,
        — и сам клиент: внутренний автореконнект Telethon резолвит домен заново."""
        raw, acc = self._ax_proxy_raw, self._ax_leased or self._ax_acc
        if not raw or not acc:
            return
        try:
            conn_obj = self._sender._connection
            ip = conn_obj._writer.get_extra_info("peername")[0]
        except Exception:  # noqa: BLE001
            return
        pinned = pin_mtproxy(raw, ip)
        if not pinned:
            return
        # Автореконнект Telethon (MTProtoSender._reconnect) поднимает то же соединение
        # по его _ip, а новый connect() клиента строит соединение из self._proxy —
        # правим оба, иначе следующий заход снова резолвит домен.
        try:
            mt = parse_mtproxy(pinned)
            conn_obj._ip = ip
            if mt and isinstance(self._proxy, tuple):
                self._proxy = mt
        except Exception:  # noqa: BLE001
            pass
        self._ax_proxy_raw = pinned

        def _save() -> int:
            from db import database
            with database.get_conn() as conn:
                # proxy=? — только если прокси не сменили, пока мы подключались
                return conn.execute("UPDATE accounts SET proxy=? WHERE id=? AND proxy=?",
                                    (pinned, acc, raw)).rowcount or 0
        try:
            if await asyncio.to_thread(_save):
                print(f"[#{acc}] прокси закреплён за сервером {ip} (домен давал разные IP — "
                      f"ключ сгорел бы на переподключении)")
        except Exception as e:  # noqa: BLE001
            print(f"[#{acc}] не смог закрепить прокси за {ip}: {e}")

    async def _ax_guard_loop(self) -> None:
        # Telethon сам переподключает оборванного клиента, минуя connect(), то есть
        # без брони. 29.09.2026 заход рассылки завис, его бронь сочли протухшей, слушатель
        # взял те же ключи, а зависший клиент продолжал переподключаться — сгорели 7
        # аккаунтов. Правило: без брони в эфире не быть, кто бы её ни снял.
        from channels import session_lease
        while self._ax_leased is not None:
            await asyncio.sleep(LEASE_GUARD_SEC)
            acc = self._ax_leased
            if acc is None:
                return
            if await asyncio.to_thread(session_lease.held_by_me, acc) is False:
                print(f"[#{acc}] бронь сессии больше не наша — отключаюсь, иначе ключ в эфире дважды")
                self._ax_leased = None
                self._ax_guard = None
                await self.disconnect()
                return

    def _ax_release(self) -> None:
        if self._ax_leased is not None:
            from channels import session_lease
            session_lease.release(self._ax_leased)
            self._ax_leased = None

    async def _disconnect_coro(self):
        guard, self._ax_guard = self._ax_guard, None
        if guard is not None and guard is not asyncio.current_task():
            guard.cancel()
        try:
            await super()._disconnect_coro()
        finally:
            self._ax_release()


def build_client(session, proxy_raw: str | None = None,
                 api_id: int | None = None, api_hash: str | None = None,
                 allow_shared_ip: bool = False, account_id: int | None = None,
                 lease: bool = True) -> TelegramClient:
    """Единая сборка клиента: MTProto-прокси (tg://proxy) или SOCKS5.
    api_id/api_hash — собственные креды аккаунта (для купленных сессий обязательно
    использовать те, под которыми сессия создана); иначе берём глобальные из .env.

    ПРО ПУСТОЙ proxy_raw. Раньше он молча падал на прокси главного .env-аккаунта, и
    это стоило 8 купленных аккаунтов 13.08.2026: сессия уходила в Telegram с чужого
    IP, а стоило поднять её штатным путём — Telegram видел один ключ с двух адресов
    и жёг его навсегда («authorization key was used under two different IP addresses
    simultaneously»). Плюс несколько таких аккаунтов светили один и тот же IP — почерк
    фермы. Поэтому для ГОТОВОЙ сессии аккаунта отсутствие прокси теперь ошибка, а не
    «подставим общий».

    allow_shared_ip=True — осознанное разрешение общего IP. Ставится ТОЛЬКО там, где
    своей сессии ещё нет и жечь нечего: первый вход по номеру, авторегистрация,
    проверка живости самого прокси (StringSession() пустая). Никогда — для работы
    живым аккаунтом."""
    mt = parse_mtproxy(proxy_raw)
    kwargs: dict = {}
    if mt:
        from telethon.network import ConnectionTcpMTProxyRandomizedIntermediate
        kwargs["connection"] = ConnectionTcpMTProxyRandomizedIntermediate
        kwargs["proxy"] = mt
    else:
        own = parse_proxy_str(proxy_raw)
        if own is None and not allow_shared_ip:
            raise RuntimeError(
                "у аккаунта нет своего прокси — подключение через общий IP из .env "
                "сжигает сессию (два IP на один ключ, так потеряно 8 аккаунтов 13.08). "
                "Раздай прокси в «Аккаунтах» (кнопка «🆓 Бесплатный прокси»)")
        kwargs["proxy"] = own or _parse_proxy()
    aid = int(api_id) if api_id else int(config.TG_API_ID)
    ahash = api_hash or config.TG_API_HASH
    client = LeasedClient(session, aid, ahash, account_id=account_id, lease=lease, **kwargs)
    if mt:
        client._ax_proxy_raw = proxy_raw
    return client


def client_for_account(acc_id: int | None):
    """(клиент, acc_id) для аккаунта из БД; acc_id=None → главный аккаунт из .env.

    Общий помощник: раньше каждый модуль строил клиента сам и по умолчанию лез в
    главный аккаунт (_build_client), из-за чего массовые задачи гоняли весь трафик
    через личный номер и рисковали поймать на него FloodWait. Через этот вход работу
    можно раскидать по рабочим аккаунтам.
    """
    if acc_id is None:
        return _build_client(), None
    from db import database
    with database.get_conn() as conn:
        acc = conn.execute("SELECT * FROM accounts WHERE id=?", (acc_id,)).fetchone()
    if not acc:
        raise RuntimeError(f"аккаунт #{acc_id} не найден")
    acc = dict(acc)
    if not acc.get("tg_session"):
        raise RuntimeError(f"у аккаунта #{acc_id} нет TG-сессии — подключи его (🔌 Подключить)")
    from telethon.sessions import StringSession
    client = build_client(StringSession(acc["tg_session"]), acc.get("proxy"),
                          acc.get("api_id"), acc.get("api_hash"))
    return client, acc_id


def _build_client() -> TelegramClient:
    if not config.TG_API_ID or not config.TG_API_HASH:
        raise RuntimeError("Заполни TG_API_ID и TG_API_HASH в .env (получить на my.telegram.org)")
    # На сервере — StringSession из .env (без ввода кода); локально — файловая сессия.
    if config.TG_STRING_SESSION:
        from telethon.sessions import StringSession
        session = StringSession(config.TG_STRING_SESSION)
    else:
        session = config.TG_SESSION
    # Сессия из .env может совпадать с аккаунтом из базы (его держит слушатель) —
    # LeasedClient сам найдёт это по ключу и забронирует; чужая сессия идёт без брони.
    return LeasedClient(
        session,
        int(config.TG_API_ID),
        config.TG_API_HASH,
        proxy=_parse_proxy(),
    )


def _history_for_agent(rows) -> tuple[str | None, list[dict]]:
    """Книжка → (opener, messages). Лидирующие исходящие (наше первое сообщение)
    выносим в opener, т.к. history для Claude обязана начинаться с реплики собеседника."""
    opener_parts: list[str] = []
    i = 0
    while i < len(rows) and rows[i]["direction"] == "out":
        opener_parts.append(rows[i]["text"])
        i += 1
    messages = [
        {"role": "user" if r["direction"] == "in" else "assistant", "content": r["text"]}
        for r in rows[i:]
    ]
    opener = "\n".join(opener_parts) if opener_parts else None
    return opener, messages


def _contact_dict(row) -> dict:
    """Что агент знает о собеседнике.

    Раньше сюда шли только имя, город и агентство — и агент физически не мог
    опереться на то, ЧЕМ человек занимается, хотя при импорте (ВсеТренинги, 2ГИС)
    и обогащении это поле заполнено. Без него не работает главный ход холодного
    захода — «мы с вами коллеги, поэтому и написал»: у агента нет предмета, о
    котором говорить. Отдаём всё, что описывает деятельность человека.
    """
    keys = ("name", "city", "agency",
            "specialization",   # чем занимается (из импорта/обогащения)
            "niche",            # род деятельности (по bio + каналу)
            "offer",            # что он сам продаёт
            "bio",              # bio из Telegram-профиля
            "hook",             # персональная зацепка
            "interests",        # о чём пишет в канале (enrich_tg)
            "social_role",      # предприниматель / наёмный / эксперт… (enrich_tg)
            "person_role")      # должность
    out = {}
    for k in keys:
        try:
            v = row[k]
        except (KeyError, IndexError):
            continue
        if v:
            out[k] = v
    return out


def _reply_delay_range() -> tuple[float, float]:
    """Диапазон паузы «увидел → ответил», настраивается в пульте (app_settings
    reply_delay_min_sec/max_sec). Не настроено — берём REPLY_DELAY_DEFAULT (30-60с)."""
    with database.get_conn() as conn:
        lo_raw = database.get_setting(conn, "reply_delay_min_sec")
        hi_raw = database.get_setting(conn, "reply_delay_max_sec")
    try:
        lo = float(lo_raw) if lo_raw else REPLY_DELAY_DEFAULT[0]
        hi = float(hi_raw) if hi_raw else REPLY_DELAY_DEFAULT[1]
    except ValueError:
        lo, hi = REPLY_DELAY_DEFAULT
    return (lo, hi) if hi >= lo > 0 else REPLY_DELAY_DEFAULT


TEST_REPLY_DELAY = (4.0, 10.0)   # ответ на СВОЙ тест-номер: проверку ждут у экрана

# Markdown в ответе модели. Живой человек в личке не пишет «**1-2 га**» — это почерк
# чат-бота, и в переписке он бросается в глаза сильнее любой другой мелочи. Плюс
# техническая беда: Telethon по умолчанию разбирает разметку, и НЕПАРНАЯ '*' или '_'
# роняет весь запрос — сообщение не уходит вообще, молча. Claude разметку почти не
# ставил, DeepSeek ставит регулярно (11.09.2026 первый же его ответ пришёл с '**').
# Поэтому: разметку снимаем здесь, а сам send_message зовём с parse_mode=None.
_MD_RE = re.compile(r"(\*\*|__|\*|_|`)")

# Вводные обороты, после которых ОБЯЗАНА идти суть: «тогда по сути», «сейчас
# расскажу», «если коротко». Сами по себе они не несут ничего — человек ждёт
# продолжения, а его нет.
_DANGLING_RE = re.compile(
    r"^(отлично|хорошо|супер|понял[аи]?|принял[аи]?|ясно|здорово|прекрасно)?[\s,.!—-]*"
    r"(тогда|сейчас|давайте|итак)?[\s,.!—-]*"
    r"(по сути|по делу|расскажу|объясню|коротко|в двух словах|поясню|напишу)"
    r"[\s.!:—-]*$",
    re.I,
)


def _is_dangling(parts: list[str]) -> bool:
    """Ответ модели — вводная фраза без самой сути? Такой не отправляем.

    Ловим узкий случай: ОДНА короткая реплика, которая обещает продолжение и на этом
    заканчивается («Отлично, тогда по сути.»). Всё остальное пропускаем: короткий
    ответ сам по себе нормален («Да, конечно», «Понял, спасибо»), и глушить живой
    диалог из-за краткости нельзя. Признак именно обрыва — обещание рассказать,
    после которого ничего не сказано, и отсутствие вопроса собеседнику."""
    live = [p.strip() for p in (parts or []) if p and p.strip()]
    if len(live) != 1:
        return False                      # 2-3 реплики — это уже содержательный ответ
    one = live[0]
    if len(one) > 90 or "?" in one:       # длинная реплика или вопрос — суть есть
        return False
    return bool(_DANGLING_RE.match(one))


def _strip_md(text: str) -> str:
    """Убрать markdown-разметку, оставив сам текст: «**1-2 га**» → «1-2 га».

    Снимаем только парные маркеры вокруг слов. Одиночную звёздочку/подчёркивание
    внутри слова (file_name, 5*3) не трогаем — это не разметка, а часть текста."""
    if not text or not _MD_RE.search(text):
        return text
    out = re.sub(r"\*\*(.+?)\*\*", r"\1", text, flags=re.S)
    out = re.sub(r"__(.+?)__", r"\1", out, flags=re.S)
    out = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"\1", out, flags=re.S)
    out = re.sub(r"(?<![\w_])_(?!\s)(.+?)(?<!\s)_(?![\w_])", r"\1", out, flags=re.S)
    out = re.sub(r"`{1,3}(.+?)`{1,3}", r"\1", out, flags=re.S)
    return out


def _reply_no(messages: list[dict]) -> int:
    """Какой по счёту ответ человека мы сейчас обрабатываем (1 — первый).

    Считаем реплики 'user' в истории: именно они означают «человек заговорил с
    нами», и по ним кампания решает, пора ли слать голосовое. Дробные реплики
    («здрась» → «что хотели?») дают +2 к счёту, и это правильно: два сообщения
    подряд — признак вовлечённости, а не безразличия.

    Историю берём ту же, что уходит модели, а не отдельный COUNT по messages:
    лишний поход в базу на каждую реплику диалога здесь ничего не уточняет.
    """
    return sum(1 for m in (messages or []) if m.get("role") == "user")


async def _humanize_before_reply(client, peer, fast: bool = False) -> None:
    """Ведёт себя как живой человек ПЕРЕД ответом на входящее:
    1) отмечает сообщение прочитанным (собеседник видит галочки «прочитано»);
    2) выдерживает паузу в настроенном диапазоне (см. _reply_delay_range) — у
    собеседника складывается картина живого человека, который увидел, прочитал и
    через некоторое время ответил, а не бота, отвечающего мгновенно или спящего часами.

    fast=True — собеседник наш СВОЙ тест-номер (contacts.is_test=1): человеку на том
    конце изображать живого не нужно, он сам проверяет сценарий и сидит у экрана.
    Боевым контактам эта ветка недоступна — им пауза остаётся полной, иначе мгновенный
    ответ выдаёт бота."""
    try:
        await client.send_read_acknowledge(peer)
    except Exception:
        pass
    await asyncio.sleep(random.uniform(*(TEST_REPLY_DELAY if fast
                                         else _reply_delay_range())))


# Не чаще, чем раз в столько секунд, клиент перечитывает свои диалоги ради кэша собеседников.
DIALOGS_RELOAD_SEC = 30 * 60


async def input_peer(client, tg_user_id: int):
    """Собеседник по голому числовому id — даже сразу после переподключения.

    Сессии у нас StringSession: access_hash собеседников живёт только в памяти клиента
    и пропадает при каждом переподключении. Писать по голому id после этого Telegram не
    даёт («Could not find the input entity»), пока человек сам не напишет снова. 30.09.2026
    так за день не ушло 144 сообщения: дожимы, ручные ответы из пульта, напоминание
    горячему лиду. Все эти люди есть в диалогах аккаунта, поэтому перечитываем диалоги
    (они кладут собеседников в кэш) и пробуем ещё раз."""
    try:
        return await client.get_input_entity(tg_user_id)
    except ValueError:
        pass
    import time
    if time.time() - getattr(client, "_ax_dialogs_at", 0.0) > DIALOGS_RELOAD_SEC:
        client._ax_dialogs_at = time.time()
        await client.get_dialogs(limit=500)
    return await client.get_input_entity(tg_user_id)


async def _send_parts(client, peer, parts: list[str], fast: bool = False,
                      part_pauses: list[tuple[float, float] | None] | None = None) -> list[int]:
    """Шлёт сообщения по очереди как живой человек: показывает «печатает…»,
    держит паузу пропорционально длине текста, паузит между сообщениями.

    fast=True — режим «тест на свои номера»: паузы между строками урезаны до 1.5-3 с.
    Живым людям так слать нельзя (пулемётная очередь = признак бота), поэтому по
    умолчанию False и боевой заход её не включает.

    Возвращает id отправленных в Telegram сообщений (по одному на часть) — нужны,
    чтобы потом можно было адресно удалить конкретную реплику «для всех» (см.
    tg_msg_id в messages и /api/contact/{id}/message/{msg_id}/delete).

    ``part_pauses`` задаёт паузу после каждой реплики. Это нужно для сценарных
    опенеров: например, после основного оффера выдерживают 15–30 секунд, а не
    обычный разговорный интервал. Если список короче числа границ или не передан,
    применяется ``PART_PAUSE``.
    """
    # deslop — последний рубеж против «нейрослопа» (длинное тире, «ё», 🙂): ловит
    # и ответы агента, и опенеры, и дожимы, всё уходит через эту функцию.
    clean = [deslop.clean(_strip_md(p.strip())) for p in parts if p and p.strip()]
    clean = [p for p in clean if p]
    sent_ids: list[int] = []
    for i, part in enumerate(clean):
        typing = min(len(part) / random.uniform(*TYPING_CPS), MAX_TYPING_SEC)
        async with client.action(peer, "typing"):
            await asyncio.sleep(max(1.2, typing))
        # parse_mode=None — разметку НЕ разбираем. Иначе непарная '*' или '_' в
        # тексте модели роняет запрос целиком, и человек не получает ничего (см.
        # _strip_md: звёздочки в ответах DeepSeek — рядовое явление).
        sent = await client.send_message(peer, part, parse_mode=None)
        sent_ids.append(sent.id)
        if i < len(clean) - 1:
            # fast — тест на свои номера: его ждут у экрана, и боевые 5-15 сек между
            # строками превращают проверку текста в долгое «ничего не приходит».
            custom_pause = part_pauses[i] if part_pauses and i < len(part_pauses) else None
            pause = custom_pause or PART_PAUSE
            # В тесте ускоряем только обычные границы. Явно заданная сценарная
            # пауза (например 15–30 с после оффера) проверяется в реальном темпе.
            await asyncio.sleep(random.uniform(1.5, 3.0) if fast and custom_pause is None
                                else random.uniform(*pause))
    return sent_ids


def _col(row, name: str):
    """Значение колонки, которой в этой выборке может и не быть. Сюда приходят и
    sqlite3.Row из «SELECT *», и урезанные dict'ы из прогрева/моста — у первого
    отсутствующая колонка бросает IndexError, у второго это просто None."""
    try:
        return row[name]
    except (KeyError, IndexError, TypeError):
        return None


async def _resolve_entity(client: TelegramClient, row):
    """Находит TG-сущность контакта: @username → известный tg_user_id → телефон.
    Если username протух (переименован/удалён) — не падаем, а откатываемся дальше
    по цепочке (жёсткий отказ только когда вообще нечем резолвить)."""
    if row["username"]:
        try:
            entity = await client.get_entity(row["username"].lstrip("@"))
            # ДОБАВЛЕНИЕ В КНИЖКУ УБРАНО (было помечено «антибан», работало наоборот).
            #
            # AddContactRequest — это «действие с незнакомцем», которое Telegram
            # лимитирует наравне с холодным ЛС. Вызывая его на КАЖДЫЙ резолв, мы
            # удваивали нагрузку на номер, ничего не выигрывая: контакт в книжке не
            # делает холодное письмо легитимным — получатель всё равно видит незнакомца,
            # а лимит расходуется дважды.
            #
            # 18.09 по кампании 9407 это стоило команды: Антон419 после ОДНОГО письма
            # (17:37) получил PeerFlood в 17:52, потому что по действиям сделал четыре
            # операции вместо одной — резолв, AddContact здесь, AddContact в
            # campaign_send (дубль, тоже убран) и лишь затем отправку.
            return entity
        except Exception:  # noqa: BLE001
            if not row["phone"] and not _col(row, "tg_user_id"):
                raise
    # Контакт уже пробит: id в Telegram известен (пробив/парсер/прошлая переписка).
    # Пробуем его ДО телефона — ImportContacts по номеру человека, которого мы и так
    # умеем достать, это лишний запрос ровно того вида, по которому Telegram считает
    # спамеров. Сюда же попадают контакты с протухшим @ником: id живёт дольше ника.
    uid = _col(row, "tg_user_id")
    if uid:
        try:
            return await client.get_entity(PeerUser(int(uid)))
        except Exception:  # noqa: BLE001
            pass          # нет в кэше сессии этого аккаунта — идём дальше по телефону
        # Знакомый из своих переписок (web/tg_dialogs): диалог с ним у этого номера есть,
        # но StringSession после переподключения кэш не помнит. Перечитываем диалоги
        # (input_peer) — иначе человек без ника и телефона выпал бы как «не найден».
        if _col(row, "source") == "tg_dialogs":
            try:
                return await client.get_entity(await input_peer(client, int(uid)))
            except Exception:  # noqa: BLE001
                if not row["phone"]:
                    raise
    if row["phone"]:
        # Номер нормализуем ТЕМ ЖЕ способом, что и массовый пробив: Telegram капризен к
        # формату, и «8 (988) 111-22-33» из 2ГИС он просто не найдёт. Без этого мы бы
        # записали живому человеку has_tg='no' из-за скобок в номере.
        from channels.phone_resolve import _norm
        phone = _norm(row["phone"]) or row["phone"]
        res = await client(
            ImportContactsRequest(
                [InputPhoneContact(client_id=0, phone=phone, first_name=row["name"] or "lead", last_name="")]
            )
        )
        if res.users:
            return res.users[0]
        # Промах фиксируем в карточке. Иначе номер остаётся has_tg='unknown' и его снова
        # потянет и эта кампания, и следующая, и массовый пробив — каждый раз новый
        # ImportContacts по номеру, которого в Telegram нет. Именно повторяющиеся
        # промахи и читаются как спам.
        try:
            with database.get_conn() as conn:
                conn.execute(
                    "UPDATE contacts SET has_tg='no', tg_checked_at=datetime('now') WHERE id=?",
                    (row["id"],))
        except Exception:  # noqa: BLE001
            pass          # пометка — не повод ронять отправку
        raise ValueError(f"номер {phone} не найден в Telegram")
    raise ValueError("контакт не резолвится: ни рабочего @ника, ни номера телефона")


# --------------------------------------------------------------------------- #
#  OUTREACH — первые сообщения                                                 #
# --------------------------------------------------------------------------- #
async def run_outreach(client: TelegramClient, limit: int | None = None) -> int:
    """Шлёт первое сообщение новым контактам (status='new'), у кого вероятно есть TG.
    Соблюдает дневной лимит и рандомные паузы. Возвращает число отправленных."""
    cap = min(limit or config.DAILY_FIRST_MESSAGES, config.DAILY_FIRST_MESSAGES)
    sent = 0
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM contacts "
            "WHERE status = 'new' AND outreach_campaign_id IS NULL AND has_tg IN ('yes','unknown') "
            "AND (username IS NOT NULL OR phone IS NOT NULL) "
            "ORDER BY id LIMIT ?",
            (cap,),
        ).fetchall()

    for row in rows:
        if sent >= cap:
            break
        try:
            entity = await _resolve_entity(client, row)
            parts = _first_message_parts(row)
            sent_ids = await _send_parts(client, entity, parts)
            text = "\n".join(parts)
        except FloodWaitError as e:
            print(f"[floodwait] ждём {e.seconds}с (Telegram попросил притормозить)")
            await asyncio.sleep(e.seconds + 5)
            continue
        except Exception as e:  # контакт не нашёлся / приватность — помечаем и идём дальше
            print(f"[skip] contact {row['id']} ({row['username'] or row['phone']}): {e}")
            with database.get_conn() as conn:
                database.set_status(conn, row["id"], "lost")
            continue

        with database.get_conn() as conn:
            database.set_tg_user_id(conn, row["id"], int(entity.id))
            database.add_message(conn, row["id"], "out", text, intent=None, tg_msg_ids=sent_ids)
            database.set_status(conn, row["id"], "messaged")
        sent += 1
        print(f"[sent {sent}/{cap}] -> {row['name'] or row['username'] or row['phone']}")
        if sent < cap:
            await asyncio.sleep(random.uniform(*OUTREACH_PAUSE))
    print(f"Готово: отправлено {sent} первых сообщений.")
    return sent


# --------------------------------------------------------------------------- #
#  LISTEN — входящие ответы → ИИ-агент → ответ                                 #
# --------------------------------------------------------------------------- #
def _record_incoming(contact_id: int, text_in: str, username: str | None,
                     account_id: int | None = None, media: dict | None = None) -> str:
    """ВСЕГДА сохраняем входящее сообщение в книжку сразу — чтобы ответ появился
    в разделе «Диалоги» даже если ИИ-агент упадёт или авто-ответ выключен.
    Раньше входящее писалось только вместе с успешным ответом агента — из-за этого
    ответы клиентов терялись. Возвращает «кто» (для событий колокольчика)."""
    with database.get_conn() as conn:
        row = conn.execute("SELECT status, name, person_name FROM contacts WHERE id=?",
                           (contact_id,)).fetchone()
        database.add_message(conn, contact_id, "in", text_in, account_id=account_id,
                             media_path=(media or {}).get("path"),
                             media_name=(media or {}).get("name"),
                             media_mime=(media or {}).get("mime"))
        # не сбиваем терминальные статусы (встреча/сделка) назад в «диалог»
        if row and (row["status"] or "") in ("new", "messaged", "nurture", "in_dialog", ""):
            database.set_status(conn, contact_id, "in_dialog")
        who = (row["name"] if row else None) or (row["person_name"] if row else None) \
            or (f"@{username}" if username else str(contact_id))
        database.add_event(conn, "reply", f"💬 Новый ответ: {who}",
                           (text_in or "").strip()[:160], level="good",
                           contact_id=contact_id, account_id=account_id)
    return who


def _notify_agent_down(contact_id: int, exc: Exception) -> None:
    """Агент не смог ответить живому человеку — сказать оператору в колокольчик.

    Раньше это была одна строчка в консоли сервера: лид пишет, ответа нет, и об этом
    никто не знает, пока вручную не залезешь в логи. Самый частый случай — кончились
    кредиты API (тогда молчат ВСЕ диалоги сразу).

    Дедуп 15 минут по тексту ошибки: при обвале API падает каждое сообщение, и без
    этого лента колокольчика превратилась бы в простыню из одинаковых записей.
    """
    import time
    msg = f"{type(exc).__name__}: {exc}"
    low = msg.lower()
    if "credit balance" in low or "insufficient" in low or "quota" in low:
        title, hint = "🔴 ИИ-агент не отвечает: кончились кредиты API", \
            "Пополни баланс на console.anthropic.com → Plans & Billing. Пока диалоги молчат."
    else:
        title, hint = "🔴 ИИ-агент не смог ответить", msg[:180]
    try:
        with database.get_conn() as conn:
            last = database.get_setting(conn, "agent_error_ts", "0")
            prev = database.get_setting(conn, "agent_error_sig", "")
            sig = title
            if sig == prev and (time.time() - float(last or 0)) < 900:
                return
            database.set_setting(conn, "agent_error_ts", str(time.time()))
            database.set_setting(conn, "agent_error_sig", sig)
            database.add_event(conn, "agent_error", title, hint, level="warn",
                               contact_id=contact_id)
    except Exception:  # noqa: BLE001 — уведомление не должно ронять обработку сообщения
        pass


def campaign_prompt_with_objections(conn, camp) -> str | None:
    """Промпт кампании + её база возражений (общий для Telegram и WhatsApp)."""
    campaign_prompt = camp["agent_prompt"] if camp else None
    # База возражений кампании прирастает к промпту, а не живёт внутри него:
    # владелец дописывает отработки по одной, не переписывая сценарий целиком.
    # Берём только те, где ответ уже задан — пустые ждут решения владельца.
    if camp and campaign_prompt:
        objs = conn.execute(
            "SELECT title, objection, answer FROM campaign_objections "
            "WHERE campaign_id=? AND COALESCE(enabled,1)=1 "
            "AND answer IS NOT NULL AND TRIM(answer)<>'' "
            "ORDER BY COALESCE(hits,0) DESC, id", (camp["id"],)).fetchall()
        # Записи с названием «Вопрос: …» — база знаний: ответы владельца на типовые
        # вопросы о проекте (что выращивают, где участки, документы). Без неё агент
        # либо уходил от ответа («это к представителю»), либо выдумывал: 13.10.2026
        # «Честно не знаю про ландшафт», 08.10 «да, я в США». Остальное — возражения.
        questions, objections = [], []
        for o in objs:
            head = (o["title"] or o["objection"] or "").strip()
            said = (o["objection"] or "").strip()
            body = (o["answer"] or "").strip()
            if head.lower().startswith("вопрос"):
                q = head.split(":", 1)[1].strip() if ":" in head else head
                variants = f" (спрашивают и так: «{said}»)" if said and said != q else ""
                questions.append(f"— {q}{variants}:\n  {body}")
            elif said and said != head:
                objections.append(f"— {head} (звучит как «{said}»):\n  {body}")
            else:
                objections.append(f"— {head}:\n  {body}")
        if questions:
            campaign_prompt += (
                "\n\nБАЗА ЗНАНИЙ — ОТВЕТЫ ВЛАДЕЛЬЦА НА ТИПОВЫЕ ВОПРОСЫ.\n"
                "На такой вопрос СНАЧАЛА коротко ответь по существу (1-2 предложения)\n"
                "этим ответом, своими словами, потом веди к ключевому шагу. Факты о\n"
                "проекте бери только отсюда и из сценария, сам ничего не придумывай.\n"
                "Ответа здесь нет: не пиши «не знаю», скажи, что эту деталь пришлёт\n"
                "представитель, и дай выбор: презентация или короткий звонок.\n\n"
                + "\n".join(questions))
        if objections:
            campaign_prompt += (
                "\n\nБАЗА ВОЗРАЖЕНИЙ — ГОТОВЫЕ ОТРАБОТКИ ВЛАДЕЛЬЦА.\n"
                "Это проверенные ответы на то, что люди реально говорят. Если реплика\n"
                "человека похожа на одно из возражений ниже — отрабатывай ИМЕННО так,\n"
                "своими словами, не выдумывая свой вариант. Дальше действуй по общему\n"
                "правилу: одна отработка, потом призыв и передача представителю.\n\n"
                + "\n".join(objections))
    return campaign_prompt


async def _agent_reply(event, contact_id: int, username: str | None,
                       account_id: int | None = None) -> None:
    """Генерит ответ ИИ-агентом и шлёт его ЧЕРЕЗ аккаунт, получивший сообщение
    (event.client). Входящее уже сохранено вызывающим — здесь только исходящее и
    события (встреча/тёплый лид). Историю берём из книжки — она уже содержит
    только что записанное входящее последней репликой.

    Пауза «прочитал и печатает» стоит ДО чтения истории неспроста: люди дробят мысль
    на несколько сообщений подряд («здрась, это я» → «что хотели?»). Пока держим
    паузу, дописанное успевает лечь в базу и попадает в ТОТ ЖЕ ответ — иначе агент
    отвечает на первую фразу, не видя второй, и человек получает две реплики невпопад.
    """
    # Свой тест-номер узнаём ДО паузы — иначе проверка сценария стоила бы 30-60 сек
    # ожидания на каждой реплике. Ошибка чтения не должна ронять ответ: не смогли
    # определить — считаем боевым и держим полную паузу (безопасная сторона).
    try:
        with database.get_conn() as conn:
            _t = conn.execute("SELECT COALESCE(is_test,0) t FROM contacts WHERE id=?",
                              (contact_id,)).fetchone()
        is_test = bool(_t["t"]) if _t else False
    except Exception:  # noqa: BLE001
        is_test = False
    await _humanize_before_reply(event.client, await event.get_input_chat(), fast=is_test)
    with database.get_conn() as conn:
        contact = conn.execute("SELECT * FROM contacts WHERE id=?", (contact_id,)).fetchone()
        opener, messages = _history_for_agent(database.get_history(conn, contact_id))
        contact_info = _contact_dict(contact)
        camp = database.get_contact_campaign(conn, contact_id)
        campaign_prompt = campaign_prompt_with_objections(conn, camp)
        # {ссылка} в сценарии агента — личная ссылка в сообщество ТОГО аккаунта, что
        # отвечает: так вступление засчитывается ему (channels/invite_links).
        from channels import invite_links
        campaign_prompt = invite_links.fill(
            campaign_prompt, account_id or invite_links.account_of_client(event.client))
        kp_file = (camp["kp_file"] if camp and "kp_file" in camp.keys() else None)
        extra_context = contact["agent_context"] if "agent_context" in contact.keys() else None
        kps = []
        voices = []
        if camp:
            kps = [dict(r) for r in conn.execute(
                "SELECT id, name, when_to_use, kp_text, kp_file FROM campaign_kps "
                "WHERE campaign_id=? ORDER BY id", (camp["id"],),
            ).fetchall()]
            # Только те заготовки, что ЭТОМУ человеку ещё не уходили: иначе агент
            # выберет по смыслу уже отправленную, и человек получит ту же запись
            # второй раз — это выдаёт автоматизацию вернее шаблонного текста.
            voices = [dict(r) for r in conn.execute(
                "SELECT id, name, when_to_use, file, transcript FROM campaign_voices "
                "WHERE campaign_id=? AND COALESCE(enabled,1)=1 AND file IS NOT NULL "
                "  AND id NOT IN (SELECT voice_id FROM voice_sent WHERE contact_id=?) "
                "ORDER BY COALESCE(sort_order,0), id", (camp["id"], contact_id),
            ).fetchall()]

    # Явный отказ — финальная отметка. Даже если человек потом что-то напишет,
    # автоматизация не возобновляет диалог и не превращает отказ в новый повод
    # дожимать. Вернуть контакт в работу может только оператор вручную.
    if contact and contact["status"] == "refused":
        print(f"[refused] contact {contact_id}: автоответ отключён")
        return

    kp_path = _kp_path(kp_file)
    if not messages or messages[-1]["role"] != "user":
        return  # нечего отвечать (нет реплики собеседника)

    # Вне рабочих часов кампании агент молчит — полуночный ответ выдаёт бота вернее
    # всего остального. Входящее уже сохранено (см. докстринг), не теряется: как
    # только кто-то следующий напишет этому контакту В рабочие часы, агент ответит
    # сразу на оба сообщения (см. паузу «дописанное успевает лечь в базу» выше).
    # Известный пробел: если человек больше НЕ напишет, ответ сам не «догонит» его с
    # открытием окна — это требует отдельного катчап-тика планировщика, пока не сделан.
    # Свой тест-номер (is_test=1) расписание не глушит: «🧪 Тест» гоняют тогда, когда
    # проверяют сценарий, — часто поздно вечером или ночью, и молчание агента читается
    # как поломка. Живых людей это не касается: у них is_test=0, и ночной гейт в силе.
    if (camp and not database.in_work_hours(camp, database.contact_tz(contact))
            and not _col(contact, "is_test")):
        print(f"[work hours] contact {contact_id}: кампания «{camp['name']}» молчит вне "
              f"{camp['work_hours_start']}–{camp['work_hours_end']} "
              f"{camp['work_hours_tz'] or 'UTC'} — ответ отложен")
        return

    # Оператор взял диалог на себя (кнопка «✋ Ручное» в «Диалогах») — агент молчит,
    # пока не вернут «🤖 Авто». История при этом не теряется: включив обратно, агент
    # читает её всю целиком, включая ручные реплики (см. contact_send).
    if camp:
        with database.get_conn() as conn:
            paused = conn.execute(
                "SELECT 1 FROM campaign_paused_contacts WHERE campaign_id=? AND contact_id=?",
                (camp["id"], contact_id)).fetchone() is not None
        if paused:
            print(f"[manual] contact {contact_id}: оператор ведёт сам — агент молчит")
            return

    try:
        reply = await asyncio.to_thread(
            generate_reply, messages, _slots_for(contact), contact_info, opener, campaign_prompt,
            extra_context, bool(kp_path), kps, camp["id"] if camp else None,
            # Список голосовых показываем агенту, только когда порог кампании уже
            # пройден: иначе это лишние токены в каждой реплике диалога. Намерение
            # собеседника здесь ещё неизвестно (его определит сама модель), поэтому
            # проверяем только счётчик — окончательное «слать или нет» решается
            # после ответа, в should_send с фактическим intent.
            voices if voice_notes.reached(camp, _reply_no(messages)) else None,
        )
    except Exception as e:
        print(f"[agent error] contact {contact_id}: {e}")
        _notify_agent_down(contact_id, e)
        # МОЛЧИМ. Раньше здесь уходила «человеческая» отговорка (_STALL_REPLIES:
        # «сорри, отвлекся», «звонок словил») — чтобы человек не остался без единого
        # слова. На практике это оказалось хуже молчания, сразу по двум причинам.
        #
        # 1. Отговорка не отвечает на вопрос. Все варианты сводились к «повтори, что
        #    писал?» — хотя написанное прекрасно видно в истории. На прямое «а Вы кто
        #    и кого ищете?» это читается как уход от ответа, а не как занятость.
        # 2. Отговорка ЛОМАЛА догон. catchup_reply_pass берёт диалоги, где последнее
        #    сообщение — входящее. Отправив отговорку, мы делали последним исходящее,
        #    и диалог для догона исчезал: человек оставался с «секунду, отвечу»
        #    навсегда. Вживую (28.08.2026) так и вышло — ответ ушёл через 10 часов
        #    после вопроса, «секунду» посреди следующего утра.
        #
        # Теперь: не пишем ничего, диалог остаётся с входящим в хвосте — и как только
        # агент починится, ближайший тик догона ответит ПО СЦЕНАРИЮ, без упоминания
        # паузы. Оператор о падении знает из колокольчика (_notify_agent_down выше).
        return

    text_in = messages[-1]["content"]
    peer = await event.get_input_chat()
    # Паузу «заметил → прочитал → печатает» уже выдержали В НАЧАЛЕ, до чтения истории
    # (см. docstring): так дописанные сообщения попадают в этот же ответ. Второй раз
    # ждать нельзя — человек и без того ждёт ответа полминуты.
    # ОБРУБОК. Модель иногда возвращает только вводную фразу без самого ответа:
    # «Отлично, тогда по сути.» — и всё (11.09.2026, DeepSeek, контакт 295: человек
    # спросил «и что вы предлагаете?», получил эту строку и остался с ней навсегда).
    # Формально ответ валиден — одна непустая строка, схема довольна, повтора нет.
    # А для человека это хуже молчания: собеседник пообещал перейти к делу и пропал.
    #
    # Лучше промолчать: диалог остаётся с входящим в хвосте, и ближайший тик догона
    # (catchup_reply_pass, раз в 10 мин) переспросит модель заново — уже по сценарию.
    if _is_dangling(reply.reply_parts):
        print(f"[{contact_id}] ⚠ обрубок от модели: {reply.reply_parts!r} — не шлю, "
              f"диалог ждёт догона")
        with database.get_conn() as conn:
            database.add_event(
                conn, "agent_error", "✂️ Агент оборвал ответ на полуслове",
                f"Модель вернула только вводную фразу без сути: «{' '.join(reply.reply_parts)[:120]}». "
                f"Не отправлено — человек не должен остаться с обрывком. Догон переспросит "
                f"модель в ближайшие 10 минут. Если повторяется часто — модель слабовата "
                f"для диалога, стоит вернуть Claude в «Аккаунты → модель агента».",
                level="warn", contact_id=contact_id)
        return
    # fast=is_test — на своём тест-номере строки ответа идут через 1.5-3 сек вместо
    # боевых 5-15: сценарий проверяют у экрана, а спамить себе нельзя по определению.
    reply_ids = await _send_parts(event.client, peer, reply.reply_parts, fast=is_test)
    reply_text = "\n".join(p.strip() for p in reply.reply_parts if p.strip())

    # ГОЛОСОВОЕ СЛЕДОМ ЗА ТЕКСТОМ. Порядок именно такой и не случайный: человек
    # сначала читает ответ, понимает, о чём речь, и уже потом получает голос — как в
    # живой переписке, где голосовым ДОПОЛНЯЮТ написанное, а не заменяют его.
    # Голосовое первым и вместо текста читается как «лень печатать», и его часто
    # просто не слушают.
    #
    # Порог задаёт кампания (voice_after_reply): холодным первым касанием голос не
    # уходит никогда — незнакомцу это агрессивно, а номеру стоит PeerFlood.
    # Ошибка отправки голосового НЕ должна ронять диалог: текст уже доставлен, и
    # человек не должен остаться без ответа из-за того, что на сервере нет ffmpeg.
    if camp and voice_notes.should_send(camp, _reply_no(messages), reply.intent):
        try:
            with database.get_conn() as conn:
                vn = voice_notes.pick(conn, camp["id"], contact_id,
                                      getattr(reply, "voice_choice", None))
            vpath = voice_notes.path_of(vn["file"]) if vn else None
            if vpath is not None:
                # Пауза перед записью: человек дописал текст, задумался и только
                # потом потянулся к микрофону.
                await asyncio.sleep(random.uniform(1.5, 4.0) if is_test
                                    else random.uniform(*REPLY_DELAY))
                vid = await voice_notes.send_voice(event.client, peer, vpath,
                                                   int(vn.get("duration") or 0))
                reply_ids.append(vid)
                # В книжку кладём расшифровку, а не «[голосовое]»: оператор в
                # «Диалогах» должен видеть, ЧТО человеку наговорили, иначе половина
                # переписки для него пустая и следующий шаг он выбирает вслепую.
                said = (vn.get("transcript") or "").strip()
                title = str(vn.get("name") or vn["file"])
                reply_text += f"\n[голосовое «{title}»" + (f": {said}]" if said else "]")
                with database.get_conn() as conn:
                    voice_notes.mark_sent(conn, contact_id, vn["id"])
                print(f"[voice «{title}» -> {contact_info.get('name', contact_id)}]")
        except Exception as e:  # noqa: BLE001
            print(f"[voice send error] contact {contact_id}: {e}")
            with database.get_conn() as conn:
                database.add_event(
                    conn, "agent_error", "🎤 Голосовое не ушло",
                    f"Текстовый ответ доставлен, а голосовое отправить не удалось: {str(e)[:200]}. "
                    f"Частая причина — на сервере не установлен ffmpeg "
                    f"(sudo apt install -y ffmpeg) или файл заготовки удалён из data/voice.",
                    level="warn", contact_id=contact_id,
                    campaign_id=camp["id"] if camp else None)

    # КП: если в кампании НЕСКОЛЬКО КП — агент выбрал нужные (kp_choice по названию).
    # Названий может быть несколько через запятую: в сценарии «Крым» при согласии
    # уходят СРАЗУ два файла — презентация «7 источников дохода» и бизнес-план.
    # Раньше брали только первое совпадение, и второй файл человек не получал.
    chosen_list: list[dict] = []
    if AUTO_SEND_KP and kps and reply.kp_choice:
        # ВАЖНО: делить строку по запятой напрямую нельзя — запятая бывает В САМОМ
        # названии («Бизнес-план усадьбы (2 га, миндаль)»), и такое имя рвалось
        # пополам, после чего не совпадало ни с чем. Поэтому ищем названия КП как
        # подстроки: что упомянуто — то и шлём, в порядке списка кампании.
        raw = str(reply.kp_choice).lower()
        for k in kps:
            nm = (k.get("name") or "").strip().lower()
            if nm and nm in raw:
                chosen_list.append(k)
    # На своём тест-номере КП должно прийти следом за ответом, а не через полминуты:
    # проверяют связку «ответ + нужное КП», и ждать её у экрана незачем.
    kp_pause = (1.5, 3.0) if is_test else REPLY_DELAY
    for kp in chosen_list:
        try:
            await asyncio.sleep(random.uniform(*kp_pause))
            if kp.get("kp_text"):
                kp_ids = await _send_parts(event.client, peer, [kp["kp_text"]], fast=is_test)
                reply_ids += kp_ids
                reply_text += f"\n[КП «{kp.get('name')}»: {kp['kp_text']}]"
            cp = _kp_path(kp.get("kp_file"))
            if cp is not None:
                await asyncio.sleep(random.uniform(*kp_pause))
                await event.client.send_file(peer, str(cp))
                reply_text += f"\n[отправлен файл КП: {cp.name}]"
            print(f"[KP «{kp.get('name')}» -> {contact_info.get('name', contact_id)}]")
        except Exception as e:
            # Один файл не ушёл — не бросаем остальные: человек должен получить
            # хотя бы то, что доедет.
            print(f"[KP send error] contact {contact_id} / «{kp.get('name')}»: {e}")
    # Легаси: одно КП файлом на кампании (если набор КП не задан)
    if AUTO_SEND_KP and not chosen_list and not kps and reply.send_kp and kp_path is not None:
        try:
            await asyncio.sleep(random.uniform(*kp_pause))
            await event.client.send_file(peer, str(kp_path))
            reply_text += f"\n[отправлен файл КП: {kp_path.name}]"
            print(f"[KP -> {contact_info.get('name', contact_id)}] {kp_path.name}")
        except Exception as e:
            print(f"[KP send error] contact {contact_id}: {e}")

    # Согласие на встречу → создаём Zoom + событие (сетевые вызовы вне БД-блока)
    meeting = None
    # То же время уже записано — это не новая договорённость, а «ок, до встречи»
    # после неё: второй раз встречу не заводим и владельца не дёргаем.
    same_meeting = bool(reply.meeting_agreed) and await asyncio.to_thread(
        meetings.already_set, contact_id, reply.proposed_datetime)
    if reply.meeting_agreed and not same_meeting:
        meeting = await asyncio.to_thread(
            meetings.arrange, contact_info, reply.proposed_datetime,
            camp["id"] if camp else None, reply.notes, contact_id, username, contact["phone"],
        )

    with database.get_conn() as conn:
        # входящее уже записано в _record_incoming — тут только проставляем ему intent
        # (для аналитики) и сохраняем наш ответ
        conn.execute("UPDATE messages SET intent=? WHERE id=("
                     "SELECT id FROM messages WHERE contact_id=? AND direction='in' "
                     "ORDER BY id DESC LIMIT 1)", (reply.intent, contact_id))
        # АВТОСБОР ВОЗРАЖЕНИЙ. Реплику, которую агент разметил как objection,
        # складываем в базу возражений кампании — с пустым ответом. Владелец потом
        # допишет, как это отрабатывать, и строка пойдёт в промпт (_objections_block).
        # Смысл: возражения приходят из живой переписки быстрее, чем их успеваешь
        # придумать, и каждое неотработанное — это слитый лид. Пустой answer в
        # промпт не идёт: агент не импровизирует там, где владелец ещё не решил.
        if reply.intent == "objection" and camp and text_in:
            txt = " ".join(text_in.split())[:400]
            if len(txt) >= 8:
                dup = conn.execute(
                    "SELECT id FROM campaign_objections WHERE campaign_id=? "
                    "AND LOWER(objection)=LOWER(?)", (camp["id"], txt)).fetchone()
                if dup:
                    conn.execute("UPDATE campaign_objections SET hits=COALESCE(hits,0)+1, "
                                 "last_seen=datetime('now') WHERE id=?", (dup["id"],))
                else:
                    conn.execute(
                        "INSERT INTO campaign_objections (campaign_id, objection, source, "
                        "contact_id, hits, last_seen, enabled) "
                        "VALUES (?,?,'auto',?,1,datetime('now'),1)",
                        (camp["id"], txt, contact_id))
        database.add_message(conn, contact_id, "out", reply_text, intent=None,
                             account_id=account_id, tg_msg_ids=reply_ids)
        who = contact_info.get("name") or contact_info.get("person_name") or (f"@{username}" if username else str(contact_id))
        # Человек отменил созвон и нового времени пока нет: снимаем встречу, иначе
        # планировщик напомнит ему о ней (10.10.2026: «напоминаю про созвон сегодня в
        # 12:00» после вчерашнего «Нет, я в выходные занят»).
        cancelled = (meeting is None and not same_meeting and reply.meeting_cancelled
                     and database.cancel_meeting(conn, contact_id))
        if cancelled:
            database.add_event(conn, "meeting", f"❌ Созвон отменён: {who}",
                               (text_in or "").strip()[:160] or "Человек отменил созвон.",
                               level="warn", contact_id=contact_id,
                               campaign_id=camp["id"] if camp else None)
        booked = same_meeting or conn.execute(
            "SELECT 1 FROM deals WHERE contact_id=? AND stage='meeting_set'",
            (contact_id,)).fetchone() is not None
        if meeting is not None:
            database.record_meeting(
                conn, contact_id, meeting.meeting_at_iso, reply.notes,
                zoom_link=meeting.zoom_link, calendar_event_id=meeting.calendar_event_id,
            )
            if meeting.parsed and meeting.zoom_link:
                database.add_event(conn, "meeting", f"📅 Встреча назначена: {who}",
                                   f"{meeting.meeting_at_iso}", level="good", contact_id=contact_id)
            elif meeting.parsed:
                # Время есть, а подключаться некуда: не заданы ни PERMANENT_MEETING_URL,
                # ни доступы к Zoom. Договорённость в силе, но ссылку человеку надо дать
                # руками — иначе он придёт к назначенному часу в пустоту.
                database.add_event(
                    conn, "meeting", f"📅 Встреча назначена (без ссылки): {who}",
                    f"{meeting.meeting_at_iso} — ссылки на созвон нет: заполни "
                    f"PERMANENT_MEETING_URL в .env или доступы Zoom, а пока отправь ссылку сам.",
                    level="warn", contact_id=contact_id)
            else:
                # Время не превратилось в дату → нет ни Zoom-ссылки, ни события в
                # календаре, ни напоминания. Молчать тут нельзя: человек согласился на
                # созвон и без вмешательства оператора останется без адреса подключения.
                database.add_event(
                    conn, "meeting", f"⚠️ Созвон без времени: {who}",
                    f"человек согласился, но время «{meeting.meeting_at_iso}» не разобрано — "
                    f"ни Zoom-ссылки, ни напоминания. Проставь дату в карточке руками.",
                    level="warn", contact_id=contact_id)
        elif reply.intent == "not_interested":
            # Не «nurture»: отказ не является поводом для будущего дожима. Отдельный
            # статус исключает человека из любых выборок на рассылку и виден в отчёте.
            database.cancel_meeting(conn, contact_id)  # отказавшемуся о созвоне не напоминаем
            database.set_status(conn, contact_id, "refused")
            conn.execute("DELETE FROM opener_queue WHERE contact_id=?", (contact_id,))
            database.add_event(
                conn, "refused", f"🚫 Отказ: {who}",
                (text_in or "").strip()[:160] or "Человек сообщил, что предложение не интересно.",
                level="info", contact_id=contact_id, campaign_id=camp["id"] if camp else None,
                account_id=account_id,
            )
        elif booked:
            # Встреча в силе, человек просто что-то дописал: статус «встреча
            # назначена» не откатываем и второй раз тёплым лидом не объявляем.
            pass
        else:
            database.set_status(conn, contact_id, "in_dialog")
            if reply.intent in ("positive", "agreed"):
                database.add_event(conn, "lead", f"🔥 Тёплый лид: {who}",
                                   (text_in or "").strip()[:160], level="good", contact_id=contact_id)
        # Горячий лид (agent.Reply.hot) — согласился, что с ним свяжется представитель.
        # hot_since — метка «жду владельца»: тик _hot_lead_scheduler (web/app.py) через
        # HOT_LEAD_RECHECK_HOURS либо увидит, что владелец уже написал, либо напомнит
        # человеку проверить личку, продублирует презентацию и поднимет тревогу.
        if reply.hot:
            # hot_since — «ждём владельца сейчас», снимается через несколько часов.
            # lead_since — сам ФАКТ согласия, ставится один раз и не стирается: по
            # нему отчёт кампании показывает лидов (иначе после снятия hot_since
            # согласившийся человек исчезал из всех сводок).
            #
            # В кампании с родных номеров (owner_books_call) созвон ведёт сам агент, владельцу до
            # звонка делать нечего. Метка «жду владельца» глушит бота на несколько часов
            # (listener._should_reply), и 09.10.2026 «Нет, я в выходные занят» сразу
            # после «договорились» осталось без ответа. Там метку не ставим.
            stay = bool(camp and owner_books_call(camp["id"]))
            conn.execute(
                "UPDATE contacts SET hot_since=CASE WHEN ? THEN NULL ELSE datetime('now') END, "
                "lead_since=COALESCE(lead_since, datetime('now')) WHERE id=?",
                (1 if stay else 0, contact_id))
        else:
            conn.execute("UPDATE contacts SET hot_since=NULL WHERE id=?", (contact_id,))

    # Договорились о встрече в этом же ответе — владельцу придёт «Договорились о
    # встрече» со временем; второе уведомление «горячий лид» про то же сообщение
    # только дублирует его (25.09.2026 владелец получил оба подряд).
    if reply.hot and meeting is None and not same_meeting:
        print(f"[HOT] contact {contact_id}: {who} готов действовать сейчас")
        from channels import notify
        await notify.notify_hot(contact_id, text_in, camp["id"] if camp else None)

    if cancelled:
        print(f"[MEETING] contact {contact_id}: созвон отменён человеком")
        from channels import notify
        await notify.notify_meeting_cancelled(contact_id, text_in, camp["id"] if camp else None)

    if meeting is not None:
        print(f"[MEETING] contact {contact_id}: {meeting.meeting_at_iso} | "
              f"zoom={'yes' if meeting.zoom_link else 'no'} | cal={'yes' if meeting.calendar_event_id else 'no'}")
        # Ссылку клиенту СРАЗУ не шлём: до созвона может быть день-два, и в переписке
        # она тонет — человек к началу её уже не находит. Отправит планировщик за час
        # до старта, вместе с напоминанием (scheduler.REMINDER_TEMPLATE). Владельцу
        # уведомление уходит сразу и со ссылкой — ему нужно знать заранее (см. notify).
        if meeting.zoom_link:
            print(f"[MEETING] ссылка уйдёт клиенту за час до начала (напоминание)")
        from channels import notify
        await notify.notify_meeting(contact_id, meeting.meeting_at_iso, reply.notes,
                                    meeting.zoom_link, camp["id"] if camp else None)
    print(f"[reply -> {contact_info.get('name', contact_id)}] intent={reply.intent} agreed={reply.meeting_agreed}")


async def _handle_incoming(event) -> None:
    """Одиночный слушатель (--listen): найти контакт → записать входящее → ответить.
    Многоаккаунтный слушатель (channels.listener) переиспользует те же _record_incoming
    и _agent_reply, но с гейтом авто-ответа по статусу аккаунта."""
    sender = await event.get_sender()
    username = getattr(sender, "username", None)
    text_in = (event.raw_text or "").strip()
    if not text_in:
        return
    with database.get_conn() as conn:
        contact = database.find_contact_by_tg(conn, tg_user_id=int(sender.id), username=username)
    if contact is None:
        print(f"[ignore] входящее от незнакомого {sender.id} (@{username}) — не в книжке")
        return
    _record_incoming(contact["id"], text_in, username)
    await _agent_reply(event, contact["id"], username)


def _register(client: TelegramClient) -> None:
    client.add_event_handler(_handle_incoming, events.NewMessage(incoming=True, forwards=False))


class _PseudoEvent:
    """Заменитель telethon-события для ответа БЕЗ входящего апдейта.

    _agent_reply умеет отвечать только «по событию»: берёт из него клиента и чат.
    Досылка-догон (см. catchup_reply_pass) отвечает на сообщение, пришедшее ночью
    несколько часов назад, — события уже нет, а весь остальной путь (агент, встреча,
    ссылка, уведомление владельцу) нужен ровно тот же. Дублировать его второй раз
    было бы приглашением к расхождению логики, поэтому подставляем минимальный
    объект с тем же интерфейсом."""

    def __init__(self, client: TelegramClient, peer) -> None:
        self.client = client
        self._peer = peer

    async def get_input_chat(self):
        return self._peer


async def catchup_reply_pass(limit: int = 20) -> int:
    """Ответить всем, кто написал и остался без ответа — по любой причине.

    Два случая, оба про «человек написал, мы промолчали»:
      1. НЕРАБОЧЕЕ ВРЕМЯ. Ночью агент молчит намеренно (см. listener: 09:00-21:30
         МСК) — ответ в три часа ночи выдаёт автоматику вернее всего остального.
      2. АГЕНТ УПАЛ. Модель не собрала ответ (кончились кредиты, не-JSON после всех
         повторов) — см. _agent_reply. Раньше туда уходила отговорка «сорри,
         отвлекся», и она же ЛОМАЛА этот проход: последним сообщением становилось
         исходящее, диалог переставал сюда попадать, человек оставался с «секунду,
         отвечу» навсегда. Теперь при падении мы молчим — и диалог ждёт здесь.

    Берём диалоги, где последнее сообщение входящее, и отвечаем ОБЫЧНЫМ путём агента
    (_agent_reply). Это принципиально: свой текст функция не пишет ни одной буквы,
    а заново зовёт модель с промптом кампании и полной историей — поэтому поздний
    ответ идёт ПО СЦЕНАРИЮ и про паузу не упоминает. Сценарий живёт в кампании, а не
    в памяти упавшего процесса, и от задержки не теряется.

    Зовётся раз в 10 минут в рабочие часы (web/app._night_reply_scheduler), так что
    упавший вечером агент подхватывает диалог сам, как только оживёт.

    Возвращает число отвеченных. Вне рабочих часов не делает ничего.
    """
    # ВНЕ ОКНА ДОГОНЯЕМ ТОЛЬКО СВОИ ТЕСТ-НОМЕРА. Живым людям ночью не пишем — это
    # правило остаётся. Но глушить весь проход было слишком грубо: тестовый прогон
    # оператор гоняет тогда, когда проверяет сценарий, сплошь и рядом поздно вечером,
    # и молчание агента в этот момент читается как поломка — 10.09.2026 ровно так и
    # вышло (ответы в 21:51 МСК, окно закрылось в 21:30). Ниже в _agent_reply то же
    # исключение для is_test уже сделано, и антибан-докстринг его обещает — здесь
    # проход обрывался раньше, чем до него доходило дело.
    only_test = not antiban.within_work_hours()
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT m.contact_id, m.account_id, c.username "
            "FROM messages m JOIN contacts c ON c.id = m.contact_id "
            "WHERE m.id IN (SELECT MAX(id) FROM messages GROUP BY contact_id) "
            "AND m.direction='in' AND m.account_id IS NOT NULL "
            + ("AND COALESCE(c.is_test,0)=1 " if only_test else "")
            # 'lost' здесь наравне с рабочими статусами: его ставит campaign_send при
            # ЛЮБОЙ ошибке отправки, в том числе когда диалог уже идёт (одна неудачная
            # досылка — и живая переписка помечена потерянной). 10.09.2026 контакт с
            # тремя неотвеченными вопросами висел в 'lost' и в догон не попадал вовсе.
            # Ответить человеку, который нам пишет, важнее ярлыка на карточке; чужих
            # это не заденет — правом на ответ по-прежнему заведует _should_reply ниже.
            + "AND c.status IN ('in_dialog','messaged','new','lost') "
            "ORDER BY m.id LIMIT ?", (limit,)).fetchall()
        pending = [dict(r) for r in rows]
    done = 0
    for p in pending:
        acc_id = p["account_id"]
        # ТО ЖЕ правило, что и у живого слушателя: агент разговаривает только с теми,
        # кому кампания реально писала с этого аккаунта (listener._should_reply).
        # Досылка звала _agent_reply напрямую и правило обходила — 19.08.2026 из-за
        # этого личный номер владельца ночью «догнал» ответом людей, которых не было ни
        # в одной кампании: их сообщения пришли в 21:28-21:55, а бот ответил в 09:07,
        # когда открылось рабочее окно. Проверка в слушателе к тому моменту уже стояла,
        # но этот путь шёл мимо неё.
        from channels.listener import _should_reply
        if not _should_reply(acc_id, p["contact_id"]):
            print(f"[night] контакт {p['contact_id']}: не в рассылке этого аккаунта — "
                  f"молчу, разговор за оператором")
            continue
        try:
            client, _ = client_for_account(acc_id)
        except Exception as e:  # noqa: BLE001 — мёртвый аккаунт не должен рвать проход
            print(f"[night] contact {p['contact_id']}: аккаунт #{acc_id} недоступен: {e}")
            continue
        try:
            await client.connect()
            if not await client.is_user_authorized():
                print(f"[night] аккаунт #{acc_id}: сессия не авторизована — пропускаю")
                continue
            with database.get_conn() as conn:
                row = conn.execute("SELECT * FROM contacts WHERE id=?", (p["contact_id"],)).fetchone()
            peer = await _resolve_entity(client, row)
            await _agent_reply(_PseudoEvent(client, peer), p["contact_id"],
                               p["username"], account_id=acc_id)
            done += 1
            print(f"[night] ответили контакту {p['contact_id']} (утренняя досылка)")
        except Exception as e:  # noqa: BLE001
            print(f"[night] contact {p['contact_id']}: {e}")
        finally:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass
    return done


def _make_sender(client: TelegramClient):
    """Отдаёт планировщику способ отправки: Action → сообщение в TG."""
    async def send(action) -> None:
        if not action.tg_user_id:
            print(f"[scheduler skip] {action.kind} contact {action.contact_id}: нет tg_user_id")
            return
        await asyncio.sleep(random.uniform(*REPLY_DELAY))
        # B1: дожим/напоминание тоже шлём человекоподобно (печатает… + по частям)
        parts = [c for c in action.text.split("\n\n") if c.strip()] or [action.text]
        action.tg_msg_ids = await _send_parts(client, int(action.tg_user_id), parts)
        print(f"[scheduler {action.kind}] -> {action.name or action.contact_id}")
    return send


# --------------------------------------------------------------------------- #
#  Точки входа                                                                 #
# --------------------------------------------------------------------------- #
async def _main(outreach: int | None, listen: bool, scheduler: bool = False) -> None:
    from agent import llm
    if not llm.available(config.agent_model()):
        print(f"Нет ключа под модель «{config.agent_model()}» в .env — агент не сможет отвечать.")
        return
    database.init_db()
    client = _build_client()
    await client.start()  # при первом запуске спросит номер и код в консоли
    me = await client.get_me()
    print(f"Подключён как @{me.username or me.id}")

    if outreach:
        await run_outreach(client, outreach)

    if scheduler:
        import scheduler as sched  # напоминания + дожим через этот же аккаунт
        asyncio.create_task(sched.run_loop(_make_sender(client)))
    if listen:
        _register(client)
        print("Слушаю входящие. Ctrl+C для остановки.")
        await client.run_until_disconnected()
    elif scheduler:
        await asyncio.Event().wait()  # только планировщик
    else:
        await client.disconnect()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Telegram-адаптер AXIOM")
    p.add_argument("--outreach", type=int, metavar="N", help="разослать до N первых сообщений")
    p.add_argument("--listen", action="store_true", help="слушать входящие и отвечать")
    p.add_argument("--scheduler", action="store_true", help="крутить напоминания + дожим")
    p.add_argument("--run", type=int, metavar="N", help="разослать N, слушать и крутить планировщик")
    p.add_argument("--night-replies", action="store_true",
                   help="ответить тем, кто написал ночью (утренняя досылка)")
    args = p.parse_args()

    if args.night_replies:
        n = asyncio.run(catchup_reply_pass())
        print(f"утренняя досылка: отвечено {n}")
    elif args.run is not None:
        asyncio.run(_main(outreach=args.run, listen=True, scheduler=True))
    elif args.outreach is not None and not args.listen:
        asyncio.run(_main(outreach=args.outreach, listen=False, scheduler=args.scheduler))
    elif args.listen or args.scheduler:
        asyncio.run(_main(outreach=None, listen=args.listen, scheduler=args.scheduler))
    else:
        p.print_help()
