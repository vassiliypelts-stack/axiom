"""Многоаккаунтный слушатель входящих Telegram.

Держит подключёнными СРАЗУ все боевые/прогреваемые аккаунты (а не только главный из
.env) и на каждое входящее сообщение от известного контакта:
  • ВСЕГДА пишет его в книжку → сразу видно в разделе «Диалоги»;
  • авто-отвечает ИИ-агентом ТОЛЬКО с активных аккаунтов (прогреваемые молчат — чтобы
    не спалиться раньше времени и не зациклиться на взаимном прогреве между аккаунтами).

Незнакомые отправители (в т.ч. сообщения прогрева между самими аккаунтами) молча
игнорируются — они не в таблице контактов.

Запуск:
  • автоматически из веб-пульта (фоновый поток при старте сервера, start_in_thread);
  • вручную:  python -m channels.listener
"""
from __future__ import annotations

import asyncio
import datetime
import logging
import re
from pathlib import Path

from telethon import events
from telethon.sessions import StringSession
from telethon.tl.types import User

import config
from channels import antiban
from channels.telegram import _agent_reply, _record_incoming, build_client
from db import database

# Дохлые прокси у прогреваемых аккаунтов заваливают консоль сервера простынёй
# «Attempt N at connecting failed…» (внутренние ретраи Telethon). Сервер от этого не
# падает, но выглядит «сломанным». Глушим этот шум — осмысленные строки пишем сами.
logging.getLogger("telethon").setLevel(logging.CRITICAL)

_LOG = config.DB_PATH.parent / "logs" / "listener.log"
_MEDIA_DIR = config.DB_PATH.parent / "message_media"

CLIENTS: dict[int, object] = {}                 # acc_id -> подключённый TelegramClient
# Аккаунты, к которым слушатель прямо сейчас подключается (ещё не в CLIENTS). Их тоже
# публикуем как «держу»: иначе модуль, забронировавший аккаунт в эти секунды, увидел бы
# «слушатель его не держит» и подключился бы вторым — см. channels/session_lease.py.
CONNECTING: set[int] = set()
_LOOP: "asyncio.AbstractEventLoop | None" = None  # event loop потока слушателя (для shutdown)
STATUS: dict = {"started": None, "accounts": {}, "hits": 0, "enabled": True}  # снимок для веб-статуса
# [(niche_id, [ключи], режим охоты), ...] — кэш ниш. Режим лежит рядом с ключами,
# чтобы решение «нужна ли эта находка» принималось без похода в базу на каждое
# сообщение чата (их бывают сотни в минуту).
_NICHES: list[tuple[int | None, list[str], str]] = []
# contact_id -> замок «по этому диалогу уже готовится ответ». Человек часто дробит
# мысль на два-три сообщения подряд, и без замка каждое поднимало свою генерацию:
# вживую пришли два почти одинаковых приветствия. Держим в памяти процесса —
# слушатель один, переживать перезапуск такому состоянию не нужно.
_REPLY_LOCKS: dict[int, "asyncio.Lock"] = {}

CONNECT_TIMEOUT = 15    # сек на подключение одного аккаунта (дохлый прокси не повесит всё)
RECHECK_SEC = 30        # как часто пере-сканировать: новые логины / отвалившиеся / быстрый фейловер прокси
POLL_SEC = 5            # с какой дробностью проверять тумблер «Стоп/Пуск» внутри паузы

# heal() раздаёт прокси из общего пула: два одновременных вызова выберут один и тот же
# свободный адрес. Пускаем строго по одному (см. вызов в _try).
_HEAL_LOCK = asyncio.Lock()

# Соединение, оборванное бесплатным MTProto-прокси, у Telegram живёт ещё какое-то время:
# прокси не передаёт ему закрытие. Если в это окно тот же ключ придёт снова (а у
# публичного прокси выходных адресов несколько) или через ДРУГОЙ прокси — Telegram видит
# ключ с двух IP и сжигает его (AuthKeyDuplicatedError). 18–20.10.2026 так сгорели
# 16 аккаунтов: «отключён» → через 2–3 с снова «слушаю» → через минуту ключ мёртв; или
# таймаут → heal подставил другой прокси → ещё таймаут → ещё замена → ключ мёртв.
# Поэтому: после обрыва ждём RECONNECT_COOLDOWN_SEC, а IP меняем, только если аккаунт
# не был на связи дольше SWAP_COOLDOWN_SEC. Входящие за паузу не теряются — _connect
# догоняет их через catch_up().
RECONNECT_COOLDOWN_SEC = 180
SWAP_COOLDOWN_SEC = 15 * 60
_DROPPED_AT: dict[int, float] = {}   # acc_id -> когда слушатель увидел обрыв
_LIVE_AT: dict[int, float] = {}      # acc_id -> когда соединение последний раз было живо
_FAILS: dict[int, int] = {}          # acc_id -> неудач подряд, когда и замены прокси не нашлось
RETRY_MAX_SEC = 30 * 60              # потолок паузы между такими попытками


def _retry_delay(fails: int) -> int:
    """Пауза перед следующей попыткой: 3, 6, 12, 24, 30, 30… минут.

    Аккаунт, которому не нашлось живого прокси, бесполезно дёргать каждые
    RECHECK_SEC: за 45 секунд бесплатные списки не обновятся. Растущая пауза
    экономит и лог, и попытки, а потолок держит аккаунт в обойме — как только
    прокси появится, он вернётся сам, без ручного вмешательства."""
    return min(RECONNECT_COOLDOWN_SEC * (2 ** max(0, fails - 1)), RETRY_MAX_SEC)
_STARTED_AT: float = 0.0             # старт слушателя: после OOM-рестарта старые соединения
                                     # не закрыты штатно, и сменить IP сразу тоже нельзя


async def _enabled() -> bool:
    """Тумблер «слушать/не слушать» из пульта. Живёт в settings, а не в памяти процесса:
    поток демонский и переживает только рестарт сервера — намерение оператора должно
    пережить его тоже.

    Читаем в отдельном потоке: sqlite3.connect + PRAGMA busy_timeout=30000 — блокирующий
    вызов, а дёргается он раз в POLL_SEC. Прямо в event loop он на время конкуренции с
    писателями пульта морозил ВСЕХ подключённых клиентов (входящие ждали бы до 30 сек).
    """
    def _read() -> bool:
        with database.get_conn() as conn:
            return database.get_setting(conn, "listener_enabled", "on") != "off"
    return await asyncio.to_thread(_read)


def _chatscan_on() -> bool:
    """Сканировать ли ЧАТЫ по ключам ниш.

    Слушатель делает два разных дела одним подключением: ловит ответы клиентов в
    личке (это переписка кампании) и ищет ключевые слова в群 чатах (это лидген).
    Раньше их глушил один тумблер: выключаешь мониторинг чатов — вместе с ним
    перестают приходить и ответы живых людей, которым мы сами написали. Именно
    так агент и «замолчал»: слушатель стоял остановленным.

    Личка теперь не зависит от этой настройки вообще — ответы клиентов приходят
    всегда, пока слушатель поднят.
    """
    try:
        with database.get_conn() as conn:
            return database.get_setting(conn, "chatscan_enabled", "on") != "off"
    except Exception:  # noqa: BLE001 — настройка не критична, по умолчанию слушаем
        return True


def _load_niches() -> list[tuple[int | None, list[str], str]]:
    """Активные ниши (ключи + режим охоты) из БД. Пусто → слушаем только личку."""
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT id, keywords, COALESCE(hunt_mode,'clients') AS hunt_mode "
            "FROM niches WHERE active=1").fetchall()
    out: list[tuple[int | None, list[str], str]] = []
    for r in rows:
        kws = [k.strip().lower() for k in (r["keywords"] or "").split(",") if k.strip()]
        if kws:
            out.append((r["id"], kws, r["hunt_mode"]))
    return out


def _hunt_mode(niche_id: int | None) -> str:
    """Кого ловит эта ниша: clients | vendors | all. Берём из кэша ниш, который
    и так обновляется раз в круг supervise — лезть в базу на каждое сообщение чата
    накладно, а меняется настройка редко (галочка в интерфейсе)."""
    for nid, _kws, mode in _NICHES:
        if nid == niche_id:
            return mode or "clients"
    return "clients"


def _match_niche(text: str):
    low = text.lower()
    for nid, kws, _mode in _NICHES:
        for kw in kws:
            if kw in low:
                return nid, kw
    return None


def _display_name(u) -> str:
    name = " ".join(x for x in [getattr(u, "first_name", None),
                                getattr(u, "last_name", None)] if x).strip()
    return name or (getattr(u, "username", None) and f"@{u.username}") or str(getattr(u, "id", "?"))


def _log(msg: str) -> None:
    line = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line)
    try:
        _LOG.parent.mkdir(parents=True, exist_ok=True)
        _rotate_if_big(_LOG)
        with open(_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:  # noqa: BLE001
        pass


# Слушатель пишет строку «итог: слушаю N из M» каждые 36 секунд круглосуточно, и у
# файла не было НИКАКОГО предела: к 10.11.2026 listener.log разросся до 173 МБ при
# 3.5 ГБ свободного места на диске. Для SQLite кончающееся место — это «database is
# locked», а для нас это уже оплачено потерей аккаунтов: 28.10 база не отвечала с
# 09:00:49 до 09:03:30, слушатель в это время не смог прочитать журнал брони
# (session_leases), пошёл подключаться вслепую — и 11 аккаунтов легли одной секундой
# в 09:04:46 с AuthKeyDuplicatedError. Поэтому лог обязан иметь потолок.
_LOG_MAX_BYTES = 20 * 1024 * 1024     # потолок одного файла
_LOG_KEEP_BYTES = 4 * 1024 * 1024     # сколько хвоста оставляем при обрезке


def _rotate_if_big(path, max_bytes: int = _LOG_MAX_BYTES,
                   keep_bytes: int = _LOG_KEEP_BYTES) -> None:
    """Обрезать лог, оставив последний хвост, если файл перерос потолок.

    Пишем НА МЕСТЕ (открываем 'r+' и переписываем начало), а не через новый файл с
    переименованием: лог открыт на запись этим же процессом, и подмена inode увела бы
    дальнейшие строки в удалённый файл. Хвост важнее головы — разбор поломки всегда
    идёт от последних строк."""
    try:
        if path.stat().st_size <= max_bytes:
            return
    except OSError:
        return
    try:
        with open(path, "r+b") as f:
            f.seek(-keep_bytes, 2)
            tail = f.read()
            # Отрезаем первую (вероятно обрубленную на середине) строку.
            nl = tail.find(b"\n")
            if nl != -1:
                tail = tail[nl + 1:]
            f.seek(0)
            f.write(b"--- older lines trimmed (log size cap) ---\n")
            f.write(tail)
            f.truncate()
    except OSError:
        pass


def _knock_pitch_due(contact_id: int) -> bool:
    """Этот контакт ответил на тихий стук и ещё не получил питч?

    Признак — непустой campaign_contacts.knock_at: его ставит warmup._knock и
    снимает отправка питча. Гейт намеренно узкий: если человек уже получал
    основное сообщение кампании (sent_at), стук был лишним и питч не повторяем.
    """
    with database.get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM campaign_contacts WHERE contact_id=? AND knock_at IS NOT NULL "
            "AND sent_at IS NULL LIMIT 1", (contact_id,)).fetchone()
    return bool(row)


def _knock_dialog_moved_on(contact_id: int) -> bool:
    """После стука человеку уже писали что-то кроме самого стука.

    Метку knock_at снимает только ветка питча ниже. Если человек ответил на стук
    ночью, ответ уходит утром через планировщик ночных ответов, и метка остаётся
    висеть: 29.09.2026 Ася (#17851) ответила «Здравствуйте, да» в 07:51 МСК, утром
    агент рассказал ей про проект, а 01.10 на её «Не интересует !!!» система
    приняла отказ за отклик на стук и отправила питч ещё раз."""
    with database.get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM messages m JOIN campaign_contacts cc ON cc.contact_id=m.contact_id "
            "WHERE m.contact_id=? AND cc.knock_at IS NOT NULL AND m.direction='out' "
            "AND m.ts > datetime(cc.knock_at, '+60 seconds') LIMIT 1", (contact_id,)).fetchone()
    return bool(row)


# Отказ в ответ на стук: «нет», «не интересует», «не пишите». Питч на это — ровно то,
# за что жалуются в спам. Такой ответ отдаём агенту: он видит историю, ответит
# по-человечески и сам поставит статус «отказ».
_KNOCK_REFUSAL = re.compile(
    r"(^\s*нет\b|не\s*интерес|не\s*надо|не\s*нужн|не\s*пиш|отстань|отпишит|спам|"
    r"не\s*беспоко|удалите|\bstop\b|\bстоп\b)", re.IGNORECASE)


def _own_knock_campaign(contact_id: int) -> int | None:
    """Кампания, которая постучалась этому контакту и ждёт ответа, и на ответ которой
    должен отвечать её агент, а не общий крымский питч: со своим стуком
    (campaigns.quiet_opener_template) или с первым сообщением не про крымские
    комментарии (_knock_pitch_fits). Нет такой — None."""
    from channels.campaign_send import own_knock_template
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT c.* FROM campaign_contacts cc JOIN campaigns c ON c.id=cc.campaign_id "
            "WHERE cc.contact_id=? AND cc.knock_at IS NOT NULL AND cc.sent_at IS NULL "
            "ORDER BY cc.knock_at DESC", (contact_id,)).fetchall()
    for r in rows:
        if own_knock_template(dict(r)) or not _knock_pitch_fits(dict(r)):
            return r["id"]
    return None


def _knock_pitch_fits(camp: dict) -> bool:
    """Общий питч после стука (warmup.KNOCK_PITCH: «Обратил внимание на вас в
    комментариях в крымских каналах… сообщество… миндальный сад») написан под
    холодную крымскую кампанию, где человека нашли в комментариях. Годится он только
    кампании, чьё первое сообщение говорит о том же. 07.12.2026 он ушёл тёплой базе
    ЭСК (9422): человеку, которого знают лично, «заметил вас в комментариях», а в
    очереди со стуком ждали ещё «ИИ‑Прорыв» (9411) и та же 9422. Остальным кампаниям
    на ответ на стук отвечает их собственный агент (ветка «свой стук»)."""
    tpl = (camp.get("message_template") or "").lower()
    return "крымск" in tpl and "коммент" in tpl


def _should_reply(acc_id: int, contact_id: int | None = None) -> bool:
    """Авто-отвечать ли с этого аккаунта прямо сейчас.

    ГЛАВНОЕ: агент общается только с теми, кому кампания ФАКТИЧЕСКИ писала с этого
    аккаунта (строка в campaign_contacts). Все прочие — не его собеседники, даже если
    их карточка есть в книжке: туда людей кладут парсинг чатов, импорт и обогащение,
    безо всякой рассылки. Написал такой человек сам — входящее ложится в «Диалоги»,
    и отвечает оператор, а не бот.

    Раньше правилом было «аккаунт active → отвечаем всем подряд», и этого хватало,
    чтобы бот заговорил с кем угодно из базы. Ступень прогрева при этом значения не
    имеет: рассылка отбирает команду по `status <> 'banned'` (campaign_send._team),
    то есть пишет и с прогреваемых аккаунтов, и человек, ответивший на такое письмо,
    обязан получить ответ — по факту записи в campaign_contacts, а не по статусу.

    «Родной» (protected) аккаунт — ОСОБЫЙ случай, а не частность «status='active'».
    Личный номер хозяина слушаем (см. _listenable), но ярлык «active → отвечаем
    всем» тут запрещён категорически: это переписка с мамой, друзьями, партнёрами,
    и агент не имеет права встрять в неё только потому, что случайный собеседник
    когда-то попал в таблицу контактов. Разрешаем ответ ТОЛЬКО пока аккаунт СЕЙЧАС
    состоит в команде той же кампании, что написала этому человеку — не «когда-то
    писали», см. проверку через campaign_accounts ниже.

    ГОРЯЧИЙ ЛИД (contacts.hot_since) — бот на паузу. 13.08.2026 живой прогон: человек
    согласился на звонок «прямо сейчас», агент это честно уловил (agent.Reply.hot,
    notify.notify_hot уже шлёт оператору личку) — но САМ продолжал бы отвечать на
    любое следующее сообщение, хотя разговор по факту уже передан оператору (тот
    должен позвонить). Дальнейшие реплики бота поверх реального звонка — это и
    задвоенный контакт с лидом, и бот, отвечающий за оператора, которого лид не
    просил. hot_since снимает web/app.py._hot_lead_scheduler — если владелец не
    написал человеку за HOT_LEAD_RECHECK_HOURS (3 ч), бот напоминает тому проверить
    личку, дублирует презентацию и поднимает тревогу владельцу, после чего очищает
    hot_since; до этого момента новые входящие от контакта в книжку
    по-прежнему пишутся (см. _record_incoming выше по коду), просто без авто-ответа."""
    with database.get_conn() as conn:
        if database.get_setting(conn, "tg_auto_reply", "on") != "on":
            return False
        if contact_id:
            hot = conn.execute("SELECT hot_since FROM contacts WHERE id=?",
                               (contact_id,)).fetchone()
            if hot and hot["hot_since"]:
                return False
        row = conn.execute("SELECT status, COALESCE(protected,0) protected FROM accounts "
                           "WHERE id=?", (acc_id,)).fetchone()
        if not row:
            return False
        if row["status"] == "banned" or not contact_id:
            return False
        # ГЛАВНОЕ ПРАВИЛО: агент разговаривает ТОЛЬКО с теми, кому кампания реально
        # писала с ЭТОГО аккаунта. Раньше «активный» аккаунт отвечал кому угодно, чей
        # contact_id нашёлся в книжке, — а книжка полна людей, которых туда положил
        # парсинг чатов, импорт и обогащение, безо всякой рассылки. Любой такой человек,
        # написав нашему номеру сам, получал ответ бота: он этого не просил, и мы ему
        # ничего не отправляли. Проверяем по campaign_contacts — это список тех, кому
        # рассылка фактически ушла (строка появляется в момент отправки, см.
        # campaign_send и warmup._ca_mix). Нет строки — молчим, входящее просто
        # ложится в «Диалоги», и оператор решает сам.
        #
        # Побочно закрывается взаимный прогрев: аккаунты греются перепиской между собой,
        # но друг друга в campaign_contacts нет, поэтому агент в эту переписку не лезет.
        in_list = conn.execute(
            "SELECT 1 FROM campaign_contacts WHERE contact_id=? AND account_id=? LIMIT 1",
            (contact_id, acc_id)).fetchone()
        if not in_list:
            # ЗАПАСНОЙ ПРИЗНАК — ФАКТ ПЕРЕПИСКИ. Строка в campaign_contacts не вечная:
            # «🔄 Обнулить тест» удаляет её намеренно (см. app.campaign_test_reset), а
            # рассылка потом дописывает опенер с ДРУГОГО аккаунта команды. В зазоре
            # получалось так: человеку написали и он ответил, но пары (контакт, этот
            # аккаунт) в списке уже/ещё нет — агент молчал, хотя диалог живой.
            # 10.09.2026 на живом тесте так утонули оба своих номера (913 и 988):
            # опенеры уходили, ответы «что предлагаете?» / «и???» ложились в
            # «Диалоги», и ни на один агент не ответил.
            #
            # Само правило не ослабляем: мы по-прежнему разговариваем ТОЛЬКО с теми,
            # кому МЫ написали С ЭТОГО аккаунта — просто спрашиваем об этом не список
            # рассылки, а сами сообщения. Взаимный прогрев сюда не попадает: наши
            # аккаунты пишут друг другу напрямую, минуя messages контакта.
            wrote = conn.execute(
                "SELECT 1 FROM messages WHERE contact_id=? AND account_id=? "
                "AND direction='out' LIMIT 1", (contact_id, acc_id)).fetchone()
            if not wrote:
                return False
            # Но собеседник — НАШ ЖЕ номер (взаимный прогрев WhatsApp: ~/wa_warm пишет
            # через wa_outbox, и исходящие ложатся в messages контакта). Кампания этому
            # «контакту» с этого номера не писала, значит это прогрев, а не диалог.
            # 12.12.2026 агент 8660 отвечал родному 702 сценарием архивной Banzai 9421
            # («запись в Атакент»), потому что последней 702 писала именно она. Тест
            # кампании сюда не попадает: он оставляет строку в campaign_contacts.
            phone = conn.execute("SELECT phone FROM contacts WHERE id=?",
                                 (contact_id,)).fetchone()
            digits = "".join(ch for ch in ((phone["phone"] if phone else "") or "") if ch.isdigit())[-10:]
            if digits and conn.execute(
                    "SELECT 1 FROM accounts WHERE substr(replace(replace(replace(phone,'+',''),' ',''),'-',''), -10)=? "
                    "LIMIT 1", (digits,)).fetchone():
                return False
        if not row["protected"]:
            return True
        # РОДНОЙ аккаунт: сверх общего правила — разрешаем ответ, только если он ПРЯМО СЕЙЧАС состоит в
        # команде кампании, которая переписывается с этим контактом — не просто
        # «когда-то написал». Раньше проверялось голым фактом из messages без
        # срока и без привязки к текущей команде: 14.08.2026 на живом прогоне
        # родной номер хозяина (protected, снят с команды ещё в августе) продолжал
        # как ни в чём не бывало отвечать в двух старых диалогах, начатых через
        # ЦА-микс прогрева ДО того, как аккаунт пометили родным — агент довёл один
        # разговор до «назначена встреча» с живым человеком, которого хозяин лично
        # знает. Снятие protected/удаление из команды не останавливало это НИКОГДА:
        # разрешение выдавалось раз и навсегда первой строкой в messages. Теперь
        # разрешение живёт ровно столько, сколько аккаунт числится в команде той
        # же кампании, что и переписка — убрали из команды, разговор глохнет сам,
        # человек продолжает видеть только оператора-хозяина, а не бота.
        started = conn.execute(
            "SELECT 1 FROM campaign_contacts cc "
            "JOIN campaign_accounts ca ON ca.campaign_id=cc.campaign_id AND ca.account_id=cc.account_id "
            "WHERE cc.contact_id=? AND cc.account_id=? LIMIT 1",
            (contact_id, acc_id)).fetchone()
    return bool(started)


def _listenable() -> list[dict]:
    """Кого слушаем: есть авторизованная сессия, не забанен.

    «Родные» (protected) аккаунты — тоже здесь: 07-08.08.2026 кампания писала с
    protected-аккаунта Василия, человек отвечал, а слушатель его не подключал вовсе
    — ответ не попадал НИКУДА (ни в «Диалоги», ни агенту), до созвона дойти было
    физически нечем. Личная переписка от этого не страдает: авто-ответ агента для
    protected режется отдельно, в _should_reply, а не здесь на уровне подключения."""
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM accounts WHERE tg_session IS NOT NULL AND tg_session<>'' "
            "AND status IN ('active','warming','paused') "
            # Сессию, которую Telegram уже отозвал, переподключать нечем: круг идёт
            # раз в 30 сек, и эти попытки не просто шумели в логе — они совпадали с
            # ручным входом оператора и давали второй коннект на тот же ключ,
            # отчего свежий логин сгорал через пару минут (AuthKeyDuplicatedError).
            # Оживает аккаунт повторным входом в «Аккаунтах»: тот пишет новую
            # сессию и сбрасывает session_state, и мы снова его берём.
            "AND COALESCE(session_state,'') NOT IN ('revoked','dead','banned')"
        ).fetchall()
    return [dict(r) for r in rows]


def _unknown_sender_notice(acc_id: int, sender, username: str | None, text: str) -> None:
    """Написал тот, кого нет в книжке. Наши же аккаунты (взаимный прогрев) пропускаем
    молча, живого человека — в колокольчик, не чаще раза в 15 минут на отправителя."""
    import time
    uname = (username or "").lstrip("@").lower()
    phone = (getattr(sender, "phone", "") or "").lstrip("+")
    try:
        with database.get_conn() as conn:
            if uname or phone:
                mine = conn.execute(
                    "SELECT 1 FROM accounts WHERE (LOWER(REPLACE(COALESCE(username,''),'@','')) = ? "
                    "AND ? <> '') OR (REPLACE(COALESCE(phone,''),'+','') = ? AND ? <> '')",
                    (uname, uname, phone, phone)).fetchone()
                if mine:
                    return                       # свои греются друг о друга — это норма
            key = f"unknown_sender_ts_{sender.id}"
            if (time.time() - float(database.get_setting(conn, key, "0") or 0)) < 900:
                return
            database.set_setting(conn, key, str(time.time()))
            who = f"@{username}" if username else f"id{sender.id}"
            database.add_event(
                conn, "agent_error", f"🔇 Написал незнакомец: {who}",
                f"«{text[:160]}»\n\nЭтого человека нет в книжке, поэтому диалог не заведён и агент "
                f"не отвечает. Если это твой тест — добавь номер в контакты кампании; если живой "
                f"лид — заведи карточку и ответь вручную.",
                level="warn", account_id=acc_id)
    except Exception:  # noqa: BLE001 — уведомление не должно ронять слушатель
        pass


async def _transcribe_voice(contact_id: int, path: Path, mime: str | None) -> str | None:
    """Текст голосового или None. Расшифровываем только тех, кому писала кампания:
    слушатель стоит и на личных номерах владельца, а голосовые его близких во внешний
    сервис уходить не должны."""
    with database.get_conn() as conn:
        ours = conn.execute("SELECT 1 FROM campaign_contacts WHERE contact_id=? LIMIT 1",
                            (contact_id,)).fetchone()
    if not ours:
        return None
    from integrations import stt
    return await asyncio.to_thread(stt.transcribe, path, mime)


async def _handle_private(event, acc_id: int) -> None:
    """Личка: ответ известного контакта → в «Диалоги» (+ авто-ответ с активных)."""
    sender = await event.get_sender()
    username = getattr(sender, "username", None)
    text_in = (event.raw_text or "").strip()
    if not text_in:
        if not event.media:
            return  # пустой апдейт (реакция, закреп и т.п.) — правда нечего показывать
        # Голосовое/фото/файл без подписи: raw_text у него пустой, и это молча
        # выходило через return выше — контакт написал, а в «Диалоги» не попадало
        # НИЧЕГО, неотличимо от «агент проигнорировал». Слушать/распознавать голос
        # агент не умеет, но скрывать сам факт обращения нельзя — фиксируем
        # заглушкой, чтобы было видно в карточке и чтобы агент мог сам попросить
        # написать текстом, а не молчать в ответ на молчание.
        kind = ("голосовое" if getattr(event, "voice", False) else
                "видео-кружок" if getattr(event, "video_note", False) else
                "фото" if getattr(event, "photo", False) else
                "видео" if getattr(event, "video", False) else
                "файл")
        text_in = f"[{kind}]"
    with database.get_conn() as conn:
        contact = database.find_contact_by_tg(
            conn, tg_user_id=int(sender.id), username=username)
    if contact is None:
        # Незнакомец. Обычно это взаимный прогрев (наши же аккаунты пишут друг другу) —
        # такое молчим. А вот живой человек, которого нет в книжке, — это потерянный
        # ответ: он писал НАМ, а мы не показали его нигде. Раньше обе ситуации молча
        # выходили через один return, и «мне ответили, а в пульте пусто» было
        # невозможно отличить от поломки.
        _unknown_sender_notice(acc_id, sender, username, text_in)
        return
    media = None
    if event.media:
        # Копия делается пока у нас есть живое подключение слушателя: позднее
        # открыть второй клиент ради файла опасно для сессии Telegram.
        try:
            _MEDIA_DIR.mkdir(parents=True, exist_ok=True)
            doc = getattr(event.message, "document", None)
            name = next((getattr(a, "file_name", None) for a in (getattr(doc, "attributes", None) or [])
                         if getattr(a, "file_name", None)), None)
            suffix = Path(name or getattr(getattr(event.message, "file", None), "ext", "") or "").suffix
            target = _MEDIA_DIR / f"{acc_id}_{contact['id']}_{event.message.id}{suffix}"
            saved = await event.download_media(file=str(target))
            if saved:
                saved_path = Path(saved)
                media = {"path": saved_path.name, "name": name or saved_path.name,
                         "mime": getattr(getattr(event.message, "file", None), "mime_type", None)}
        except Exception as exc:  # сохранение не должно задержать ответ клиенту
            _log(f"[#{acc_id}] не сохранил вложение от {username or sender.id}: {exc}")
    if media and text_in in ("[голосовое]", "[видео-кружок]"):
        said = await _transcribe_voice(contact["id"], _MEDIA_DIR / media["path"], media["mime"])
        if said:
            # Метку оставляем: оператор в «Диалогах» видит, что это было голосом, а
            # агент по правилу из промпта отвечает на текст после неё.
            text_in = f"{text_in} {said}"
            _log(f"[#{acc_id}] 🎙 расшифровал голос от {username or sender.id}")
    _record_incoming(contact["id"], text_in, username, account_id=acc_id, media=media)
    _log(f"[#{acc_id}] ← {username or sender.id}: {text_in[:60]!r} (сохранено в Диалоги)")
    # НОЧЬЮ ЖИВЫМ ЛЮДЯМ НЕ ПИШЕМ (09:00–21:30 МСК). Ответ в три часа ночи — это и
    # потерянный лид (утром прочитают вполуха), и явный признак автоматики для
    # Telegram. Сообщение уже сохранено, ответ уйдёт утром: его подберёт планировщик
    # (scheduler._night_replies). Исключения — свои тест-номера и «родные» (protected)
    # аккаунты: и то и другое личная переписка/проверка, а не холодная рассылка, риск
    # для антибана и потери лида тут другой. «Родные тоже тестовые» — прямая просьба
    # оператора не душить ночным окном личные чаты.
    is_test = bool(dict(contact).get("is_test") or 0)
    with database.get_conn() as conn:
        acc_row = conn.execute("SELECT COALESCE(protected,0) protected FROM accounts "
                               "WHERE id=?", (acc_id,)).fetchone()
    is_protected = bool(acc_row and acc_row["protected"])
    if not is_test and not is_protected and not antiban.within_work_hours():
        wake = antiban.next_work_start()
        with database.get_conn() as conn:
            database.add_event(
                conn, "agent_paused", "🌙 Ответ отложен до утра",
                f"Контакт #{contact['id']} написал в нерабочее время "
                f"({antiban.msk_now():%H:%M} МСК). Агент ответит после "
                f"{wake:%d.%m %H:%M} МСК — ночью живым людям не пишем.",
                level="info", contact_id=contact["id"], account_id=acc_id)
        _log(f"[#{acc_id}] 🌙 контакт {contact['id']}: ночь, ответ отложен до {wake:%d.%m %H:%M} МСК")
        return
    # ОТВЕТ НА ТИХИЙ СТУК. Прогреваемый номер написал «Здравствуйте, Максим?» и
    # человек откликнулся — значит, личку читает. Только теперь уходит питч, вторым
    # сообщением: до ответа мы про проект молчим, в этом весь смысл режима. Дальше
    # диалог ведёт обычный агент кампании, как после любого первого касания, поэтому
    # снимаем метку и выходим — агент подключится со следующей реплики человека.
    knock_due = _knock_pitch_due(contact["id"])
    if knock_due and (_knock_dialog_moved_on(contact["id"]) or _KNOCK_REFUSAL.search(text_in or "")):
        # Стук уже отработал (диалог ушёл дальше) или человек отказался — питч не шлём.
        # Метку снимаем, и ответ готовит обычный агент кампании ниже: он видит всю
        # историю и отказ обработает как отказ.
        with database.get_conn() as conn:
            conn.execute("UPDATE campaign_contacts SET knock_at=NULL, "
                         "sent_at=COALESCE(sent_at, datetime('now')) "
                         "WHERE contact_id=? AND knock_at IS NOT NULL", (contact["id"],))
        _log(f"[#{acc_id}] контакт {contact['id']}: метка стука снята без питча "
             f"(диалог уже шёл или это отказ) — отвечает агент")
        knock_due = False
    own_knock_cid = _own_knock_campaign(contact["id"]) if knock_due else None
    if own_knock_cid:
        # У кампании свой стук («Привет, Илья! Как поживаешь?»). Общий KNOCK_PITCH про
        # Крым сюда не идёт: человек ответил на дружеский вопрос, и ответить ему должен
        # агент кампании, с учётом того, что он написал. Стук становится первым
        # касанием, дальше обычный диалог.
        with database.get_conn() as conn:
            database.set_status(conn, contact["id"], "messaged")
            conn.execute("UPDATE campaign_contacts SET knock_at=NULL, sent_at=datetime('now') "
                         "WHERE contact_id=? AND knock_at IS NOT NULL", (contact["id"],))
            database.add_event(
                conn, "campaign_send", "👋 Ответил на стук",
                f"Контакт #{contact['id']} откликнулся на приветствие. Дальше отвечает "
                f"агент кампании.", level="good", contact_id=contact["id"],
                campaign_id=own_knock_cid, account_id=acc_id)
    elif knock_due:
        try:
            from channels.warmup import personal_knock_pitch
            # Первая фраза — от профиля человека, если досье есть (модель, до 40 с).
            pitch = await asyncio.to_thread(personal_knock_pitch, contact["id"])
            sent = await event.respond(pitch)
        except Exception as e:  # noqa: BLE001
            _log(f"[#{acc_id}] питч после стука не ушёл: {e}")
        else:
            with database.get_conn() as conn:
                # Без account_id и id сообщения пульт рисует ушедший питч «не доставлено».
                database.add_message(conn, contact["id"], "out", pitch, intent=None,
                                     account_id=acc_id,
                                     tg_msg_ids=[sent.id] if getattr(sent, "id", None) else None)
                database.set_status(conn, contact["id"], "messaged")
                conn.execute("UPDATE campaign_contacts SET knock_at=NULL, sent_at=datetime('now') "
                             "WHERE contact_id=? AND knock_at IS NOT NULL", (contact["id"],))
                database.add_event(
                    conn, "campaign_send", "👋 Ответил на стук — ушёл питч",
                    f"Контакт #{contact['id']} откликнулся на короткое приветствие "
                    f"с прогреваемого номера. Отправлено основное сообщение кампании.",
                    level="good", contact_id=contact["id"], account_id=acc_id)
            _log(f"[#{acc_id}] → питч после стука контакту {contact['id']}")
        return
    if _should_reply(acc_id, contact["id"]):
        # ОДИН ОТВЕТ НА ОЧЕРЕДЬ СООБЩЕНИЙ. Человек редко пишет одной фразой: «здрась,
        # это я» и следом «что хотели?» — два апдейта Telegram, и раньше каждый
        # запускал свою генерацию. Вживую пришло два почти одинаковых приветствия
        # подряд, вдобавок с разным содержимым: параллельные запросы читали карточку
        # в разные моменты. Лок на контакт: пока один ответ готовится, остальные
        # апдейты только сохраняются в «Диалоги» — их текст агент всё равно увидит,
        # потому что историю он читает уже после паузы, целиком из базы.
        lock = _REPLY_LOCKS.setdefault(contact["id"], asyncio.Lock())
        if lock.locked():
            _log(f"[#{acc_id}] контакт {contact['id']}: ответ уже готовится — "
                 f"это сообщение войдёт в него, второй раз не отвечаем")
            return
        async with lock:
            await _agent_reply(event, contact["id"], username, account_id=acc_id)
        _log(f"[#{acc_id}] → авто-ответ контакту {contact['id']}")
    else:
        # Молчание агента раньше было неотличимо от поломки. Пишем причину в лог и
        # в колокольчик: человек ответил, а мы не отвечаем — это всегда потеря лида.
        with database.get_conn() as conn:
            hot = conn.execute("SELECT hot_since FROM contacts WHERE id=?",
                               (contact["id"],)).fetchone()
            if database.get_setting(conn, "tg_auto_reply", "on") != "on":
                why = "выключен тумблер «авто-ответ ИИ»"
            elif hot and hot["hot_since"]:
                why = ("это горячий лид — бот замолчал и ждёт владельца; если владелец "
                       "так и не напишет, бот позже сам напомнит человеку проверить личку")
            else:
                why = "аккаунт не в статусе «активен» и раньше этому контакту не писал"
            database.add_event(
                conn, "agent_error", f"🔇 Ответ клиента без ответа агента",
                f"Контакт #{contact['id']} написал, но авто-ответ не сработал: {why}. "
                f"Ответь вручную в «Диалогах».", level="warn",
                contact_id=contact["id"], account_id=acc_id)
        _log(f"[#{acc_id}] ⚠ НЕ отвечаем контакту {contact['id']}: {why}")


async def _scan_group(event, acc_id: int) -> None:
    """Группа/чат: ищем в сообщении ключи активных ниш → находка в «Запросы»
    (chat_hits). Дедуп по (chat_id, msg_id) — если в чате несколько наших аккаунтов,
    запрос попадёт один раз. Это и есть лидген «поймать того, кто пишет прямо сейчас»."""
    if not _NICHES:
        return
    text = (event.raw_text or "").strip()
    if not text:
        return
    m = _match_niche(text)
    if not m:
        return
    nid, kw = m
    sender = await event.get_sender()
    if not isinstance(sender, User) or sender.bot or sender.deleted:
        return
    chat = await event.get_chat()
    title = getattr(chat, "title", None) or "чат"
    name = _display_name(sender)
    # Кто это написал — заказчик или конкурент, рекламирующий себя. Ключевое слово
    # само по себе не отличает «ищу сайт» от «делаю сайты», поэтому решает отдельный
    # разбор (channels/hit_intent). Классифицируем ДО записи: находку, которая нише
    # не нужна, лучше не заводить вовсе, чем прятать фильтром в интерфейсе.
    from channels import hit_intent
    intent, why = await asyncio.to_thread(hit_intent.classify, text)
    if not hit_intent.wanted(intent, _hunt_mode(nid)):
        return

    with database.get_conn() as conn:
        # chat_hits.chat_id — КАТАЛОЖНЫЙ chats.id (так же пишет chat_keywords). Сюда клался
        # сырой event.chat_id (помеченный, вида -100123…) — JOIN на chats не находил чат,
        # и в «Запросах» у находок слушателя пропадала ссылка на чат/сообщение. Резолвим
        # по chat.id (без -100) — в каталоге tg_chat_id хранится именно в этом виде.
        cat_id = database.resolve_catalog_chat(
            conn, getattr(chat, "id", None), title, getattr(chat, "username", None))
        # Репост того же объявления (новый msg_id, текст слово в слово) в очередь не
        # кладём — UNIQUE(chat_id, msg_id) такое не ловит, см. database.hit_is_repost.
        if database.hit_is_repost(conn, sender.id, text):
            _log(f"[#{acc_id}] ↩ репост от {name} в «{title}» — уже есть в Запросах, пропуск")
            return
        cur = conn.execute(
            "INSERT OR IGNORE INTO chat_hits (niche_id, chat_id, chat_title, tg_user_id, "
            "username, name, text, keyword, source_msg_id, ts, status, intent, intent_why) "
            "VALUES (?,?,?,?,?,?,?,?,?,?, 'new', ?, ?)",
            (nid, cat_id, title, sender.id, sender.username, name,
             text[:500], kw, event.message.id,
             str(getattr(event.message, "date", None)) if getattr(event.message, "date", None) else None,
             intent, why),
        )
        if cur.rowcount > 0:
            STATUS["hits"] = STATUS.get("hits", 0) + 1
            # Сам запрос сохраняем ВСЕГДА (в «Запросах» видно всё), а колокольчик
            # бережём: рассыльщики постят один и тот же прайс в чат каждые несколько
            # минут, и лента превращалась в пять одинаковых «🎯 Запрос в …: ORDISON»
            # за полчаса. Первое сообщение автора в этом чате показываем, повторы в
            # течение часа — молча копим в «Запросы».
            repeat = conn.execute(
                "SELECT COUNT(*) FROM chat_hits WHERE tg_user_id=? "
                "AND IFNULL(chat_id,-1)=IFNULL(?,-1) AND id<>? "
                "AND created_at >= datetime('now','-1 hour')",
                (sender.id, cat_id, cur.lastrowid),
            ).fetchone()[0]
            if repeat:
                _log(f"[#{acc_id}] 🎯 повтор от {name} в «{title}» ({repeat + 1}-й за час) "
                     f"→ только в Запросы, колокольчик не трогаем")
            else:
                database.add_event(conn, "hit", f"🎯 Запрос в «{title}»: {name}",
                                   f"«{kw}» — {text[:140]}", level="good")
                _log(f"[#{acc_id}] 🎯 запрос «{kw}» от {name} в «{title}» → Запросы")


# ВЛАДЕЛЕЦ НАПИСАЛ САМ → АГЕНТ В ЭТОМ ДИАЛОГЕ НА ПАУЗЕ.
#
# Слушатель видел только входящие. Когда владелец со своего телефона сам вёл диалог
# (звал в Zoom, переносил созвон), система об этом не знала: в книжке последним
# оставалось сообщение человека «без ответа», и догон отвечал поверх живой переписки.
# 11.10.2026 знакомой Василия в разгар такого разговора ушло «Понял, не переживай.
# Когда вернешься, напиши» — на «Я вылетела» из созвона.
#
# Telegram присылает и наши исходящие, в том числе отправленные с других устройств.
# Своё от ручного отличаем по книжке: всё, что шлёт система, она записывает сама
# (database.add_message c tg_msg_id). Ждём, пока запись ляжет, и если её нет — это
# писал человек: кладём сообщение в историю и ставим контакт на «✋ Ручное». Вернуть
# агента — «🤖 Авто» в «Диалогах».
OWNER_CHECK_DELAY = 45    # сек: отправка системы успевает лечь в messages
OWNER_NEAR_SEC = 30       # исходящее вплотную к записи системы считаем её же частью
                          # (файл или голос к ответу). Шире нельзя: владелец как раз и
                          # вмешивается через минуту-другую после неудачной реплики агента


def _owner_account(acc: dict) -> bool:
    """Номер, с которого владелец пишет и руками. Купленные аккаунты живут только на
    сервере, ручных сообщений с них не бывает — там любое исходящее наше."""
    return bool(acc.get("protected")) or (acc.get("acc_role") or "") in ("own", "service")


def _contact_of_peer(peer) -> dict | None:
    """Карточка собеседника: по id, нику или номеру из книжки (знакомые заведены
    списком номеров, id и ника у них до первого ответа нет)."""
    with database.get_conn() as conn:
        row = database.find_contact_by_tg(conn, tg_user_id=int(peer.id),
                                          username=getattr(peer, "username", None))
        tail = "".join(ch for ch in (getattr(peer, "phone", None) or "") if ch.isdigit())[-10:]
        if row is None and len(tail) == 10:
            row = conn.execute(
                "SELECT * FROM contacts WHERE deleted_at IS NULL AND "
                "replace(replace(replace(replace(replace(COALESCE(phone,''),' ',''),'-',''),"
                "'(',''),')',''),'+','') LIKE ? ORDER BY id LIMIT 1", ("%" + tail,)).fetchone()
    return dict(row) if row else None


def _we_wrote(acc_id: int, contact_id: int) -> bool:
    """Кампания писала этому человеку с этого номера. Остальная переписка номера —
    личная, её не читаем и не записываем."""
    with database.get_conn() as conn:
        return bool(conn.execute(
            "SELECT 1 FROM campaign_contacts WHERE contact_id=? AND account_id=? LIMIT 1",
            (contact_id, acc_id)).fetchone() or conn.execute(
            "SELECT 1 FROM messages WHERE contact_id=? AND account_id=? AND direction='out' "
            "AND COALESCE(intent,'')<>'owner' LIMIT 1", (contact_id, acc_id)).fetchone())


def _sent_by_system(contact_id: int, msg_id: int, text: str,
                    sent_at: datetime.datetime) -> bool:
    """Это исходящее записала сама система (или это повтор уже учтённого ручного)."""
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT tg_msg_id, text, ts, COALESCE(intent,'') intent FROM messages "
            "WHERE contact_id=? AND direction='out' ORDER BY id DESC LIMIT 30",
            (contact_id,)).fetchall()
    norm = " ".join((text or "").split()).lower()
    for r in rows:
        if str(msg_id) in (r["tg_msg_id"] or "").split(","):
            return True
        if r["intent"] == "owner":
            continue                    # ручные реплики друг друга не заслоняют
        theirs = " ".join((r["text"] or "").split()).lower()
        # короткое «да» или «привет» есть в любом нашем тексте — по вхождению
        # сверяем только длинные реплики (части ответа хранятся одной записью)
        if norm and (norm == theirs or (len(norm) >= 25 and norm in theirs)):
            return True
        try:
            ts = datetime.datetime.strptime(r["ts"], "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            continue
        if abs((ts - sent_at).total_seconds()) <= OWNER_NEAR_SEC:
            return True                 # часть ответа, файл или голос рядом с записью
    return False


def _owner_wrote(acc_id: int, contact: dict, msg_id: int, text: str) -> bool:
    """Ручное сообщение владельца: в историю и на паузу. True — пауза поставлена сейчас."""
    cid = contact["id"]
    with database.get_conn() as conn:
        database.add_message(conn, cid, "out", text, intent="owner", account_id=acc_id,
                             tg_msg_ids=[msg_id])
        # Владелец подхватил разговор сам: горячая метка и напоминание «с вами
        # связались?» больше не нужны (то же делает кнопка «Связался» в пульте).
        conn.execute("UPDATE contacts SET hot_since=NULL, owner_contacted_at="
                     "COALESCE(owner_contacted_at, datetime('now')) WHERE id=?", (cid,))
        camp = database.get_contact_campaign(conn, cid)
        if not camp or cid in database.paused_contact_ids(conn, camp["id"]):
            return False
        database.pause_campaign_contacts(conn, camp["id"], [cid])
        who = contact.get("person_name") or contact.get("name") or contact.get("tg_name") or f"#{cid}"
        database.add_event(
            conn, "owner_took_over", f"✋ Вы написали сами: {who}",
            "Агент в этом диалоге на паузе: не отвечает и не дожимает. "
            "Вернуть его — «🤖 Авто» в «Диалогах».",
            contact_id=cid, campaign_id=camp["id"], account_id=acc_id)
    return True


async def _handle_own_outgoing(event, acc_id: int) -> None:
    if not event.is_private:
        return
    peer = await event.get_chat()
    if not isinstance(peer, User) or peer.bot or getattr(peer, "is_self", False):
        return
    contact = _contact_of_peer(peer)
    if not contact or not _we_wrote(acc_id, contact["id"]):
        return
    text = (event.raw_text or "").strip()
    if not text:
        text = ("[голосовое]" if getattr(event, "voice", False) else
                "[видео-кружок]" if getattr(event, "video_note", False) else
                "[фото]" if getattr(event, "photo", False) else "[файл]")
    sent_at = event.message.date.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    await asyncio.sleep(OWNER_CHECK_DELAY)
    if _sent_by_system(contact["id"], int(event.message.id), text, sent_at):
        return
    paused = _owner_wrote(acc_id, contact, int(event.message.id), text)
    _log(f"[#{acc_id}] ✋ владелец сам написал контакту {contact['id']}: {text[:40]!r}"
         + (" — агент на паузе" if paused else ""))


def _make_own_out_handler(acc_id: int):
    async def handler(event) -> None:
        try:
            await _handle_own_outgoing(event, acc_id)
        except Exception as e:  # noqa: BLE001
            _log(f"[#{acc_id}] ошибка разбора своего исходящего: {e}")
    return handler


def _make_handler(acc_id: int, role: str | None = None):
    """role — что этому аккаунту разрешено (accounts.listen_role):
    'dialogs' — только личка (ответы клиентов), 'hits' — только чаты (ключи),
    пусто/'both' — и то, и другое, как было раньше.

    Подключение к сессии всё равно ОДНО на аккаунт (два = сожжённый ключ), но
    разные аккаунты можно посадить на разные задачи: номер, ведущий переписку с
    клиентами, тогда не вычитывает заодно тысячи чатов — для Telegram это разные
    профили поведения."""
    do_dialogs = role in (None, "", "both", "dialogs")
    do_hits = role in (None, "", "both", "hits")

    async def handler(event) -> None:
        try:
            if event.is_private:
                if do_dialogs:
                    await _handle_private(event, acc_id)
            elif (event.is_group or event.is_channel) and do_hits and _chatscan_on():
                await _scan_group(event, acc_id)
        except Exception as e:  # noqa: BLE001
            _log(f"[#{acc_id}] ошибка обработки сообщения: {e}")
    return handler


async def _connect(acc: dict):
    # БЕЗ СВОЕГО ПРОКСИ НЕ ПОДКЛЮЧАЕМ. build_client при пустом proxy молча падает на
    # прокси главного .env-аккаунта — и дальше два зла разом:
    #   1) сессия уходит в Telegram с ЧУЖОГО IP. Стоит любому другому модулю (или
    #      самому оператору) поднять её штатным путём, Telegram видит один ключ с двух
    #      адресов и жжёт его НАВСЕГДА («authorization key was used under two different
    #      IP addresses simultaneously»). Так 13.08.2026 разом сгорели 8 купленных
    #      аккаунтов — ровно те, у кого поле proxy было пустым;
    #   2) несколько таких аккаунтов светят Telegram ОДИН И ТОТ ЖЕ .env-IP — почерк
    #      фермы, бан пачкой.
    # Тот же гейт давно стоит у прогрева (database.warming_accounts), а слушатель его
    # не имел: он берёт аккаунты только по наличию сессии и статусу (_listenable).
    # Пропуск здесь безопаснее подключения: аккаунт остаётся цел, а причина видна в
    # пульте — прокси раздаётся кнопкой «🆓 Бесплатный прокси» в «Аккаунтах».
    if not (acc.get("proxy") or "").strip():
        raise RuntimeError("нет своего прокси — не подключаю: сессия ушла бы через общий "
                           "IP из .env, а это сжигает ключ (два IP на один ключ). "
                           "Раздай прокси в «Аккаунтах»")
    # lease=False: слушатель брони не берёт — это он уступает тем, кто бронирует.
    client = build_client(StringSession(acc["tg_session"]), acc.get("proxy"),
                          acc.get("api_id"), acc.get("api_hash"),
                          account_id=acc["id"], lease=False)
    # Таймаут/ошибка коннекта — клиент ОБЯЗАН быть закрыт: Telethon к этому моменту уже
    # поднял свои _send_loop/_recv_loop, и брошенный на полпути клиент оставляет их
    # висеть навсегда («Task was destroyed but it is pending»). На дохлом аккаунте это
    # повторяется каждый цикл supervise и течёт памятью, пока сервер не начнёт задыхаться.
    try:
        await asyncio.wait_for(client.connect(), timeout=CONNECT_TIMEOUT)
        if not await client.is_user_authorized():
            raise RuntimeError("сессия не авторизована — нужен повторный вход")
        client.add_event_handler(_make_handler(acc["id"], acc.get("listen_role")),
                                 events.NewMessage(incoming=True, forwards=False))
        if _owner_account(acc):
            client.add_event_handler(_make_own_out_handler(acc["id"]),
                                     events.NewMessage(outgoing=True))
        # Что пришло, пока клиент был отключён (рестарт сервиса деплоем, обрыв сети,
        # supervise переподключал аккаунт) — Telethon САМ не доливает, событие теряется
        # НАВСЕГДА и без единой ошибки в логе. Со стороны это неотличимо от «агент
        # проигнорировал ответ»: живой тестовый лид написал ровно в секунды рестарта,
        # реплика осела в Telegram, а в книжку так и не попала. catch_up() просит у
        # Telegram разницу (get_difference) и прогоняет пропущенное через уже
        # зарегистрированный handler — поэтому регистрируем его СТРОКОЙ ВЫШЕ, а не после.
        # Не даём зависшему catch_up сорвать подключение целиком (аккаунт и так
        # авторизован и рабочий) — на этот случай отдельный try, не общий выше.
        try:
            await asyncio.wait_for(client.catch_up(), timeout=CONNECT_TIMEOUT)
        except Exception as e:  # noqa: BLE001
            _log(f"[#{acc['id']}] catch_up не удался (не критично): {e}")
    except BaseException:
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            pass
        raise
    return client


async def _disconnect_all() -> None:
    for acc_id, client in list(CLIENTS.items()):
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            pass
        CLIENTS.pop(acc_id, None)
    STATUS["accounts"].clear()
    await _publish()


async def _publish() -> None:
    """Сообщить бронирующим (channels.session_lease), какие аккаунты слушатель держит."""
    try:
        from channels import session_lease
        await asyncio.to_thread(session_lease.publish_listener, set(CLIENTS) | CONNECTING)
    except Exception:  # noqa: BLE001 — отчёт не должен ронять слушатель
        pass


async def _leased() -> set[int] | None:
    """Забронированные аккаунты. None — брони прочитать не удалось.

    Раньше ошибка чтения (база занята заходами рассылки) превращалась в пустое
    множество, то есть «броней нет» — и слушатель подключал сессии, которые в эту
    секунду держала рассылка. Незнание — не разрешение: при None слушатель новых
    подключений не берёт."""
    try:
        from channels import session_lease
        return await asyncio.to_thread(session_lease.leased_ids)
    except Exception as e:  # noqa: BLE001
        _log(f"брони не прочитались ({e}) — новых подключений в этот круг не беру")
        return None


async def _release_leased() -> bool:
    """Отпустить забронированные аккаунты. True — кого-то отпустили."""
    leased = await _leased()
    if leased is None:
        await _publish()
        return False
    busy = leased & set(CLIENTS)
    for acc_id in busy:
        client = CLIENTS.pop(acc_id, None)
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            pass
        STATUS["accounts"].pop(acc_id, None)
        _log(f"[#{acc_id}] отпускаю на время брони другим модулем")
    await _publish()
    return bool(busy)


async def _nap(total: int, was_enabled: bool) -> None:
    """Спим порциями и просыпаемся сразу, как только тумблер переключили в пульте —
    иначе «Стоп» отрабатывал бы только на следующем круге, до полминуты молчком."""
    slept = 0
    while slept < total:
        await asyncio.sleep(min(POLL_SEC, total - slept))
        slept += POLL_SEC
        if await _enabled() != was_enabled:
            return
        # Брони проверяем на каждом шаге, а не раз в круг: бронирующий ждёт, и ждать
        # полминуты RECHECK_SEC ему незачем. Отпускаем только забронированных —
        # остальные аккаунты продолжают слушать.
        await _release_leased()


async def _supervise() -> None:
    global _NICHES
    STATUS["started"] = datetime.datetime.now().isoformat()
    while True:
        on = await _enabled()
        STATUS["enabled"] = on
        # отметка живости круга: без неё упавший поток _supervise выглядел бы в пульте
        # как исправно работающий — со старым снимком STATUS и бодрым «слушаю N из N»
        STATUS["tick"] = datetime.datetime.now().isoformat()
        if not on:
            if CLIENTS:
                await _disconnect_all()
                _log("⏸ слушатель остановлен из пульта — все аккаунты отключены")
            await _nap(RECHECK_SEC, on)
            continue
        _NICHES = _load_niches()   # свежие ключи ниш (можно править в пульте на лету)
        leased = await _leased()
        if leased is None:
            await _nap(RECHECK_SEC, on)
            continue
        want = {a["id"]: a for a in _listenable() if a["id"] not in leased}
        now = _monotonic()
        # 1) отключаем выбывших / отвалившихся (переподключим не раньше чем через
        #    RECONNECT_COOLDOWN_SEC — см. комментарий у константы)
        for acc_id, client in list(CLIENTS.items()):
            dropped = not client.is_connected()
            if acc_id not in want or dropped:
                try:
                    await client.disconnect()
                except Exception:  # noqa: BLE001
                    pass
                CLIENTS.pop(acc_id, None)
                STATUS["accounts"].pop(acc_id, None)
                if dropped:
                    _DROPPED_AT[acc_id] = now
                    _log(f"[#{acc_id}] обрыв соединения — переподключусь не раньше чем "
                         f"через {RECONNECT_COOLDOWN_SEC // 60} мин (тот же ключ сразу = риск двух IP)")
                else:
                    _log(f"[#{acc_id}] отключён — переподключусь при след. проверке")
            else:
                _LIVE_AT[acc_id] = now
        # 2) подключаем новых параллельно (у каждого свой таймаут)
        # Пауза — RECONNECT_COOLDOWN_SEC, а для тех, кому не нашлось живого прокси,
        # растущая (_retry_delay): иначе они стучатся каждый круг впустую.
        to_add = [a for aid, a in want.items() if aid not in CLIENTS
                  and now - _DROPPED_AT.get(aid, -1e9)
                  >= max(RECONNECT_COOLDOWN_SEC, _retry_delay(_FAILS.get(aid, 0)))]

        CONNECTING.update(a["id"] for a in to_add)
        await _publish()

        async def _try(a: dict) -> None:
            try:
                # Бронь могли взять между сбором списка и этой секундой (гонка с
                # заходом рассылки) — тогда не подключаемся вовсе.
                now_leased = await _leased()
                if now_leased is None or a["id"] in now_leased:
                    CONNECTING.discard(a["id"])
                    await _publish()
                    return
                CLIENTS[a["id"]] = await _connect(a)
                STATUS["accounts"][a["id"]] = {"label": a.get("label"), "ok": True}
                _FAILS.pop(a["id"], None)   # подключился — растущая пауза больше не нужна
                _log(f"[#{a['id']}] {a.get('label') or ''} — слушаю ✓")
                CONNECTING.discard(a["id"])
                await _publish()
            except Exception as e:  # noqa: BLE001
                CONNECTING.discard(a["id"])
                await _publish()
                # У TimeoutError текст ПУСТОЙ — в пульте и логе оставалась строка
                # «не подключился: » без причины, и понять, что аккаунт просто не
                # достучался через свой прокси, было нельзя (10.09.2026: так висели
                # Василий913 с прокси, проверенным месяц назад, и Василий5328).
                # Тип ошибки говорит достаточно, когда сообщения нет.
                why = str(e).strip()
                if not why:
                    why = (f"таймаут {CONNECT_TIMEOUT}с — прокси не пропускает или не "
                           f"отвечает (сессия при этом может быть жива)"
                           if isinstance(e, asyncio.TimeoutError) else type(e).__name__)
                STATUS["accounts"][a["id"]] = {"label": a.get("label"), "ok": False,
                                               "err": why[:120]}
                _log(f"[#{a['id']}] не подключился: {why[:120]}")
                # Telegram прямо сказал, что ключа больше нет (AuthKeyDuplicated и
                # родня) — ЗАПИСЫВАЕМ это в карточку. Раньше слушатель знал о смерти
                # сессии только у себя в STATUS, а в БД аккаунт оставался session_state
                # 'alive': на него продолжали натыкаться другие модули (парсер, чтение
                # чатов, рассылка), каждый раз выясняя это заново собственным падением.
                # Живьём: Василий189 висел «живым» в базе, хотя слушатель уже сутки
                # писал по нему ровно эту ошибку.
                name = type(e).__name__
                # «Сессия не авторизована» прилетает НАШИМ RuntimeError (см. _connect):
                # Telethon тут не бросает своё исключение, клиент просто отвечает
                # is_user_authorized()=False. Раньше этот случай в БД не попадал — и
                # 09.09.2026 Василий610 сутки числился session_alive=1, пока слушатель
                # каждые 30 секунд писал в лог обратное. Из-за «живого» флага в карточке
                # не показывался блок с кнопкой «Перелогинить», то есть починить аккаунт
                # из интерфейса было нечем. Слушатель узнаёт правду первым — он и пишет.
                unauth = name == "RuntimeError" and "не авторизована" in str(e)
                if unauth or name in ("AuthKeyDuplicatedError", "AuthKeyUnregisteredError",
                                      "SessionRevokedError", "SessionExpiredError",
                                      "AuthKeyInvalidError"):
                    # Для RuntimeError имя класса оператору ничего не говорит — пишем
                    # сам текст («сессия не авторизована — нужен повторный вход»),
                    # он и объясняет, что делать.
                    why = str(e)[:190] if unauth else f"{name}: {str(e)[:150]}"
                    try:
                        with database.get_conn() as conn:
                            conn.execute(
                                "UPDATE accounts SET session_alive=0, session_state='revoked', "
                                "session_reason=?, session_checked_at=datetime('now') WHERE id=?",
                                (why, a["id"]))
                    except Exception:  # noqa: BLE001 — пометка не должна ронять слушатель
                        pass
                # быстрый фейловер (как автосвитч прокси в TG-клиенте): не ждём
                # отдельного планировщика — сразу тестируем ТЕКУЩИЙ прокси аккаунта
                # и, если сдох, подставляем живой с мин. пингом из пула. Если дело
                # не в прокси (напр. сессия слетела) — heal() его не трогает.
                #
                # Под замком и строго по одному: _try идёт через gather, и параллельные
                # heal() читают список свободных прокси ДО того, как соседний успеет
                # пометить свой занятым — оба берут один и тот же (минимальный пинг) и
                # сажают два аккаунта на один IP. Это тот самый баг, что чинил 698adcc.
                #
                # НО: если сессия только что признана мёртвой (см. блок выше —
                # AuthKeyDuplicated / revoked / «не авторизована»), лечить нечего.
                # Прокси тут ни при чём, а heal() ради проверки САМ поднимает Telethon
                # этим же ключом. Аккаунт не подключается → следующий тик через 30 сек
                # снова зовёт heal → снова подключение мёртвым ключом. В логе 10.09 это
                # дало 88 заходов «проверяю 1 аккаунт» за 4 минуты по кругу, и каждый —
                # ещё один выход сожжённой сессии в эфир. Мёртвую сессию чинит только
                # повторный вход из «Аккаунтов», а не смена IP.
                if unauth or name in ("AuthKeyDuplicatedError", "AuthKeyUnregisteredError",
                                      "SessionRevokedError", "SessionExpiredError",
                                      "AuthKeyInvalidError"):
                    _log(f"[#{a['id']}] сессия мертва ({name}) — прокси не трогаю, "
                         f"нужен повторный вход в разделе «Аккаунты»")
                    return
                # Таймаут не значит, что Telegram нас не видел: прокси мог довезти
                # рукопожатие и держать его. Новый IP — только когда аккаунт давно не
                # был на связи, иначе это и есть «ключ с двух адресов».
                # _STARTED_AT держит паузу только пока она осмысленна — первые
                # SWAP_COOLDOWN_SEC после запуска, пока могли уцелеть соединения
                # прошлого процесса. Дальше он из расчёта уходит, иначе аккаунт,
                # который с этого старта НИ РАЗУ не подключился, запирается навсегда:
                # у него нет ни _LIVE_AT, ни _DROPPED_AT, остаётся только _STARTED_AT,
                # и каждая новая попытка показывает «был на связи 0 мин назад».
                # Так #3 (Василий702) простучал с 08.11 по 10.11 каждые 45 секунд с
                # прокси, умершим ещё в августе: фейловер, написанный ровно для этого
                # случая, не срабатывал ни разу. 39 тысяч строк в логе.
                now_ = _monotonic()
                marks = [_LIVE_AT.get(a["id"], 0.0), _DROPPED_AT.get(a["id"], 0.0)]
                if now_ - _STARTED_AT < SWAP_COOLDOWN_SEC:
                    marks.append(_STARTED_AT)
                last = max(marks)
                quiet = now_ - last
                if quiet < SWAP_COOLDOWN_SEC:
                    _log(f"[#{a['id']}] прокси не отвечает, но аккаунт был на связи "
                         f"{int(quiet // 60)} мин назад — IP не меняю ещё "
                         f"{int((SWAP_COOLDOWN_SEC - quiet) // 60) + 1} мин")
                    return
                try:
                    from channels.proxy_pool import heal
                    async with _HEAL_LOCK:
                        res = await heal(ids=[a["id"]], warming_only=False)
                    if res.get("healed"):
                        _FAILS.pop(a["id"], None)
                        _log(f"[#{a['id']}] прокси заменён на живой — переподключусь через {RECHECK_SEC} сек")
                    else:
                        # Замены не нашлось (пул пуст или всё дохлое). Без паузы
                        # следующий круг через RECHECK_SEC повторит всё заново —
                        # это и есть долбёжка. Ждём до следующей попытки тем дольше,
                        # чем дольше не выходит, но не больше RETRY_MAX_SEC.
                        _DROPPED_AT[a["id"]] = _monotonic()
                        n = _FAILS.get(a["id"], 0) + 1
                        _FAILS[a["id"]] = n
                        _log(f"[#{a['id']}] живого прокси не нашлось (попытка {n}) — "
                             f"пауза {_retry_delay(n) // 60} мин")
                except Exception:  # noqa: BLE001
                    pass

        if to_add:
            # ПУЛЬС на время пачки. Бронирующий считает слушатель мёртвым, если тот
            # молчит дольше session_lease.LISTENER_STALE_SEC (45 с), и подключается
            # сам. А пачка с подбором прокси (heal под замком, по одному) идёт
            # дольше — и всё это время слушатель держит уже поднятые сессии. Пульс
            # раз в POLL_SEC и отчитывается, и сразу отпускает забронированных.
            # Останавливаем флагом, а не cancel(): отмена посреди disconnect() оставила
            # бы соединение полуоткрытым при уже снятой брони — ровно два IP на ключ.
            stop_beat = asyncio.Event()

            async def _beat() -> None:
                while not stop_beat.is_set():
                    try:
                        await asyncio.wait_for(stop_beat.wait(), timeout=POLL_SEC)
                    except asyncio.TimeoutError:
                        await _release_leased()
            beat = asyncio.create_task(_beat())
            try:
                await asyncio.gather(*[_try(a) for a in to_add])
            finally:
                stop_beat.set()
                await beat
                CONNECTING.clear()
            # Пока подключались, аккаунт могли забронировать — отпускаем сразу.
            await _release_leased()
        ok = sum(1 for v in STATUS["accounts"].values() if v.get("ok"))
        kw = sum(len(k) for _, k, _m in _NICHES)
        _log(f"итог: слушаю {ok} из {len(want)} аккаунтов · ниш {len(_NICHES)}/ключей {kw} · найдено запросов {STATUS.get('hits',0)}")
        await _nap(RECHECK_SEC, on)


def _monotonic() -> float:
    import time
    return time.monotonic()


async def run() -> None:
    global _STARTED_AT
    _STARTED_AT = _monotonic()
    database.init_db()
    _log("=== старт многоаккаунтного слушателя входящих ===")
    await _supervise()


def send_via_listener(acc_id: int, tg_user_id: int, parts: list[str], timeout: float = 120.0) -> list[int] | None:
    """Отправить сообщение аккаунтом, который УЖЕ подключён слушателем.

    Планировщику (напоминания, дожим, «не дошёл») тоже нужно писать в Telegram. Своего
    клиента ему заводить нельзя: одна сессия в двух процессах — это AuthKeyDuplicated,
    так уже сгорели аккаунты при перезапусках, а вживую 11.08 отправка теста выбила
    слушатель, и ответ клиента не поймали вовсе. Поэтому переиспользуем соединение
    слушателя: он и так держит все боевые аккаунты подключёнными.

    Вызывается из ОБЫЧНОГО потока (фоновый тик пульта), а клиент живёт в event loop
    слушателя — отсюда run_coroutine_threadsafe.
    """
    loop = _LOOP
    client = CLIENTS.get(acc_id)
    if loop is None or client is None:
        _log(f"[sched] аккаунт #{acc_id} не подключён слушателем — отправку пропускаю")
        return None
    from channels.telegram import _send_parts, input_peer

    async def _peer():
        try:
            return await input_peer(client, tg_user_id)
        except ValueError:
            # Собеседника нет и в диалогах этого номера (переписку вёл другой номер
            # или диалог удалён) — по голому id Telegram писать не даёт. 07.10.2026
            # так весь день не уходили 9 дожимов людям, которые уже отвечали.
            # Ник из карточки контакта находит его заново.
            with database.get_conn() as conn:
                row = conn.execute(
                    "SELECT username FROM contacts WHERE tg_user_id=? "
                    "AND COALESCE(username,'')<>'' LIMIT 1", (str(tg_user_id),)).fetchone()
            if not row:
                raise
            return await client.get_input_entity(row["username"].lstrip("@"))

    async def _go():
        return await _send_parts(client, await _peer(), parts)

    fut = asyncio.run_coroutine_threadsafe(_go(), loop)
    try:
        return fut.result(timeout=timeout)
    except Exception as e:  # noqa: BLE001 — сеть/флуд: пусть решает вызывающий
        _log(f"[sched] не отправилось аккаунтом #{acc_id}: {e}")
        return None


def send_voice_via_listener(acc_id: int, tg_user_id: int, path, duration: int = 0,
                            timeout: float = 180.0) -> int | None:
    """Отправить голосовое (родным voice) соединением слушателя. id сообщения или None.

    Свой клиент не заводим по той же причине, что и в send_via_listener.
    """
    loop = _LOOP
    client = CLIENTS.get(acc_id)
    if loop is None or client is None:
        _log(f"[sched] аккаунт #{acc_id} не подключён слушателем — голосовое не отправляю")
        return None
    from channels import voice_notes
    from channels.telegram import input_peer

    async def _go():
        try:
            peer = await input_peer(client, tg_user_id)
        except ValueError:
            with database.get_conn() as conn:
                row = conn.execute(
                    "SELECT username FROM contacts WHERE tg_user_id=? "
                    "AND COALESCE(username,'')<>'' LIMIT 1", (str(tg_user_id),)).fetchone()
            if not row:
                raise
            peer = await client.get_input_entity(row["username"].lstrip("@"))
        return await voice_notes.send_voice(client, peer, path, duration)

    fut = asyncio.run_coroutine_threadsafe(_go(), loop)
    try:
        return fut.result(timeout=timeout)
    except Exception as e:  # noqa: BLE001 — сеть/флуд: пусть решает вызывающий
        _log(f"[sched] голосовое не отправилось аккаунтом #{acc_id}: {e}")
        return None


def send_file_via_listener(acc_id: int, tg_user_id: int, path: str,
                           timeout: float = 300.0) -> bool:
    """Отправить ФАЙЛ аккаунтом, который уже подключён слушателем.

    Тот же запрет на свой Telethon-клиент, что и у send_via_listener: одна сессия в
    двух процессах — сгоревший аккаунт. Нужна для антириск-проверки горячего лида:
    бот дублирует презентацию, если владелец не написал человеку сам (web/app.py
    _hot_lead_scheduler). Таймаут больше текстового — файл может весить мегабайты.
    """
    loop = _LOOP
    client = CLIENTS.get(acc_id)
    if loop is None or client is None:
        _log(f"[sched] аккаунт #{acc_id} не подключён слушателем — файл не отправляю")
        return False
    from channels.telegram import input_peer

    async def _go():
        return await client.send_file(await input_peer(client, tg_user_id), path)

    fut = asyncio.run_coroutine_threadsafe(_go(), loop)
    try:
        fut.result(timeout=timeout)
        return True
    except Exception as e:  # noqa: BLE001 — сеть/флуд: решает вызывающий
        _log(f"[sched] файл не отправился аккаунтом #{acc_id}: {e}")
        return False


def edit_via_listener(acc_id: int, tg_user_id: int, msg_id: int, text: str,
                      timeout: float = 30.0) -> bool:
    """Отредактировать «для всех» сообщение, отправленное этим аккаунтом — тем же
    подключением слушателя (см. send_via_listener про запрет второго клиента
    на ту же сессию). Telegram позволяет редактировать не только текст, а не
    только удалять его целиком."""
    loop = _LOOP
    client = CLIENTS.get(acc_id)
    if loop is None or client is None:
        _log(f"[edit] аккаунт #{acc_id} не подключён слушателем — правку пропускаю")
        return False

    async def _do():
        from channels.telegram import input_peer
        await client.edit_message(await input_peer(client, tg_user_id), msg_id, text)

    fut = asyncio.run_coroutine_threadsafe(_do(), loop)
    try:
        fut.result(timeout=timeout)
        return True
    except Exception as e:  # noqa: BLE001
        _log(f"[edit] не отредактировалось аккаунтом #{acc_id}: {e}")
        return False


def delete_via_listener(acc_id: int, tg_user_id: int, msg_ids: list[int],
                        timeout: float = 30.0) -> bool:
    """Удалить «для всех» сообщения, отправленные этим аккаунтом — тем же
    подключением слушателя (см. send_via_listener про запрет второго клиента
    на ту же сессию)."""
    loop = _LOOP
    client = CLIENTS.get(acc_id)
    if loop is None or client is None:
        _log(f"[del] аккаунт #{acc_id} не подключён слушателем — удаление пропускаю")
        return False

    async def _do():
        from channels.telegram import input_peer
        await client.delete_messages(await input_peer(client, tg_user_id), msg_ids, revoke=True)

    fut = asyncio.run_coroutine_threadsafe(_do(), loop)
    try:
        fut.result(timeout=timeout)
        return True
    except Exception as e:  # noqa: BLE001
        _log(f"[del] не удалилось аккаунтом #{acc_id}: {e}")
        return False


def start_in_thread() -> None:
    """Запуск в отдельном демон-потоке со своим event loop — для веб-пульта."""
    import threading

    def _runner() -> None:
        global _LOOP
        try:
            _LOOP = asyncio.new_event_loop()
            asyncio.set_event_loop(_LOOP)
            _LOOP.run_until_complete(run())
        except Exception as e:  # noqa: BLE001
            _log(f"слушатель аварийно остановлен: {e}")
        finally:
            _LOOP = None

    threading.Thread(target=_runner, name="tg-listener", daemon=True).start()


def shutdown(timeout: float = 10.0) -> None:
    """Корректно попрощаться с Telegram перед остановкой сервера.

    ЗАЧЕМ. Поток демонский: при рестарте сервиса его просто убивают, и сокеты умирают
    молча. Telegram ещё какое-то время считает сессию подключённой, а поднявшийся процесс
    logs in снова — и, если фейловер за это время подставил другой прокси, ключ уходит
    в эфир с ДВУХ IP. Telegram на это отвечает AuthKeyDuplicatedError и сжигает сессию
    навсегда (так сгорели #17 и #9320 — 12 рестартов за день).

    Вызывается из web.app на события остановки. Мы в другом потоке, поэтому работу
    планируем в event loop слушателя и ждём результат.
    """
    loop = _LOOP
    if loop is None or loop.is_closed():
        return
    try:
        fut = asyncio.run_coroutine_threadsafe(_disconnect_all(), loop)
        fut.result(timeout=timeout)
        _log("слушатель: все аккаунты отключены штатно (graceful shutdown)")
    except Exception as e:  # noqa: BLE001 — на остановке уже ничего не спасаем
        _log(f"слушатель: не удалось отключить всех штатно: {type(e).__name__}: {e}")


if __name__ == "__main__":
    asyncio.run(run())
