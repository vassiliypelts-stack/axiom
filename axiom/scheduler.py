"""Планировщик AXIOM: напоминания о встрече и дожим молчунов.

Логика «что пора сделать» — чистая и тестируемая (collect_due), отдельно от
отправки. Отправку инжектируем (send), как провайдеров в checker — поэтому
модуль гоняется без Telethon, а в бою к нему подцепляется TG-клиент.

Что делает:
  • НАПОМИНАНИЕ — за REMINDER_* часов до встречи (deals.meeting_at), один раз.
  • ДОЖИМ — кому отправили, но молчит 24/48 ч: мягкий пинг из FOLLOWUP_TEMPLATES
    (общий на все кампании), максимум len(FOLLOWUP_TEMPLATES) раз, потом nurture.
    Кампания может добавить СВОЙ третий шаг (campaigns.extra_followup_template) —
    оффер у каждой кампании свой, а общий список один, поэтому доп. шаг привязан
    именно к кампании, которая сейчас ведёт контакт (см. _campaign_extra_followup).
  • НЕДОШЁЛ — встреча прошла, а статус не сдвинулся: предложить новый слот.
  • СТОРОЖ (check_stuck_replies) — контакту пришло входящее, агент не ответил дольше
    STUCK_REPLY_HOURS. Ничего не шлёт контакту, только тревога в колокольчик — ловит
    ЛЮБУЮ причину молчания (упавший listener, баг в обработке, что угодно ещё не
    найденное), не только те, что уже нашли и починили. См. её докстринг.

Запуск:
    python -m scheduler                 # сухой прогон: показать, что отправилось бы (без отправки)
    python -m scheduler --apply         # пометить в книжке (всё ещё без реальной отправки)
    # боевой режим (с отправкой) подключается из channels/telegram.py — см. run_loop()
"""
from __future__ import annotations

import argparse
import asyncio
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from channels import antiban, deslop
from db import database


def _utcnow() -> datetime:
    """naive-UTC «сейчас» — в одном поясе с datetime('now') из SQLite."""
    return datetime.now(timezone.utc).replace(tzinfo=None)

# ⚠️ ПРАВЬ ПОД СЕБЯ. Плейсхолдеры: {name} {time}.
# {link} подставляется ссылкой на созвон, если она есть у сделки. Раньше шаблон обещал
# «скину перед стартом», но не слал НИЧЕГО: ссылка уходила клиенту в момент
# договорённости и к началу тонула в переписке. Теперь напоминание и есть тот момент,
# когда ссылка нужна. Сделки без ссылки (звонок по телефону) остаются с прежним текстом.
REMINDER_TEMPLATE = "{name}, напоминаю про созвон сегодня в {time}) на связи?{link}"
# ЛЕСЕНКА ДОЖИМА. Шаг = «через сколько часов тишины» + варианты текста.
#
# Почему шаги неравные (5 → 7 → 24, а не 24/24/24, как было). Первое касание у нас —
# короткий вопрос («Правильно обращаюсь?»). Его видят, мысленно откладывают и забывают
# в тот же день: через сутки напоминать уже поздно, лид остыл. А вот четвёртый пинг
# подряд — это уже назойливость и прямой спам-сигнал, поэтому после третьего стоп
# (контакт уходит в nurture и планировщик его больше не трогает).
#
# Ночью не шлём вообще: тик обёрнут antiban.within_work_hours() в web/app.py, поэтому
# «через 5 часов» вечером фактически означает «утром следующего дня».
#
# Варианты внутри шага чередуются по contact_id — два разных человека получают разный
# текст. Одинаковая фраза, разосланная веером, вычисляется Telegram как рассылка.
#
# {name} — обращение, {spec} — чем человек занимается (contacts.specialization).
# Шаблоны со {spec} применяются, только если специализация в карточке есть; иначе
# берётся вариант без неё — подставлять пустоту в «вы всё так же по теме ?» нельзя.
FOLLOWUP_STEPS = [
    # Шаг 1 — тем же днём, лёгкое «вы на связи?», без давления и без оффера.
    {
        "after_hours": 5,
        "variants": [
            "{name}, вы на связи?)",
            "{name}, не уверен, что сообщение дошло) вы тут?",
            "{name}, тук-тук) видели сообщение?",
            "{name}, вы тут?) а то вдруг сообщение затерялось",
        ],
        "spec_variants": [
            "{name}, вы на связи?) вы ведь всё так же по теме «{spec}»?",
            "{name}, подскажите — вы всё так же занимаетесь темой «{spec}»?",
            "{name}, вы всё ещё работаете в сфере «{spec}»?",
            "{name}, не уверен, что дошло) вы всё так же в теме «{spec}»?",
        ],
    },
    # Шаг 2 — мягкая догадка про занятость + первый намёк на смысл разговора.
    {
        "after_hours": 7,
        "variants": [
            "{name}, молчите — наверное, много работы?) я как раз по поводу возможного партнёрства, это пара минут",
            "{name}, понимаю, что заняты) если сейчас не до того — скажите, вернусь позже",
            "{name}, видимо, завал?) я коротко: думаю, нам есть смысл объединить усилия",
            "{name}, похоже, сейчас не до меня)) тогда просто оставлю мысль — хочу предложить сотрудничество",
        ],
        "spec_variants": [
            "{name}, молчите — наверное, много работы?) собственно, поэтому и пишу: у вас по теме «{spec}» клиентов наверняка хватает, а их может быть ещё больше",
            "{name}, видимо, завал) короткая мысль: по «{spec}» мы могли бы объединить компетенции и давать клиентам больше — как вам идея?",
            "{name}, понимаю, что заняты)) но идея простая: вы сильны в «{spec}», я в другом — вместе клиенту можно дать заметно больше",
            "{name}, тишина — значит, работы хватает?) тем интереснее: по «{spec}» у вас поток, и его реально усилить, если объединиться",
        ],
    },
    # Шаг 3 — последний, с явным «больше не потревожу». Это не вежливость, а фильтр:
    # честный выход снимает раздражение и заметно чаще получает ответ «да, интересно».
    {
        "after_hours": 24,
        "variants": [
            "{name}, последний раз напомню о себе) если не актуально — просто скажите, больше не потревожу",
            "{name}, не буду больше отвлекать) если тема интересна — напишите, я на связи",
            "{name}, закрываю вопрос с моей стороны) станет актуально — пишите в любой момент",
            "{name}, больше не пишу, чтобы не надоедать)) если что — я на связи и всегда рад обсудить",
        ],
        "spec_variants": [
            "{name}, последний раз напомню) если партнёрство по «{spec}» не актуально — просто скажите, больше не потревожу",
            "{name}, не буду настаивать) если захотите обсудить совместную работу по «{spec}» — напишите, я на связи",
            "{name}, закрываю тему с моей стороны) станет интересно партнёрство по «{spec}» — пишите в любой момент",
            "{name}, не хочу быть навязчивым)) если по «{spec}» появится интерес к сотрудничеству — я на связи",
        ],
    },
]

# Совместимость: часть кода считает «сколько всего пингов допустимо» по длине этого
# списка. Держим его равным числу шагов, чтобы не разъезжалось в двух местах.
FOLLOWUP_TEMPLATES = [st["variants"][0] for st in FOLLOWUP_STEPS]


def _is_emoji_ping(text: str) -> bool:
    """Наш короткий пинг-смайлик («🙂» или «Виктория 🙂»), а не полноценный дожим.

    Нужна, чтобы шаг «дополнение после эмодзи» узнавал свой предыдущий шаг теперь,
    когда пинг подписан именем. Опираемся на форму, а не на наличие букв: пинг
    короткий и ОКАНЧИВАЕТСЯ смайликом, дожим — это предложения с точками."""
    t = (text or "").strip()
    if not t or len(t) > 40:
        return False
    # Последний символ — не буква, не цифра и не знак препинания: считаем смайликом.
    last = t[-1]
    return not (last.isalnum() or last in ".!?,;:)(")


def _followup_text(step: dict, contact_row, streak: int) -> str:
    """Текст пинга для шага: со специализацией, если она известна, иначе без неё.
    Вариант выбирается по contact_id — стабильно (при повторном расчёте тот же текст)
    и вразнобой между людьми."""
    spec = ""
    try:
        spec = (contact_row["specialization"] or "").strip()
    except (KeyError, IndexError, TypeError):
        spec = ""
    # Слишком длинную специализацию в реплику не тащим — она из «Описания» бывает
    # на пол-абзаца и превращает лёгкий пинг в простыню.
    if len(spec) > 60:
        spec = ""
    pool = step["spec_variants"] if spec else step["variants"]
    # Сдвиг на streak, а не голый contact_id: иначе человек с id%4==0 получал бы
    # «нулевой» вариант на КАЖДОМ шаге — то есть всю лесенку в одной интонации, а
    # соседние по id люди шли бы синхронно. Со сдвигом и человек видит разные
    # формулировки, и веером одинаковый текст не уходит.
    tmpl = pool[(contact_row["id"] + streak) % len(pool)]
    # {а|б} — синонимизация, как в опенере кампании (антиспам: одинаковый текст
    # веером Telegram вычисляет как рассылку). Раскрываем ДО format: иначе
    # «{кстати|и еще}» уронил бы format с KeyError.
    return _put_name(deslop.spin(tmpl), _address(contact_row), spec=spec)
NOSHOW_TEMPLATE = "{name}, не получилось созвониться( давай перенесём? когда удобно на этой неделе?"

# НАПОМИНАНИЕ ПОСЛЕ СТУКА (идея Василия, 30.09.2026). На «Салют, Елена?» не ответили
# за сутки — одно позитивное эмодзи тем же номером. Не текст и не оффер: поднимает чат
# наверх и выглядит как живой человек, а не как дожим рассылки. Ответят — питч уйдёт
# как на обычный ответ на стук (listener._knock_pitch_due). Второго напоминания нет.
KNOCK_NUDGE_AFTER_HOURS = 24
# Стуки старше этого не трогаем: иначе при включении эмодзи разом получили бы все,
# кто молчит с 22.09, — веер одинаковых касаний с каждого номера.
KNOCK_NUDGE_MAX_AGE_HOURS = 72
KNOCK_NUDGE_EMOJI = ("👀", "😉", "😇", "🙂", "😊", "👋")

# ДОЖИМ ТОГО, КТО ОТВЕЧАЛ, А ПОСЛЕ ПРЕДЛОЖЕНИЯ ЗАМОЛЧАЛ (схема Василия, 02.10.2026):
# эмодзи через 3 часа, дополнение кампании последним сообщением примерно к 12 часам
# от предложения (9 часов после эмодзи), а позже суток с предложения — тишина.
FOLLOWUP_EMOJI_AFTER_HOURS = 3
FOLLOWUP_FINAL_AFTER_HOURS = 9
FOLLOWUP_STOP_HOURS = 24
# С ИМЕНЕМ: голый смайлик в личке читается как случайное касание бота — непонятно,
# кто и зачем ткнул в чат. «Виктория 🙂» выглядит как человек, который вспомнил про
# разговор. {name} подставляет _put_name; имя не опознано — остаётся один смайлик.
FOLLOWUP_EMOJI = ("{name} 🙂", "{name} 😊", "{name} 👀", "{name} 😉", "{name} 👋")
# Наше последнее сообщение старше стольких дней и ответа нет — один финальный дожим.
FOLLOWUP_STALE_DAYS = 7

# ТЁПЛАЯ ЛЕСЕНКА (campaigns.warm_ladder, схема Василия 07.12.2026, база ЭСК).
# Своим людям общий дожим «вы на связи? / объединить усилия» не подходит. Поэтому:
#   • не ответил на приветствие — через 6 ч «Имя, это ваш номер?» (человек мог не
#     узнать иностранный номер), молчит ещё 24 ч — «Имя 👀», дальше тишина
#     (решение владельца 25.12.2026: «6 и 24»; раньше было 4 и 4);
#   • ответил, а после нашего сообщения/голосового замолчал — через 6 ч одно
#     «Имя, буду признателен, если ответите 🙂», позже суток с нашего сообщения — тишина.
WARM_UNREAD_STEPS = (
    (6, "{name}, это ваш номер?"),
    (24, "{name} 👀"),
)
WARM_REPLIED_AFTER_HOURS = 6
WARM_REPLIED_NUDGE = "{name}, буду признателен, если ответите 🙂"
WARM_REPLIED_MARK = "буду признателен, если ответите"


def _warm_ladder_action(c, history, streak: int, last_ts: str, now: datetime):
    """Действие тёплой лесенки для контакта или None (см. WARM_* выше).

    followup_max большой намеренно: apply() переводит в nurture, когда
    followup_n >= followup_max, а своим людям статус не меняем — ответят позже,
    слушатель подхватит как обычно."""
    last_dt = _parse_dt(last_ts)
    if not last_dt:
        return None
    hours = (now - last_dt).total_seconds() / 3600
    outs = history[-streak:]
    if any(r["direction"] == "in" for r in history):
        if any(WARM_REPLIED_MARK in (r["text"] or "") for r in outs):
            return None                                   # напоминание уже было
        first_dt = _parse_dt(outs[0]["ts"])
        if first_dt and (now - first_dt).total_seconds() / 3600 > FOLLOWUP_STOP_HOURS:
            return None                                   # сутки прошли — тишина
        if hours < WARM_REPLIED_AFTER_HOURS:
            return None
        tmpl = WARM_REPLIED_NUDGE
    else:
        if streak > len(WARM_UNREAD_STEPS):
            return None                                   # оба касания ушли — тишина
        after, tmpl = WARM_UNREAD_STEPS[streak - 1]
        if hours < after:
            return None
    who = _address(c)
    if who:
        text = _put_name(tmpl, who)
    else:
        text = tmpl.replace("{name}, ", "").replace("{name} ", "")
        text = text[:1].upper() + text[1:]
    return Action("followup", c["id"], c["tg_user_id"], c["name"] or "", text.strip(),
                  followup_n=1, followup_max=99)

# Окно напоминания: за сколько часов до встречи и не позже скольки. Целимся В ЧАС до
# старта — именно тогда ссылка нужнее всего: раньше она теряется в переписке, позже
# человек уже не успевает перестроить планы. Окно шире точки (тик раз в 15 минут),
# иначе напоминание проскакивало бы мимо.
REMINDER_BEFORE_HOURS = 1.5
REMINDER_MIN_HOURS = 0.5
# Лесенка дожима задаётся в FOLLOWUP_STEPS (у каждого шага своя пауза). Эта константа
# осталась как значение по умолчанию для кампанийного extra-шага.
FOLLOWUP_GAP_HOURS = 24
# Недошёл: через сколько часов после времени встречи предлагать перенос.
NOSHOW_AFTER_HOURS = 1
# Как часто крутить tick в боевом режиме.
TICK_INTERVAL_MIN = 15
# Сторож: сколько часов молчания агента после входящего считать подвисшим.
# Час — заметно дольше нормального REPLY_DELAY (30-60с), но не настолько долго,
# чтобы живой лид успел остыть и уйти, пока никто не заметил тишину.
STUCK_REPLY_HOURS = 1.0

# Статусы, по которым дожим ещё уместен (ждём ответа от человека).
ACTIVE_STATUSES = ("messaged", "in_dialog")


@dataclass
class Action:
    kind: str            # reminder | followup | noshow | knock_nudge
    contact_id: int
    tg_user_id: int | None
    name: str
    text: str
    deal_id: int | None = None
    followup_n: int = 0    # какой по счёту пинг (для followup)
    followup_max: int = 0  # сколько пингов допустимо ИМЕННО для этого контакта
                            # (глобальный список + доп. шаг кампании, если задан)
    tg_msg_ids: list | None = None  # id реально отправленных TG-сообщений — send()
                                     # проставляет ПОСЛЕ отправки, apply() кладёт в messages
    account_id: int | None = None    # каким аккаунтом реально ушло — тоже проставляет
                                     # отправитель. Без него сообщение ложилось в базу
                                     # «ничьим», и в переписке было не видно, с какого
                                     # номера писали (09.09.2026: acc=None у дожимов)


def _parse_dt(s: str | None) -> datetime | None:
    """meeting_at → naive-UTC datetime. Не распарсил → None (напоминание не сработает).

    Разбор живой речи («завтра в 11») — общий с integrations/slot_parse, тем же кодом
    читает время и оркестратор встречи. Локальные формулировки считаем в MEETING_TZ и
    приводим к naive-UTC: в этом виде здесь живут все сравнения со временем."""
    if not s:
        return None
    s = s.strip()
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:  # ISO с таймзоной (как пишет integrations) → в naive-UTC
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    except ValueError:
        pass
    from zoneinfo import ZoneInfo

    import config
    from integrations import slot_parse
    tz = ZoneInfo(config.MEETING_TZ)
    dt = slot_parse.parse_human(s, datetime.now(tz))
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt else None


def _local_hhmm(dt: datetime) -> str:
    """Время встречи ЧЕЛОВЕКУ — в MEETING_TZ. Внутри планировщика всё живёт в naive-UTC,
    и напоминание уходило клиенту с этим самым UTC: созвон в 11:00 по Москве
    превращался в «напоминаю про созвон сегодня в 08:00»."""
    from zoneinfo import ZoneInfo

    import config
    return f"{dt.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(config.MEETING_TZ)):%H:%M}"


def _name(row) -> str:
    """Обращение для шаблонов: «Имя Отчество» (или «Имя»), а НЕ полное ФИО.

    Раньше отдавалось сырое contacts.name — и дожим уходил клиенту в виде «Оксана
    Владимировна Шалыганова, видимо, завал)». По фамилии в личном обращении живые
    люди друг к другу не пишут никогда: это мгновенно читается как рассылка из
    базы. Логика разбора — общая с рассылкой (campaign_send._greeting → fio.address),
    чтобы первое сообщение и дожим обращались к человеку ОДИНАКОВО: порядок слов в
    ФИО у нас разный (импорт даёт «Имя Отчество Фамилия», ЕГРЮЛ — «Фамилия Имя
    Отчество»), поэтому позицию не угадываем, а ищем отчество по суффиксу.

    person_name (контактное лицо) в приоритете; если его нет — мягкий разбор name,
    там может лежать организация («Эталон недвижимость»), её ломать нельзя."""
    from channels import fio
    keys = row.keys() if hasattr(row, "keys") else []
    pn = (row["person_name"] or "").strip() if "person_name" in keys else ""
    if pn:
        return fio.address(pn)
    return fio.address_soft((row["name"] or "").strip())


def _address(row) -> str:
    """Обращение в сообщении человеку: «Имя Отчество» или одно «Имя», иначе пусто.

    Правило Василия: «Имя Фамилия» в личке не пишет никто, это сразу выдаёт бота.
    14.10.2026 знакомому ушло «Имя Фамилия, не получилось созвониться(»: _name
    без отчества отдаёт строку как есть, а она бывает «Имя Фамилия». Поэтому без
    отчества оставляем одно имя из карточки, иначе из подписи в Telegram
    (contacts.tg_name: так человек записан в книжке номера). В карточках, заведённых
    списком номеров, в name лежит заглушка («lead»), и 10.10.2026 ушло «lead,
    напоминаю про созвон». Имя не опознано — пишем без обращения, это лучше заглушки."""
    from channels import fio
    keys = row.keys() if hasattr(row, "keys") else []
    name = _name(row)
    if fio.parse(name).patronymic:
        return name
    tg_name = (row["tg_name"] if "tg_name" in keys else "") or ""
    return fio.first_in_label(name) or fio.first_in_label(tg_name)


def _put_name(tmpl: str, name: str, **kw) -> str:
    """Подставить обращение. Пустое — срезаем «, » в начале и поднимаем букву."""
    text = tmpl.format(name=name, **kw)
    if not name:
        text = text.lstrip(" ,")
        text = text[:1].upper() + text[1:]
    return text


def _reminder_text(row, time: str, link: str) -> str:
    """Напоминание о созвоне с обращением по имени (см. _address)."""
    return _put_name(REMINDER_TEMPLATE, _address(row), time=time,
                     link=f"\n\nссылка: {link}" if link else "")


def _owner_holds(conn, contact_id: int) -> bool:
    """Владелец ведёт этот диалог сам («✋ Ручное»): от системы ему не пишем НИЧЕГО.

    Правило Василия: увидел, что он написал человеку сам, — бот молчит. Пауза
    ставилась (listener._owner_wrote), но учитывал её только дожим молчунов, а
    напоминание о созвоне и «не дошёл» шли мимо. 14.10.2026 знакомому, с
    которым Василий сам созвонился 12.10 по своей ссылке, пришло «не получилось
    созвониться( давай перенесём?»: сделка так и стояла на «встреча назначена».
    Вернуть систему в диалог — «🤖 Авто» в «Диалогах», это снимает паузу."""
    camp = database.get_contact_campaign(conn, contact_id)
    return bool(camp) and conn.execute(
        "SELECT 1 FROM campaign_paused_contacts WHERE campaign_id=? AND contact_id=?",
        (camp["id"], contact_id)).fetchone() is not None


def _trailing_out_streak(history) -> tuple[int, str | None]:
    """Сколько наших сообщений подряд в хвосте диалога (без ответа) и ts последнего.
    Если хвост — входящее, значит ждём НЕ мы → (0, _)."""
    streak = 0
    last_ts = history[-1]["ts"] if history else None
    for r in reversed(history):
        if r["direction"] == "out":
            streak += 1
        else:
            break
    return streak, last_ts


def _campaign_extra_followup(conn, contact_id: int) -> str | None:
    """Доп. шаблон дожима (шаг сверх FOLLOWUP_TEMPLATES) кампании, которая СЕЙЧАС
    ведёт этот контакт. «Сейчас ведёт» — последняя запись в campaign_contacts:
    тестовые/повторно используемые номера успевают побывать в нескольких
    кампаниях, и брать нужно не первую попавшуюся, а самую свежую."""
    row = conn.execute(
        "SELECT c.extra_followup_template AS t FROM campaign_contacts cc "
        "JOIN campaigns c ON c.id = cc.campaign_id "
        # ORDER BY по sent_at, а НЕ по cc.id: в campaign_contacts столбца id нет вовсе
        # (ключ — пара campaign_id+contact_id). Запрос падал с «no such column: cc.id»,
        # и падал он ВНУТРИ collect_due — то есть весь тик планировщика умирал целиком:
        # ни дожима молчунов, ни напоминаний о созвоне, ни «не дошёл» не отправлялось
        # НИ РАЗУ. Наружу это выглядело как «дожим просто не настроен».
        "WHERE cc.contact_id = ? ORDER BY cc.sent_at DESC LIMIT 1", (contact_id,)
    ).fetchone()
    t = (row["t"] or "").strip() if row else ""
    return t or None


def _split_extra(extra: str) -> tuple[str, str, str]:
    """Текст дожима кампании → (первый шаг, разделитель, второй шаг).
    Разделитель — строка из одних «---»; нет её — второй шаг пустой."""
    import re
    m = re.search(r"(?m)^[ \t]*-{3,}[ \t]*$", extra)
    if not m:
        return extra, "", ""
    return extra[:m.start()], m.group(0), extra[m.end():]


def collect_due(conn, now: datetime | None = None) -> list[Action]:
    now = now or _utcnow()
    actions: list[Action] = []

    # --- НАПОМИНАНИЯ о встрече ---
    deals = conn.execute(
        "SELECT d.id AS deal_id, d.meeting_at, d.contact_id, d.zoom_link, c.name, "
        "c.person_name, c.tg_name, c.tg_user_id "
        "FROM deals d JOIN contacts c ON c.id = d.contact_id "
        "WHERE d.stage = 'meeting_set' AND d.reminder_sent = 0 AND d.meeting_at IS NOT NULL"
    ).fetchall()
    for d in deals:
        dt = _parse_dt(d["meeting_at"])
        if not dt or _owner_holds(conn, d["contact_id"]):
            continue
        hours_left = (dt - now).total_seconds() / 3600
        if REMINDER_MIN_HOURS <= hours_left <= REMINDER_BEFORE_HOURS:
            link = (d["zoom_link"] or "").strip()
            actions.append(Action(
                "reminder", d["contact_id"], d["tg_user_id"], d["name"] or "",
                _reminder_text(d, _local_hhmm(dt), link),
                deal_id=d["deal_id"],
            ))

    # --- НЕДОШЁЛ: встреча прошла, стадия не сдвинулась ---
    overdue = conn.execute(
        "SELECT d.id AS deal_id, d.meeting_at, d.contact_id, c.name, c.person_name, "
        "c.tg_name, c.tg_user_id "
        "FROM deals d JOIN contacts c ON c.id = d.contact_id "
        "WHERE d.stage = 'meeting_set' AND d.meeting_at IS NOT NULL "
        "AND (d.outcome IS NULL OR d.outcome = '')"
    ).fetchall()
    for d in overdue:
        dt = _parse_dt(d["meeting_at"])
        if dt and (now - dt).total_seconds() / 3600 >= NOSHOW_AFTER_HOURS \
                and not _owner_holds(conn, d["contact_id"]):
            actions.append(Action(
                "noshow", d["contact_id"], d["tg_user_id"], d["name"] or "",
                _put_name(NOSHOW_TEMPLATE, _address(d)), deal_id=d["deal_id"],
            ))

    # --- ДОЖИМ молчунов ---
    contacts = conn.execute(
        f"SELECT * FROM contacts WHERE status IN {ACTIVE_STATUSES}"
    ).fetchall()
    for c in contacts:
        history = database.get_history(conn, c["id"])
        streak, last_ts = _trailing_out_streak(history)
        if streak == 0 or last_ts is None:
            continue  # ждём не мы, либо диалога нет
        camp = database.get_contact_campaign(conn, c["id"])
        if not camp:
            # ГЛАВНОЕ ПРАВИЛО (то же, что у listener._should_reply): автоматика
            # трогает только тех, кому кампания РЕАЛЬНО писала. Раньше «нет кампании»
            # просто пропускало проверки паузы/рабочих часов и дожим уходил ВСЕГДА —
            # человеку, попавшему в contacts парсингом чата (не рассылкой), «дожим
            # молчунов» слал «тук-тук, видели сообщение?» бесконечно. 21.08.2026 так
            # получил серию дожимов Виталий Хомутинников — личный знакомый оператора,
            # написавший сам, ни разу не бывший ни в одной кампании. Нет кампании —
            # значит рассылка этому контакту не шла, и дожимать нечего: пропускаем.
            continue
        # Задачи рабочего стола («▶ Старт») дожимает своя лесенка (web/desk_tasks:
        # 6 ч → сутки, с юмором, Telegram и WhatsApp). Общая лесенка написана под
        # холодных — знакомому Василия она пришлась бы как бот из рассылки.
        if (camp["audience_tag"] or "") == "__desk_tasks__":
            continue
        # Оператор ведёт диалог сам («✋ Ручное» в «Диалогах») — дожим этого
        # контакта не трогаем, чтобы не столкнуться с человеком лбами.
        paused = conn.execute(
            "SELECT 1 FROM campaign_paused_contacts WHERE campaign_id=? AND contact_id=?",
            (camp["id"], c["id"])).fetchone() is not None
        warm = bool(camp["warm_ladder"]) if "warm_ladder" in camp.keys() else False
        is_test = bool(c["is_test"]) if "is_test" in c.keys() else False
        # Свои тест-номера в кампании с тёплой лесенкой: кампанию держат на паузе, пока
        # Василий проверяет сценарий на себе, и лесенку надо видеть в любое время суток
        # (тот же принцип, что у теста кампании и ночного режима планировщика).
        warm_test = warm and is_test
        # Воскресенье — отдых на исход: дожим это наша инициатива, ждёт понедельника.
        if paused or (not warm_test
                      and not database.outreach_allowed(camp, database.contact_tz(c))):
            continue
        # Кампания на паузе — дожимы тоже стоят (решение Василия, 02.10.2026). Раньше
        # пауза останавливала только новые заходы, а дожим шёл дальше: в очереди
        # висели «тук-тук» людям из кампаний, остановленных ещё в июле. 'done' не в
        # счёт: «аудитория исчерпана» не значит, что дожимать уже написанных нельзя.
        if camp["status"] == "paused" and not warm_test:
            continue
        # Стартовая трёхшаговая цепочка управляется opener_queue: второе сообщение
        # ждёт короткую паузу, третье — сутки. Общий дожим 5/7/24 часа сюда нельзя
        # подмешивать, иначе человек получит лишние касания между №2 и №3.
        queued = conn.execute(
            "SELECT 1 FROM opener_queue WHERE contact_id=? AND campaign_id=?",
            (c["id"], camp["id"]),
        ).fetchone()
        if queued:
            continue
        # ДИАЛОГ УЖЕ ЗАКРЫТ — НЕ ДОЖИМАЕМ.
        #
        # hot_since ставит агент в момент закрытия («спасибо за интерес, с вами
        # свяжется представитель»), а дальше по промпту положена ТИШИНА: продавать
        # больше нечего, человека ведёт живой представитель. Планировщик про это не
        # знал и видел только «последнее сообщение наше, ответа нет» — 23.09 тестовый
        # контакт #295, закрытый ещё 19.09, получил дожим «добавлю главное, о чём
        # обычно спрашивают» через четыре дня после «с вами свяжется представитель».
        # Для получателя это бот, забывший, о чём договорились.
        if c["hot_since"] if "hot_since" in c.keys() else None:
            continue
        # Встреча назначена — тем более молчим: дальше работает напоминание о
        # созвоне (выше), а не дожим молчуна.
        if conn.execute("SELECT 1 FROM deals WHERE contact_id=? AND stage IN "
                        "('meeting_set','met','won')", (c["id"],)).fetchone():
            continue
        if warm:
            act = _warm_ladder_action(c, history, streak, last_ts, now)
            if act:
                actions.append(act)
            continue
        # Личный разговор со знакомым не превращаем в рекламную цепочку
        # после его приветствия. Напоминания о согласованной встрече выше
        # остаются; один стук молчащему контакту обрабатывается отдельно ниже.
        if (deslop.SHORT_PERSONAL_MARKER in (camp["agent_prompt"] or "")
                and any(r["direction"] == "in" for r in history)):
            continue
        extra = _campaign_extra_followup(conn, c["id"])
        # ТЕКСТ КАМПАНИИ ЗАМЕНЯЕТ ОБЩУЮ ЛЕСЕНКУ, А НЕ ДОБАВЛЯЕТСЯ К НЕЙ.
        #
        # Раньше свой шаблон кампании прикладывался ПОСЛЕ FOLLOWUP_STEPS, и человек
        # сначала получал общие шаги — а они написаны под нетворкинг и прямо предлагают
        # «объединить усилия» и «партнёрство». В продающей кампании это выглядит как
        # сообщение из другой вселенной: 17-18.09 по 9407 трое получили после двух
        # писем про участки в Крыму текст «по "Консалтинг, коучинг; PRO" у вас поток,
        # и его реально усилить, если объединиться» ({spec} подставился из HR-базы,
        # откуда часть контактов и пришла). Для получателя это бот-неадекват.
        #
        # Поэтому: есть текст у кампании — дожимаем ТОЛЬКО им, через 7 часов тишины.
        # Нет — общая лесенка работает как прежде (нетворкинг ею и живёт).
        if extra:
            # Второй дожим (правило Василия, 25.09.2026): только если человек ПРОЧИТАЛ
            # первый и промолчал. Не прочитал — не шлём, контакт просто ждёт.
            #
            # Кампания может задать и второй шаг сама: строка «---» делит текст на два.
            # Общий LAST_NUDGE написан на «вы» («если тема не ваша, просто скажите»), а
            # «ИИ‑Прорыв» пишет знакомым Василия на «ты», и «вы» от друга режет глаз.
            first, _, last = (p.strip() for p in _split_extra(extra))
            last_pool = [last] if last else deslop.LAST_NUDGE
            if any(r["direction"] == "in" for r in history):
                # ЧЕЛОВЕК УЖЕ ОТВЕЧАЛ, а после нашего предложения замолчал (схема
                # Василия, 02.10.2026). Он живой и личку читает — длинный дожим тут
                # лишний. Через 3 часа одно эмодзи: поднимает чат и выглядит как
                # человек, а не рассылка. Молчит дальше — дополнение кампании
                # («добавлю главное…») как последнее сообщение, примерно к 12 часам от
                # предложения. После этого тишина: занят — значит занят. Раньше здесь
                # шли текст через 7 часов и ещё одно «последнее напоминание» через 48.
                steps = [{"after_hours": FOLLOWUP_EMOJI_AFTER_HOURS, "stop_after_day": True,
                          "variants": list(FOLLOWUP_EMOJI), "spec_variants": list(FOLLOWUP_EMOJI)},
                         {"after_hours": FOLLOWUP_FINAL_AFTER_HOURS, "variants": [first],
                          "spec_variants": [first], "after_emoji": True, "stop_after_day": True}]
            else:
                steps = [{"after_hours": 7, "variants": [first], "spec_variants": [first]},
                         {"after_hours": 48, "variants": last_pool,
                          "spec_variants": last_pool, "require_read": True}]
        else:
            steps = FOLLOWUP_STEPS
        if streak > len(steps):
            continue  # уже дожали максимум — оставляем планировщику nurture (ниже)
        step = steps[streak - 1]
        # ДАВНЯЯ ТИШИНА — ОДИН ФИНАЛЬНЫЙ ДОЖИМ И СТОП (решение Василия, 02.10.2026).
        # Наше последнее сообщение старше недели, ответа нет: промежуточные шаги
        # («вы на связи?») после такой паузы звучат как забывчивый бот. Шлём сразу
        # последний шаг лесенки, followup_n = длина лесенки → apply() переводит
        # контакт в nurture, и больше планировщик его не трогает. Схему «отвечал и
        # замолчал после предложения» это не касается: там позже суток уже тишина.
        stale_dt = _parse_dt(last_ts)
        if (stale_dt and not step.get("stop_after_day")
                and (now - stale_dt).total_seconds() / 86400 > FOLLOWUP_STALE_DAYS):
            actions.append(Action(
                "followup", c["id"], c["tg_user_id"], c["name"] or "",
                _followup_text(steps[-1], c, len(steps)),
                followup_n=len(steps), followup_max=len(steps),
            ))
            continue
        if step.get("require_read") and not database.last_out_read(conn, c["id"]):
            continue
        if step.get("after_emoji"):
            # Дополнение идёт только следом за нашим пингом-смайликом. Если последнее
            # наше — обычный текст, значит человек живёт по старой лесенке и дополнение
            # уже получил: повторять его нельзя.
            #
            # Раньше проверяли «есть ли в сообщении буквы»: пинг был голым смайликом.
            # Теперь он с именем («Виктория 🙂»), буквы в нём есть всегда, и такая
            # проверка отрезала бы дополнение НАВСЕГДА. Считаем пингом короткое
            # сообщение, которое заканчивается смайликом: имя плюс эмодзи — это
            # по-прежнему пара слов, а настоящий дожим — несколько предложений.
            if not _is_emoji_ping(history[-1]["text"] or ""):
                continue
        if step.get("stop_after_day"):
            # Сутки с предложения прошли (ночь или пауза сдвинули шаги) — уже не пишем.
            offer_dt = _parse_dt(history[-streak]["ts"])
            if offer_dt and (now - offer_dt).total_seconds() / 3600 > FOLLOWUP_STOP_HOURS:
                continue
        last_dt = _parse_dt(last_ts)
        if not last_dt:
            continue
        # Пауза считается ОТ ПОСЛЕДНЕГО нашего сообщения и своя для каждого шага:
        # первый пинг — тем же днём (лид ещё тёплый), последний — через сутки.
        if (now - last_dt).total_seconds() / 3600 >= step["after_hours"]:
            actions.append(Action(
                "followup", c["id"], c["tg_user_id"], c["name"] or "",
                _followup_text(step, c, streak), followup_n=streak, followup_max=len(steps),
            ))

    # --- ЭМОДЗИ ПОСЛЕ СТУКА без ответа ---
    # knock_at слушатель обнуляет, как только человек ответил, поэтому непустой knock_at
    # при пустом sent_at и есть «постучались, молчит». Номер — тот, что стучался
    # (cc.account_id): стук из прогрева ложится в messages без account_id, и общий
    # выбор аккаунта по последнему исходящему такого человека не находил.
    fmt = "%Y-%m-%d %H:%M:%S"
    knocked = conn.execute(
        "SELECT cc.campaign_id, cc.contact_id, cc.account_id, c.name, c.person_name, "
        "c.tg_name, c.tg_user_id, c.work_tz "
        "FROM campaign_contacts cc JOIN contacts c ON c.id = cc.contact_id "
        "WHERE cc.knock_at IS NOT NULL AND cc.sent_at IS NULL AND cc.knock_nudge_at IS NULL "
        "AND cc.knock_at <= ? AND cc.knock_at >= ? AND cc.account_id IS NOT NULL "
        "AND c.tg_user_id IS NOT NULL AND c.deleted_at IS NULL AND COALESCE(c.is_test,0)=0 "
        "AND c.hot_since IS NULL AND c.status IN ('new','messaged')",
        ((now - timedelta(hours=KNOCK_NUDGE_AFTER_HOURS)).strftime(fmt),
         (now - timedelta(hours=KNOCK_NUDGE_MAX_AGE_HOURS)).strftime(fmt)),
    ).fetchall()
    for k in knocked:
        camp = conn.execute("SELECT * FROM campaigns WHERE id=?", (k["campaign_id"],)).fetchone()
        if not camp or camp["status"] == "paused" \
                or not database.outreach_allowed(camp, database.contact_tz(k)):
            continue
        if conn.execute("SELECT 1 FROM campaign_paused_contacts WHERE campaign_id=? AND contact_id=?",
                        (k["campaign_id"], k["contact_id"])).fetchone():
            continue
        # С ИМЕНЕМ, а не голым смайликом. Одно «👀» в личке выглядит как случайное
        # касание бота: человек не понимает, кто и зачем ткнул в чат. «Виктория 👀»
        # читается как живой человек, который вспомнил про разговор. Имя берём тем же
        # _address, что и остальные сообщения: «Имя» или «Имя Отчество», без фамилии
        # (правило Василия) и без заглушек вроде «lead» — не опознали, шлём один
        # смайлик, как раньше.
        emo = KNOCK_NUDGE_EMOJI[k["contact_id"] % len(KNOCK_NUDGE_EMOJI)]
        who = _address(k)
        actions.append(Action(
            "knock_nudge", k["contact_id"], k["tg_user_id"], k["name"] or "",
            f"{who} {emo}" if who else emo,
            account_id=k["account_id"],
        ))
    return actions


def apply(conn, action: Action) -> None:
    """Отмечает результат в книжке после успешной отправки."""
    # Напоминание и «не дошёл» тоже кладём в переписку: раньше их не было ни в
    # «Диалогах», ни в истории для агента — «не получилось созвониться» знакомому
    # 14.10.2026 нашлось только в самом Telegram.
    if action.kind in ("reminder", "noshow") and action.tg_msg_ids:
        database.add_message(conn, action.contact_id, "out", action.text, intent=None,
                             account_id=action.account_id, tg_msg_ids=action.tg_msg_ids)
    if action.kind == "reminder" and action.deal_id:
        conn.execute("UPDATE deals SET reminder_sent = 1 WHERE id = ?", (action.deal_id,))
    elif action.kind == "noshow" and action.deal_id:
        conn.execute("UPDATE deals SET outcome = 'no_show', stage = 'lost' WHERE id = ?", (action.deal_id,))
        database.set_status(conn, action.contact_id, "nurture")
    elif action.kind == "followup":
        # фиксируем сам пинг как исходящее — счётчик дожима = trailing-out streak.
        # Зовётся ТОЛЬКО после подтверждённой доставки (вызывающий проверяет, что
        # Telegram вернул id сообщений), поэтому account_id/tg_msg_ids здесь всегда
        # заполнены — по ним видно, с какого номера ушло и что именно.
        database.add_message(conn, action.contact_id, "out", action.text, intent=None,
                             account_id=action.account_id, tg_msg_ids=action.tg_msg_ids)
        cap = action.followup_max or len(FOLLOWUP_TEMPLATES)
        if action.followup_n >= cap:
            database.set_status(conn, action.contact_id, "nurture")  # дожали максимум
    elif action.kind == "knock_nudge":
        # Статус не трогаем: человек по-прежнему «постучались, ждём ответа».
        database.add_message(conn, action.contact_id, "out", action.text, intent=None,
                             account_id=action.account_id, tg_msg_ids=action.tg_msg_ids)
        conn.execute("UPDATE campaign_contacts SET knock_nudge_at=datetime('now') "
                     "WHERE contact_id=? AND knock_at IS NOT NULL", (action.contact_id,))


def check_stuck_replies(conn, now: datetime | None = None,
                        alarms: list | None = None) -> int:
    """Сторож: контакту пришло входящее, а мы не ответили дольше STUCK_REPLY_HOURS.

    ЗАЧЕМ. 12-13.08.2026 агент дважды промолчал живым тестовым лидам подряд — один
    раз слушатель пропустил ответ мимо рестарта сервиса, второй раз голосовое
    сообщение падало в необрабатываемую ветку. Обе причины нашли и починили
    (channels/listener.py), но узнали о них СЛУЧАЙНО — оператор сам заметил в своём
    Telegram, что бот не отвечает. Причина завтра может быть третьей, ещё не
    найденной. Эта функция не чинит причины — она делает так, чтобы молчание было
    ВИДНО в колокольчике, какой бы ни была причина, включая ещё не открытые баги.

    Ничего не шлёт контакту (в отличие от дожима/reminder/noshow выше) — только
    пишет тревогу оператору. Ночью (antiban.within_work_hours()=False) не бьём:
    задержка ответа ночью сделана намеренно (см. listener._handle_private, «ночью
    живым людям не пишем»), это не сбой, и будить оператора этим не нужно.

    Не спамит на каждый tick: если тревога по этому же входящему уже стоит в
    колокольчике — молчит, пока не появится новое (более позднее) входящее.
    """
    if not antiban.within_work_hours(now):
        return 0
    now = now or _utcnow()
    fired = 0
    # Копим уведомления, а шлём их ПОСЛЕ закрытия conn: см. ниже про lock.
    alarms = [] if alarms is None else alarms
    # ТОЛЬКО диалоги, которые ведёт агент РАБОТАЮЩЕЙ кампании. 03.12.2026 Василий:
    # «агент пишет мне, даже когда я лично общаюсь — это лишнее». Раньше сторож брал
    # всех в статусе messaged/in_dialog, и в тревоги сыпались личные переписки на
    # родных номерах (acc_role='own': 70…, 913…, 988…) — например, контакт из старой
    # приостановленной кампании, с которым Василий теперь говорит сам. Там агент
    # молчит НАМЕРЕННО, и тревога — шум.
    # Правило: контакт числится в кампании со статусом 'running', и последнее
    # входящее пришло не на родной номер — разве что этот родной номер и есть тот,
    # с которого кампания писала этому контакту.
    camp_accs: dict[int, set] = {}
    for r in conn.execute(
        "SELECT cc.contact_id, cc.account_id FROM campaign_contacts cc "
        "JOIN campaigns cm ON cm.id = cc.campaign_id "
        "WHERE cm.status = 'running' AND COALESCE(cm.archived, 0) = 0"
    ).fetchall():
        camp_accs.setdefault(r["contact_id"], set()).add(r["account_id"])
    own_ids = {r["id"] for r in conn.execute(
        "SELECT id FROM accounts WHERE COALESCE(acc_role,'')='own'").fetchall()}
    contacts = conn.execute(
        f"SELECT id, name FROM contacts WHERE status IN {ACTIVE_STATUSES}"
    ).fetchall()
    for c in contacts:
        if c["id"] not in camp_accs:
            continue  # не в работающей кампании — агент этот диалог не ведёт
        history = database.get_history(conn, c["id"])
        if not history or history[-1]["direction"] != "in":
            continue  # ждём не мы — либо диалога нет, либо последний ход наш
        last_in = conn.execute(
            "SELECT account_id FROM messages WHERE contact_id=? AND direction='in' "
            "ORDER BY id DESC LIMIT 1", (c["id"],)).fetchone()
        in_acc = last_in["account_id"] if last_in else None
        if in_acc in own_ids and in_acc not in camp_accs[c["id"]]:
            continue  # написал на родной номер мимо кампании — это личная переписка
        last_ts = history[-1]["ts"]
        last_dt = _parse_dt(last_ts)
        if not last_dt or (now - last_dt).total_seconds() / 3600 < STUCK_REPLY_HOURS:
            continue
        already = conn.execute(
            "SELECT 1 FROM events WHERE contact_id=? AND type='stuck_reply' AND ts >= ? LIMIT 1",
            (c["id"], last_ts),
        ).fetchone()
        if already:
            continue  # по ЭТОМУ входящему уже сообщили, не дублируем каждые 15 минут
        mins = int((now - last_dt).total_seconds() // 60)
        who = c["name"] or ("#" + str(c["id"]))
        database.add_event(
            conn, "stuck_reply", f"⏳ Не отвечено вовремя: {who}",
            f"Написал(а) {mins} мин назад, ответа от агента до сих пор нет. Причина может "
            f"быть любая (слушатель отвалился, ошибка модели, ещё не найденный баг) — "
            f"открой карточку и посмотри диалог.",
            level="bad", contact_id=c["id"],
        )
        # В ЛИЧКУ ТОЖЕ, но ПОСЛЕ цикла. notify открывает СВОЁ соединение, а здесь
        # уже идёт запись (add_event выше): второй писатель по тому же файлу ждёт
        # busy_timeout и падает с «database is locked». 30.10-03.11.2026 из-за этого
        # молча не ушло НИ ОДНО уведомление, хотя тревоги в колокольчик встали
        # исправно — ровно та же немота, которую этот сторож и должен был лечить.
        last_txt = (history[-1]["text"] or "").strip()   # get_history → Row, без .get()
        alarms.append((
            f"stuck:{c['id']}",
            f"🔴 Агент не ответил: {who}",
            f"Человек написал {mins} мин назад, ответа от агента нет.\n"
            + (f"Его последнее сообщение: {last_txt[:200]}\n" if last_txt else "")
            + "Причина может быть любая (слушатель, ошибка модели, новый баг) — "
              "посмотри диалог и ответь руками, если лид живой.",
            c["id"], None))
        fired += 1
    return fired


# Сколько слушатель может быть выключен, прежде чем это станет тревогой. Короткая пауза
# — норма: операции с сессией (2FA, запаска, перелогин) сами гасят слушателя на минуты
# и поднимают обратно (см. web/app._listener_released, channels/session_spare).
LISTENER_DOWN_MIN = 20
_LISTENER_ALERT_KEY = "listener_down_alert_ts"


# Сколько кампания может стоять в 'running', ничего не отправляя В РАБОЧИЕ ЧАСЫ,
# прежде чем это станет тревогой. Два часа: дневной объём распределён на окно 09-21,
# и обычная пауза между заходами — 15-60 минут.
CAMPAIGN_STALLED_HOURS = 2
_CAMPAIGN_ALERT_KEY = "campaign_stalled_alert"


def check_campaigns_stalled(conn, now: datetime | None = None,
                            alarms: list | None = None) -> int:
    """Сторож: кампания в статусе 'running', окно открыто, а отправок нет.

    ЗАЧЕМ. 'running' значит «идёт», но по факту рассылка встаёт молча: все номера в
    автопаузах, упёрлись в дневной лимит, кончилась очередь, сдох планировщик. 17-19.09
    по 9407 кампания так простояла трое суток, и владелец заметил это, только открыв
    пульт. notify_sending_resumed сообщает, когда отправки ПОШЛИ; обратный случай —
    когда они встали — не сообщал никто.

    Бьём только в рабочее окно САМОЙ кампании: ночью и в воскресенье тишина штатная
    (database.outreach_allowed), и тревожить ею бессмысленно.

    Возвращает число кампаний, по которым подняли тревогу.
    """
    now = now or _utcnow()
    fired = 0
    alarms = [] if alarms is None else alarms
    rows = conn.execute(
        "SELECT * FROM campaigns WHERE status='running' AND COALESCE(archived,0)=0"
    ).fetchall()
    for camp in rows:
        if not database.outreach_open_anywhere(conn, camp):
            continue                 # вне окна кампании — тишина по расписанию
        last = conn.execute(
            "SELECT MAX(sent_at) t FROM campaign_contacts WHERE campaign_id=?",
            (camp["id"],)).fetchone()["t"]
        last_dt = _parse_dt(last) if last else None
        if last_dt and (now - last_dt).total_seconds() / 3600 < CAMPAIGN_STALLED_HOURS:
            continue                 # недавно отправляла — всё в порядке
        left = conn.execute(
            "SELECT COUNT(*) c FROM campaign_contacts cc JOIN contacts c ON c.id=cc.contact_id "
            "WHERE cc.campaign_id=? AND c.status='new'", (camp["id"],)).fetchone()["c"]
        if not left:
            continue                 # очередь выбрана — это не поломка, а конец аудитории
        key = f"{_CAMPAIGN_ALERT_KEY}:{camp['id']}"
        today = _msk_date_key()
        if (database.get_setting(conn, key, "") or "") == today:
            continue                 # за сегодня по этой кампании уже сообщили
        since = (f"с {last_dt.strftime('%d.%m %H:%M')} UTC" if last_dt
                 else "ни одной отправки вообще")
        database.add_event(
            conn, "campaign_stalled", f"🛑 Кампания встала: «{camp['name']}»",
            f"Статус running, окно открыто, в очереди ещё {left} человек, "
            f"а отправок нет {since}. Причина обычно одна из: все номера в автопаузах, "
            f"упёрлись в дневной лимит, нет живых аккаунтов на кампании.",
            level="bad", campaign_id=camp["id"])
        # Личку кладём в alarms — шлёт вызывающий, после закрытия conn (lock).
        alarms.append((
            f"campaign_stalled:{camp['id']}",
            f"🛑 Кампания встала: «{camp['name']}»",
            f"Статус running, рабочее окно открыто, в очереди ещё {left} человек, "
            f"а отправок нет {since}.\n"
            "Обычно это автопаузы номеров, дневной лимит или нет живых аккаунтов.",
            0, camp["id"]))
        database.set_setting(conn, key, today)
        fired += 1
    return fired


def _msk_date_key() -> str:
    """Сегодняшняя дата по Москве — «один раз за сутки» считаем по рабочему дню."""
    from channels.antiban import msk_now
    return msk_now().strftime("%Y-%m-%d")


def check_listener_down(conn, listening: int, enabled: bool,
                        now: datetime | None = None,
                        alarms: list | None = None) -> bool:
    """Сторож: слушатель входящих не держит НИ ОДНОГО аккаунта дольше LISTENER_DOWN_MIN.

    ЗАЧЕМ. 26.08.2026 слушателя выключили тумблером в пульте в 17:01 и не включили
    обратно. Три с половиной часа система была глухой: входящие ответы не попадали
    никуда (ни в «Диалоги», ни агенту), а дожим не уходил вовсе — планировщик шлёт
    ТОЛЬКО через соединения слушателя (listener.send_via_listener), и за это время
    накопилось 340 отказов «аккаунт не подключён слушателем». Все 340 ушли в лог
    systemd, которого никто не читает, а в колокольчике не было ни строчки.

    Выключенный слушатель — не отдельная поломка, а состояние, в котором ломается
    ВСЁ остальное: приём ответов, авто-ответ агента, дожим, напоминания о созвоне.
    Поэтому тревога отдельная и уровня bad, а не сообщение в лог.

    Молчит про короткие паузы: операции с сессией аккаунта гасят слушателя намеренно
    на секунды-минуты, и бить тревогу на каждую — значит приучить не смотреть в
    колокольчик. Отметку «когда впервые увидели тишину» держим в settings, а не в
    памяти процесса: тик переживает рестарт сервиса, а состояние в памяти — нет.

    Возвращает True, если тревога записана.
    """
    now = now or _utcnow()
    alarms = [] if alarms is None else alarms
    if listening > 0 and enabled:
        database.set_setting(conn, _LISTENER_ALERT_KEY, "")   # ожил — забываем
        return False
    since_raw = (database.get_setting(conn, _LISTENER_ALERT_KEY, "") or "").strip()
    if not since_raw:
        # первый тик тишины: запоминаем момент и ждём — вдруг это пауза на 2FA
        database.set_setting(conn, _LISTENER_ALERT_KEY, now.isoformat())
        return False
    if since_raw.startswith("fired:"):
        return False                          # уже сообщили, не повторяем каждые 15 мин
    since = _parse_dt(since_raw)
    if not since or (now - since).total_seconds() / 60 < LISTENER_DOWN_MIN:
        return False
    mins = int((now - since).total_seconds() // 60)
    why = ("выключен тумблером в пульте" if not enabled
           else "включён, но не подключил ни одного аккаунта")
    database.add_event(
        conn, "listener_down", "🔇 Слушатель входящих молчит",
        f"Уже {mins} мин: {why}. Пока так — входящие ответы не попадают ни в «Диалоги», "
        f"ни агенту, а дожим и напоминания о созвоне НЕ отправляются (планировщик шлёт "
        f"только через слушателя). Проверь тумблер «Слушатель» и статус аккаунтов.",
        level="bad")
    # Глухая система — худшее из критических состояний: ломается приём ответов,
    # агент, дожим и напоминания сразу. Личку шлёт вызывающий, после закрытия conn:
    # notify пишет свой флаг отдельным соединением и внутри записи ловит lock.
    alarms.append((
        "listener_down",
        "🔇 Слушатель входящих молчит",
        f"Уже {mins} мин: {why}.\n"
        "Пока так — ответы клиентов не попадают ни в «Диалоги», ни агенту, "
        "а дожим и напоминания НЕ уходят. Проверь тумблер «Слушатель» в пульте.",
        0, None))
    database.set_setting(conn, _LISTENER_ALERT_KEY, f"fired:{now.isoformat()}")
    return True


async def tick(send=None) -> int:
    """Один проход: собрать due, отправить (если есть send), отметить. Возвращает число действий.
    send: async callable(Action) -> None. Если None — сухой прогон (печать)."""
    with database.get_conn() as conn:
        actions = collect_due(conn)
    for a in actions:
        if send is not None:
            try:
                await send(a)
            except Exception as e:
                print(f"[send error] {a.kind} contact {a.contact_id}: {e}")
                continue
        else:
            print(f"[DRY] {a.kind} -> {a.name or a.contact_id} (tg={a.tg_user_id}): {a.text}")
        with database.get_conn() as conn:
            apply(conn, a)
    with database.get_conn() as conn:
        stuck = check_stuck_replies(conn)
        if stuck:
            print(f"[сторож] новых тревог «не отвечено вовремя»: {stuck}")
    return len(actions)


async def run_loop(send, interval_min: int = TICK_INTERVAL_MIN) -> None:
    """Боевой цикл с APScheduler. send подаёт channels/telegram.py."""
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    sch = AsyncIOScheduler()
    sch.add_job(tick, "interval", minutes=interval_min, args=[send], next_run_time=datetime.now())
    sch.start()
    print(f"Планировщик запущен (каждые {interval_min} мин). Ctrl+C для остановки.")
    await asyncio.Event().wait()  # держим процесс


def _dry_run(apply_changes: bool) -> None:
    database.init_db()
    with database.get_conn() as conn:
        actions = collect_due(conn)
        if not actions:
            print("Нечего делать: нет напоминаний/дожимов на сейчас.")
            return
        for a in actions:
            print(f"[{a.kind}] -> {a.name or a.contact_id}: {a.text}")
            if apply_changes:
                apply(conn, a)
    print(f"\nИтого действий: {len(actions)}" + (" (помечены в книжке)" if apply_changes else " (сухой прогон)"))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Планировщик AXIOM (напоминания + дожим)")
    p.add_argument("--apply", action="store_true", help="пометить в книжке (без реальной отправки)")
    args = p.parse_args()
    _dry_run(args.apply)
