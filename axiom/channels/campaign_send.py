"""Отправка первого сообщения по кампании (антибан-лимиты, человеческий темп).

Запускается веб-пультом в отдельном процессе:

    python -m channels.campaign_send <campaign_id> --limit N

Берёт аудиторию кампании (status='new', подходящий канал, фильтр по тегу),
шлёт первое сообщение из шаблона кампании ({name} подставляется), соблюдает
дневной лимит и паузы, пишет в книжку и в campaign_contacts.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import pathlib
import time
from datetime import datetime, timedelta

from telethon.errors import FloodWaitError
from telethon.sessions import StringSession
from telethon.tl.functions.contacts import AddContactRequest
from telethon.tl.types import InputPhoneContact

import config
from db import database
from channels import fio, name_check, opener_lint
from channels.telegram import (
    _build_client, build_client, _send_parts, _resolve_entity, OUTREACH_PAUSE,
)
from channels.warmup import _setup_profile
from channels.antiban import classify_error


class OpenerIsPromptError(RuntimeError):
    """В шаблоне первого сообщения лежит промпт/инструкция, а не текст письма.
    Раз каждая строка шаблона уходит человеку отдельным сообщением (см. _parts),
    такой «опенер» нельзя слать вообще ни по одному каналу."""

# Простой сценарий: первое касание → короткая пауза → второе, если человек молчит →
# третье ровно через сутки. После третьего молчуна отмечаем «игнор» и не дожимаем.
OPENER_SECOND_PAUSE = (15.0, 30.0)
MAX_OPENER_PARTS = 3


# Сколько ждать, прежде чем считать лок брошенным (процесс убит, сервис перезапущен).
LOCK_STALE_SEC = 30 * 60
# Потолок жизни одного захода. Обычный заход — 3-8 минут (подключение команды,
# медленные прокси до ~4 мин, отправка с паузами). 28.09.2026 заход pid 1019288
# завис в петле Telethon «Server sent a very new message» и держал сессии 9 часов.
# По истечении процесс завершается сам: ОС закрывает его соединения, pid умирает —
# и бронь сессий, и лок кампании освобождаются честно, а не по таймеру у живого.
RUN_MAX_SEC = 25 * 60

# Замороженный Telegram номер (frozen_at) в холодную не берём столько дней, потом
# пробуем снова: разморозили — вернётся в работу сам, нет — отметка обновится.
FROZEN_RETRY_DAYS = 3


class _RunLock:
    """Один отправляющий процесс на кампанию.

    «🧪 Тест» и «▶ Запустить» — разные кнопки, каждая поднимает свой процесс, и
    ничто не мешало нажать их подряд: 08.08.2026 по кампании #9406 одновременно
    работали ТРИ. От дубля человек защищён атомарным захватом контакта, так что
    двум процессам из трёх доставались одни «[skip] уже занят» — и последний
    писал в колокольчик «отправлено 0: флуд-лимит/спам-блок». Отправка при этом
    шла нормально. Ложная тревога, из-за которой ищут несуществующий бан.

    Лок — файл, создаваемый атомарно (O_EXCL), поэтому гонки между процессами
    нет. Протухший подбираем через LOCK_STALE_SEC: иначе убитый по пути процесс
    заклинил бы кампанию навсегда.
    """

    def __init__(self, cid: int) -> None:
        import os
        self.path = config.BASE_DIR / "data" / "locks" / f"campaign_{cid}.lock"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fd: int | None = None
        self._os = os

    def acquire(self) -> bool:
        os = self._os
        for _ in range(2):
            try:
                self._fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(self._fd, str(os.getpid()).encode())
                return True
            except FileExistsError:
                try:
                    age = time.time() - self.path.stat().st_mtime
                except OSError:
                    continue                       # файл увели прямо сейчас — пробуем снова
                # В локе лежит PID. Если такого процесса уже нет — заход не «идёт», а
                # был убит (перезапуск сервиса, деплой, падение), и ждать LOCK_STALE_SEC
                # незачем: полчаса кампания отвечала «заход уже идёт» на пустом месте,
                # а кнопка при этом рапортовала об успехе.
                # Живого держателя НЕ вытесняем ни в каком возрасте: 28.09.2026 заход
                # завис, через 30 минут лок у него забрали, и дальше по кампании
                # работали два процесса с одними и теми же сессиями. Зависший заход
                # сам себя гасит по RUN_MAX_SEC — после этого лок и освободится.
                # Лок без читаемого pid (процесс упал между созданием файла и записью)
                # проверить нечем — такой подбираем только по возрасту.
                try:
                    known = int(self.path.read_text().strip() or 0) > 0
                except (OSError, ValueError):
                    known = False
                if known and self._holder_alive():
                    return False
                if not known and age < LOCK_STALE_SEC:
                    return False
                print(f"[lock] прошлый заход брошен {int(age // 60)} мин назад "
                      f"(держатель мёртв) — забираю лок")
                try:
                    self.path.unlink()
                except OSError:
                    return False
        return False

    def _holder_alive(self) -> bool:
        """Жив ли процесс, записавший себя в лок. Нечитаемый/чужой лок считаем живым:
        ошибиться в эту сторону безопаснее — двух отправщиков на кампанию быть не должно."""
        os = self._os
        try:
            pid = int(self.path.read_text().strip() or 0)
        except (OSError, ValueError):
            return True
        if pid <= 0 or pid == os.getpid():
            return True
        # Linux (боевой сервер): /proc — самый прямой ответ, есть ли такой процесс.
        proc = pathlib.Path("/proc")
        if proc.exists():
            return (proc / str(pid)).exists()
        try:
            os.kill(pid, 0)      # сигнал 0 ничего не делает, только проверяет наличие
        except ProcessLookupError:
            return False
        except PermissionError:
            return True          # процесс есть, но чужой — значит живой
        except OSError:
            return True          # Windows на мёртвый PID даёт WinError 87 — не рискуем
        return True

    def release(self) -> None:
        os = self._os
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
        try:
            self.path.unlink()
        except OSError:
            pass


def own_knock_template(camp) -> str:
    """Свой стук кампании (campaigns.quiet_opener_template), пусто — нет.

    Кампания со своим стуком пишет первым сообщением ТОЛЬКО его, с любого номера
    команды: «Привет, Илья! Как поживаешь? Это Василий…». Оффера в нём нет. Не
    ответили за сутки — одно эмодзи (scheduler, KNOCK_NUDGE). Ответили — дальше
    говорит агент кампании (listener), а не общий KNOCK_PITCH: тот написан под
    Крым и ушёл бы знакомым Василия из «ИИ‑Прорыва» про миндальные сады."""
    try:
        return ((camp or {}).get("quiet_opener_template") or "").strip()
    except AttributeError:
        return ""


def _own_knock_parts(template: str, name: str) -> list[str]:
    """Текст своего стука. Имени нет — убираем обращение вместе с запятой:
    «Привет, {имя}!» → «Привет!», а не «Привет, !». Стук дружеский, на «ты»,
    поэтому только имя: «Илья», а не «Илья Петрович»."""
    import re
    name = ((name or "").strip().split() or [""])[0]
    if not name:
        template = re.sub(r"[ \t]*,?[ \t]*\{\s*(?:имя|name)\s*\}", "", template,
                          flags=re.IGNORECASE)
    return _parts(template, name or "")[:1]


def _contact_first_name(entity) -> str:
    """Имя из Telegram, если это узнаваемое русское имя, иначе пусто.

    У номера, в чьей книжке человек записан, first_name — это подпись из книжки
    («Илья ПП Сочи»), то есть ровно то имя, которым владелец номера зовёт
    человека. Ищем имя во всей подписи, а не в первом слове: половина книжки
    записана с фамилии («Зырянов Сергей ИЮМ»)."""
    return fio.first_in_label(_book_label(entity))


def _book_label(entity) -> str:
    """Как человек подписан у номера: имя и фамилия из Telegram одной строкой."""
    return " ".join(x for x in (getattr(entity, "first_name", "") or "",
                                getattr(entity, "last_name", "") or "") if x).strip()


def _load_campaign(cid: int) -> dict | None:
    with database.get_conn() as conn:
        row = conn.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
    return dict(row) if row else None


def _channels(channel: str | None) -> list[str]:
    return [c.strip() for c in (channel or "").split(",") if c.strip()]


def _audience(cid: int, tag: str | None, channel: str, cap: int, test: bool = False,
              exclude_paused: bool = True, verified_only: bool | None = None,
              only_contacts: list[int] | None = None, sender_id: int | None = None):
    """Аудитория для TG-отправки: контакты со status='new', достижимые по Telegram.
    test=True — ТОЛЬКО тестовые (is_test=1): «кнопка Тест» шлёт исключительно на свои
    номера, боевой аудитории коснуться не может даже при большом лимите.
    Контакты, поставленные на паузу ИМЕННО в этой кампании (campaign_paused_contacts),
    пропускаем при РЕАЛЬНОЙ отправке (exclude_paused=True) — частичная пауза без
    остановки всей рассылки. Но при проверке «аудитория исчерпана ли» пауза не в счёт
    (exclude_paused=False) — поставленные на паузу контакты НЕ ушли навсегда, кампания
    не должна помечаться done только из-за того, что все оставшиеся сейчас на паузе.

    verified_only — брать только тех, кого достанем БЕЗ ImportContacts (@username или
    уже пробитый tg_user_id). None = взять флаг campaigns.tg_verified_only. Зачем: у
    непробитого номера отправка резолвит его прямо в момент выстрела, и если номера в
    Telegram нет — это промах. Промахов у нас 38% от проверенных, а серия промахов
    подряд с одного аккаунта — самый явный признак спамера. Пробив делает отдельный
    дозированный phone_resolve (25/аккаунт в сутки, контакт удаляется сразу).

    sender_id — только свои для этого номера: закреплённые за ним
    (contacts.outreach_account_id) и незакреплённые. Нужен стуку из прогрева, где
    номер один и чужих знакомых он брать не должен."""
    # Боевая кампания без сегмента никогда не означает «вся база». Старые записи с
    # пустым тегом тоже безопасно остановятся, пока оператор не назначит сегмент.
    if not test and not (tag or "").strip():
        return []
    # deleted_at — контакт в корзине (web/app.py contacts_bulk_delete). Карточка ещё
    # жива и восстановима, но писать ей нельзя: выделенный по ошибке и удалённый
    # человек не должен получить сообщение только потому, что рассылка не знает о
    # корзине.
    # Третий путь — только id + закреплённый номер: знакомые из своих переписок
    # (web/tg_dialogs) часто без @ника и со скрытым номером, но их диалог есть у
    # закреплённого аккаунта, и он достанет человека по id (telegram._resolve_entity).
    where = ("status='new' AND deleted_at IS NULL AND (username IS NOT NULL OR phone IS NOT NULL "
             "OR (tg_user_id IS NOT NULL AND outreach_account_id IS NOT NULL))")
    params: list = []
    # Общие тестовые номера могут хранить привязку от прошлого прогона другой
    # кампании. Их область задаёт test_campaign_id ниже, а не боевая привязка.
    if not test:
        where += " AND (outreach_campaign_id IS NULL OR outreach_campaign_id=?)"
        params.append(cid)
    if exclude_paused:
        where += " AND id NOT IN (SELECT contact_id FROM campaign_paused_contacts WHERE campaign_id=?)"
        params.append(cid)
    # Кому уже постучался прогреваемый номер («Здравствуйте, Максим?», warmup._knock),
    # тот из обычной очереди выбывает, пока не ответит. Иначе человек получает два
    # знакомства подряд с РАЗНЫХ номеров: короткий вопрос от одного и полноценное
    # первое письмо от другого. Ответит — питч ему отправит слушатель, тем же
    # аккаунтом, что и стучался, и там же проставится sent_at.
    # Признак — только knock_at: слушатель при ответе обнуляет его сам. Условие
    # «и sent_at пуст» пропускало строки, где sent_at заполнился (DEFAULT колонки
    # при стуке из прогрева), и человек получал стук каждые 15 минут.
    where += (" AND id NOT IN (SELECT contact_id FROM campaign_contacts "
              "WHERE knock_at IS NOT NULL)")
    # Этот отправщик шлёт через Telegram, поэтому берём контакты с доступным TG.
    # В ТЕСТ-режиме отсев по достижимости не применяем вовсе: это свои номера, спамом
    # они быть не могут, а гейт «только пробитые» (tg_verified_only, по умолчанию ВКЛ)
    # выкидывал их все — свежедобавленный номер не пробит по определению. Наружу это
    # выглядело так: кнопка «🧪 Тест» бодро отвечала «пошло на 3 номера», отправщик
    # молча находил ноль, и в Telegram не приходило ничего.
    if sender_id is not None:
        where += " AND (outreach_account_id IS NULL OR outreach_account_id=?)"
        params.append(int(sender_id))
    if "telegram" in _channels(channel) and not test:
        # Закреплённый за WhatsApp человек ждёт WhatsApp (queue_whatsapp), даже если
        # он есть и в Telegram: там с ним и общаются.
        where += " AND COALESCE(outreach_channel,'telegram')<>'whatsapp'"
        where += " AND has_tg IN ('yes','unknown')"
        # «Не тот человек за ником» остаётся status='new' до правки оператором, а отбор
        # идёт ORDER BY id: 30.09.2026 один такой контакт вставал первым в каждый заход
        # «Ремонт Сочи» (35 раз за день), кампания не отправила ничего, а номер 35 раз
        # резолвил чужой ник. Поправит ник — сверка обновит name_match, и он вернётся.
        where += " AND COALESCE(name_match,'')<>'mismatch'"
        if verified_only is None:
            with database.get_conn() as conn:
                row = conn.execute(
                    "SELECT COALESCE(tg_verified_only,1) v FROM campaigns WHERE id=?", (cid,)
                ).fetchone()
            verified_only = bool(row["v"]) if row else True
        if verified_only:
            where += " AND " + database.TG_REACHABLE_SQL
    # Тестовые номера — ТОЛЬКО для кнопки «🧪 Тест», в боевой заход они не попадают.
    # Раньше боевой заход брал их наравне с лидами, да ещё первыми (сортировка была
    # is_test DESC), и при дневном лимите 3 вся квота уходила на три собственных номера
    # оператора. Кнопка «Тест» перед этим сбрасывала их обратно в 'new' — так что круг
    # замыкался: сколько ни запускай, реальная база не получала НИ ОДНОГО сообщения,
    # а в ленте бодро писалось «отправлено» (на свои же номера).
    where += " AND COALESCE(is_test,0)=" + ("1" if test else "0")
    if test:
        # Тестовый номер принадлежит ТОЙ кампании, куда его добавили: свой номер, уже
        # бывший реальным лидом кампании A, добавляют в тест кампании B — ему дописывают
        # тег B и сбрасывают статус. NULL — старые записи, для них поведение как раньше.
        where += " AND (test_campaign_id IS NULL OR test_campaign_id=?)"
        params.append(cid)
        # Оператор выбрал в диалоге теста КОНКРЕТНЫЕ свои номера — шлём ровно им.
        # Пусто = всем тест-номерам, как раньше.
        if only_contacts:
            where += " AND id IN ({})".format(",".join("?" * len(only_contacts)))
            params.extend(only_contacts)
    # Тег аудитории отбирает БОЕВУЮ базу. К своим тест-номерам он не применяется:
    # это одни и те же 2-3 родных номера владельца на все кампании, и требовать от
    # них тег каждой новой кампании — значит заводить их заново перед каждым тестом.
    # Пока так и было: номера, добавленные в кампанию A, для кампании B не
    # существовали, и «Тест» молча находил ноль. Принадлежность тест-номера кампании
    # уже задаёт test_campaign_id выше (NULL = общий, годится всем).
    if tag and not test:
        where += " AND tags LIKE ?"
        params.append(f"%{tag}%")
    with database.get_conn() as conn:
        return conn.execute(
            f"SELECT * FROM contacts WHERE {where} ORDER BY id LIMIT ?",
            (*params, cap),
        ).fetchall()


def _audience_report(cid: int, camp: dict) -> str:
    """Куда делась аудитория — цифрами, одной строкой.

    «Отправлено 0 — проверь флуд-лимит» посылало искать бан там, где его нет: чаще
    всего слать просто некому, потому что база не пробита по Telegram. Показываем
    разбор, чтобы решение («жди пробива» / «сними галочку» / «залей ники») было
    видно сразу, без похода в SQL."""
    tag = (camp.get("audience_tag") or "").strip()
    where = "COALESCE(is_test,0)=0 AND (outreach_campaign_id IS NULL OR outreach_campaign_id=?)"
    params: list = [cid]
    if tag:
        where += " AND tags LIKE ?"
        params.append(f"%{tag}%")
    with database.get_conn() as conn:
        def n(extra: str = "") -> int:
            return conn.execute(f"SELECT COUNT(*) c FROM contacts WHERE {where}{extra}",
                                params).fetchone()["c"]
        total = n()
        fresh = n(" AND status='new'")
        no_tg = n(" AND status='new' AND has_tg='no'")
        unresolved = n(" AND status='new' AND COALESCE(has_tg,'unknown')<>'no'"
                       f" AND NOT {database.TG_REACHABLE_SQL}"
                       " AND phone IS NOT NULL AND phone<>''")
        # «☐ снять все» в окне «Кто в рассылке» кладёт в паузу СРАЗУ ВСЮ текущую
        # очередь этой кампании — 07-08.08.2026 так отключили все 44 живых лида
        # разом, и заход неделю находил «слать некому», а причина не была в базе.
        paused = conn.execute(
            "SELECT COUNT(*) c FROM campaign_paused_contacts WHERE campaign_id=?", (cid,)
        ).fetchone()["c"]
        mismatch = n(" AND status='new' AND name_match='mismatch'")
    ready = len(_audience(cid, camp.get("audience_tag"), camp.get("channel"), 100000))
    out = (f"Аудитория по тегу «{tag or '—'}»: всего {total}, ещё не писали {fresh}. "
           f"Из них готовы к отправке {ready}, ждут пробива номера {unresolved}, "
           f"проверены и в Telegram отсутствуют {no_tg}.")
    if paused:
        out += f" Снято вручную (окно «Кто в рассылке»): {paused}."
    if mismatch:
        out += (f" Отложено «не тот человек за ником»: {mismatch} — поправь ник в карточке, "
                f"и контакт вернётся в очередь.")
    if not ready and paused:
        out += " Похоже, вся готовая аудитория как раз в этих снятых — верни их галочкой там."
    elif not ready and unresolved:
        out += (" Пробив идёт дозированно (25 номеров на аккаунт в сутки) — он их догонит. "
                "Быстрее: залей @ники или сними «слать только пробитым» в настройках кампании.")
    return out


def _spin(text: str) -> str:
    """Спинтакс-рандомизация: {вариант1|вариант2|…} → случайный вариант на каждую отправку.
    {name}/{agency} не трогаем — там нет «|»."""
    import re
    # без .strip() — значащие пробелы в вариантах (напр. «{слушайте, |}») сохраняем
    return re.sub(r"\{([^{}|]*\|[^{}]*)\}",
                  lambda m: random.choice(m.group(1).split("|")), text)


def _humanize(line: str) -> str:
    """Лёгкая «человечность» строки (антибан, не палить ИИ):
    у коротких реплик в личке люди не ставят точку в конце — иногда убираем её.
    Вопрос/восклицание/смайл не трогаем. Текст не корёжим (опечатки в B2B вредят)."""
    s = line.strip()
    if len(s) <= 90 and s.endswith(".") and not s.endswith("..") and random.random() < 0.7:
        s = s[:-1].rstrip()
    return s


def _time_greeting() -> str:
    """{greeting}/{приветствие}: «добрый день» в 20:30 читается ботом — время суток
    берём по MEETING_TZ (тот же часовой пояс, что и у встреч/созвонов)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    hour = datetime.now(ZoneInfo(config.MEETING_TZ)).hour
    if 5 <= hour < 12:
        return "доброе утро"
    if 12 <= hour < 18:
        return "добрый день"
    if 18 <= hour < 23:
        return "добрый вечер"
    return "доброй ночи"


def _parts(template: str | None, name: str, agency: str = "", decision: str = "",
           sender: str = "", spec: str = "", strict: bool = True,
           invite: str = "") -> list[str]:
    """Шаблон → список сообщений. Каждая непустая строка — отдельное сообщение.
    {name}/{имя} — обращение (ФИО директора, если известно), {agency}/{агентство} —
    название агентства, {decision} — «с Романом Анатольевичем» (если ФИО известно)
    либо «с тем, кто у вас отвечает за развитие бизнеса» (мягкий обход секретаря,
    без давления на первого встречного, если ЛПР ещё не выявлен).
    {sender}/{от_кого} — имя ТОГО АККАУНТА, с которого реально уходит сообщение:
    команда кампании ротирует несколько аккаунтов, и зашитое в текст «меня зовут
    Александр» с аккаунта «Наталья Соколова» палит связку с первой же строки.
    {greeting}/{приветствие} — «добрый день/вечер/утро» по факту времени отправки,
    а не зашитое статично в шаблоне (иначе «добрый день» уходит и в 20:30).
    {ссылка}/{invite}/{приглашение} — личная пригласительная ссылка ТОГО аккаунта,
    который пишет, в сообщество «Прогрессивные» (channels/invite_links): по ней видно,
    кто из аккаунтов приводит людей. Не передали — общая публичная ссылка.
    {спец}/{деятельность}/{specialization} — ЧЕМ человек занимается (из карточки).
    Ради строки «вы тоже занимаетесь {спец}?» — это и есть заход «мы коллеги».
    Если в карточке пусто, вся строка с этим плейсхолдером ВЫПАДАЕТ целиком:
    «Вы также занимаетесь ?» выдало бы робота на первой же секунде.
    {a|b|c} — синонимизация (случайный вариант на каждый контакт, антибан).
    Плюс лёгкая человечность (см. _humanize).

    strict=True (по умолчанию) — перед рендером проверяем, что в поле лежит текст,
    а не промпт (opener_lint), и при грубых признаках промпта кидаем
    OpenerIsPromptError. Так «# Формат вывода первого сообщения» не уйдёт людям ни
    из рассылки, ни из прогрева, ни из WA-моста. strict=False — только рендер
    (предпросмотр и проверка «шаблон вообще не пустой»)."""
    if strict:
        problems = opener_lint.lint(template)
        if opener_lint.severe(problems):
            raise OpenerIsPromptError(opener_lint.blocking_message(problems))
    import re
    ag = agency or name or ""
    greet = _time_greeting()
    sp = (spec or "").strip()
    values = {"name": name or "", "имя": name or "", "agency": ag, "агентство": ag,
              "decision": decision or "", "sender": sender or "", "от_кого": sender or "",
              "greeting": greet, "приветствие": greet,
              "спец": sp, "деятельность": sp, "specialization": sp, "специализация": sp}
    from channels.invite_links import PUBLIC_LINK
    inv = invite or PUBLIC_LINK
    values.update({"ссылка": inv, "invite": inv, "приглашение": inv})
    # Плейсхолдеры, без которых строка теряет смысл: пустая специализация превращает
    # «вы тоже занимаетесь {спец}?» в «вы тоже занимаетесь?» — вопрос ни о чём.
    # Такую строку не чиним, а выбрасываем: у половины базы поле не заполнено.
    optional = ("спец", "деятельность", "specialization", "специализация")
    text = _spin(template or "")
    out: list[str] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        used = [v.lower() for v in re.findall(r"\{\s*([^{}|]+?)\s*\}", line)]
        if any(u in optional for u in used) and not sp:
            continue                      # нечем персонализировать — строку не шлём
        # Регистр и пробелы внутри скобок оператору не видны: «{ИМЯ}», «{Name}»,
        # «{ name }» раньше молча уезжали получателю фигурными скобками.
        rendered = re.sub(r"\{\s*([^{}|]+?)\s*\}",
                          lambda m: values.get(m.group(1).lower(), m.group(0)), line)
        if rendered.strip():
            out.append(_humanize(rendered))
    return out


def _spec_of(row) -> str:
    """Чем человек занимается — для {спец} в первом сообщении.

    Берём первое заполненное из specialization (импорт/парсер), niche и offer
    (AI-обогащение). Обрезаем до короткой фразы: в карточке бывает абзац, а в
    строке «вы тоже занимаетесь …?» нужен предмет разговора, а не биография."""
    for key in ("specialization", "niche", "offer"):
        try:
            v = (row[key] or "").strip()
        except (KeyError, IndexError):
            continue
        if not v:
            continue
        v = v.split("\n")[0].strip(" .;,")
        # «Бизнес-тренер: продажи и переговоры для B2B» → «продажи и переговоры для B2B».
        # Берём часть ПОСЛЕ двоеточия: до него стоит должность («коуч», «эксперт»),
        # а разговор нужно вести о ПРЕДМЕТЕ — «вы тоже по продажам работаете?»
        for sep in (":", " — ", " – "):
            if sep in v:
                tail = v.split(sep, 1)[1].strip()
                if len(tail) >= 8:            # не обрезаем до огрызка вроде «B2B»
                    v = tail
                break
        # Абзац в карточке не годится для реплики — оставляем первую мысль.
        if len(v) > 60:
            for sep in (",", ";", " и "):
                if sep in v[:60]:
                    v = v[:60].rsplit(sep, 1)[0].strip()
                    break
        return v[:70].strip(" .;,")
    return ""


def _sender_name(acc: dict | None) -> str:
    """Имя для {sender}: полное «Имя Фамилия», как аккаунт представляется в переписке
    (tg_name), иначе метка. tg_name берём с фамилией, если она есть — формальное представление в
    первом сообщении («Меня зовут Василий Аксёнов») звучит увереннее, чем голое имя.

    label — ВНУТРЕННИЙ ярлык вида «Василий928» (имя + последние цифры номера, см.
    ru_names.make_label) — цифры там нужны нам для узнавания в таблице, но в текст
    получателю они уходить не должны («Меня зовут Василий928» — живой человек так не
    представляется, выдаёт автоматику с полпинка). Цифры срезаем и с tg_name: имя в профиле штатно «Василий3323». Если tg_name не заполнен (типичный
    случай для «родных» личных номеров — упаковку личности сама автоматика на них не
    гоняет), отрезаем цифровой хвост от label и отдаём только то, что осталось (обычно
    голое имя — фамилии там взяться неоткуда)."""
    if not acc:
        return ""
    import re
    raw = (acc.get("tg_name") or "").strip() or (acc.get("label") or "").strip()
    return re.sub(r"\s*\d+$", "", raw).strip()


def _greeting(row) -> str:
    """Обращение для {name}: «Имя Отчество» (или «Имя», если отчества нет).

    Разбор — в channels/fio: порядок слов в ФИО у нас РАЗНЫЙ (импорт даёт «Имя
    Отчество Фамилия», обогащение из ЕГРЮЛ — «Фамилия Имя Отчество»), поэтому
    позицию не угадываем, а ищем отчество по суффиксу. Прежнее правило «второе и
    третье слово» на половине базы давало «Викторович Комиссаренко» — обращение,
    которого не бывает у живых людей.

    В поле name может лежать организация («Эталон недвижимость»), поэтому там
    работает мягкий разбор: переписываем строку, только если нашлось отчество."""
    pn = (row["person_name"] or "").strip()
    if pn:
        return fio.address(pn)
    return fio.address_soft(row["name"])


def _decision_phrase(row) -> str:
    """{decision}: если ФИО директора известно — «с Романом Анатольевичем», иначе
    нейтральный обход секретаря — «с тем, кто у вас отвечает за развитие бизнеса».

    Именно творительный падеж: «поговорить с Роман Анатольевич» выдаёт скрипт
    ровно так же, как обращение по отчеству с фамилией."""
    pn = (row["person_name"] or "").strip()
    if pn:
        return f"с {fio.instrumental(pn)}"
    return "с тем, кто у вас отвечает за развитие бизнеса"


def _add_tag(raw: str | None, tag: str) -> str:
    tags = [t.strip() for t in (raw or "").split(",") if t.strip()]
    if tag not in tags:
        tags.append(tag)
    return ",".join(tags)


def _any_live_account() -> dict | None:
    """Любой аккаунт с живой сессией И рабочим прокси, не из команды конкретной
    кампании. Родные и служебные не берём — это работа для расходных.

    ТОЛЬКО для --test. Тест шлёт человеку, который сам его ждёт (свой номер,
    is_test=1) — прогревать доверие тут не нужно, важно проверить сам текст. На
    боевой заход это НЕ распространяется: команда кампании закреплена намеренно
    (антибан, устойчивый почерк одних и тех же отправителей на аудиторию), и
    подставлять туда случайный живой номер нельзя."""
    with database.get_conn() as conn:
        row = conn.execute(
            "SELECT id, label, username, phone, tg_session, proxy, api_id, api_hash, "
            "description, avatar, status, tg_name, COALESCE(protected,0) AS protected, "
            "daily_limit AS cap FROM accounts "
            "WHERE tg_session IS NOT NULL AND tg_session<>'' "
            "AND session_state='alive' AND status NOT IN ('banned','warming') AND COALESCE(protected,0)=0 "
            "AND COALESCE(acc_role,'')<>'service' "
            "AND proxy IS NOT NULL AND proxy<>'' AND COALESCE(proxy_alive,1)<>0 "
            "ORDER BY id LIMIT 1"
        ).fetchone()
    return dict(row) if row else None


def _account_by_id(acc_id: int) -> dict | None:
    """Конкретный аккаунт-отправитель, выбранный оператором в диалоге теста.
    Отдаём тем же набором полей, что _team/_any_live_account, — дальше по коду
    отправитель обрабатывается единообразно. Статус и прогрев здесь НЕ фильтруем:
    в тест-режиме гейт прогрева и так снят (шлём на свои номера), а выбор оператора
    важнее нашей эвристики — иначе кнопка молча ничего не делает."""
    with database.get_conn() as conn:
        row = conn.execute(
            "SELECT id, label, username, phone, tg_session, proxy, api_id, api_hash, "
            "description, avatar, status, tg_name, COALESCE(protected,0) AS protected, "
            "daily_limit AS cap FROM accounts WHERE id=?", (acc_id,)).fetchone()
    return dict(row) if row else None


def _team_blocked_reason(cid: int) -> str:
    """Почему в команде кампании НЕТ ни одного готового отправителя.

    ЗАЧЕМ. _team() возвращает пустой список сразу по нескольким причинам (автопауза
    после PeerFlood, незакрытый прогрев, FloodWait, нет сессии, бан). Дальше по коду
    пустая команда молча уходила в ветку «основной (.env)», тот стартовал без сессии
    и падал с «EOF when reading a line» — и в пульт приезжала ровно эта строка.
    Оператор видел загадочный EOF вместо «все 13 номеров придержал Telegram до 19-20
    числа». Здесь собираем настоящую причину по каждому аккаунту команды.
    """
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT a.id, a.label, a.username, a.phone, a.status, "
            "a.spam_pause_until, a.flood_wait_until, a.tg_session, "
            "COALESCE(a.session_alive,1) AS session_alive, "
            f"CASE WHEN a.frozen_at >= datetime('now','-{FROZEN_RETRY_DAYS} day') "
            "     THEN a.frozen_at END AS frozen_at, "
            "COALESCE(a.acc_role,'') AS acc_role, "
            "COALESCE(a.spam_flood_count,0) AS spam_flood_count, "
            "COALESCE(a.spam_status,'') AS spam_status, "
            "CAST(julianday('now') - julianday(COALESCE(a.bought_at, a.created_at)) "
            "     AS INTEGER) AS days_alive "
            "FROM accounts a JOIN campaign_accounts ca ON ca.account_id = a.id "
            "WHERE ca.campaign_id = ? ORDER BY a.id", (cid,)).fetchall()
    if not rows:
        return ("в команде кампании нет ни одного аккаунта — добавь отправителей "
                "в «Кто в рассылке»")
    paused, warming, flood, no_sess, banned, service = [], [], [], [], [], []
    spamblock: list[str] = []  # @SpamBot: бессрочное ограничение, первым писать нельзя
    young: list[str] = []      # моложе MIN_COMBAT_AGE_DAYS — дозревают в прогреве
    dead, frozen = [], []
    for r in rows:
        who = r["label"] or r["username"] or r["phone"] or f"#{r['id']}"
        if r["status"] == "banned":
            banned.append(who)
        elif r["frozen_at"]:
            frozen.append(f"{who} — с {str(r['frozen_at'])[:16]}")
        elif not r["session_alive"]:
            dead.append(who)
        elif r["acc_role"] == "service":
            service.append(who)
        elif r["spam_status"] == "limited":
            spamblock.append(who)
        elif r["status"] == "warming":
            warming.append(who)
        elif (r["days_alive"] is not None
              and int(r["days_alive"]) < MIN_COMBAT_AGE_DAYS):
            young.append(f"{who} — {int(r['days_alive'])} дн.")
        elif (r["spam_pause_until"] or "") > _now_sql():
            paused.append(f"{who} — до {str(r['spam_pause_until'])[:16]} "
                          f"(PeerFlood {r['spam_flood_count']}-й раз)")
        elif (r["flood_wait_until"] or "") > _now_sql():
            flood.append(f"{who} — до {str(r['flood_wait_until'])[:16]}")
        elif not (r["tg_session"] or "").strip():
            no_sess.append(who)
    parts = []
    if paused:
        parts.append("НА АВТОПАУЗЕ ПОСЛЕ PeerFlood (Telegram придержал номера за холодные "
                     "ЛС незнакомцам), снимется само:\n  • " + "\n  • ".join(paused))
    if flood:
        parts.append("FloodWait от Telegram:\n  • " + "\n  • ".join(flood))
    if warming:
        parts.append("ещё в прогреве (холодную с них не шлём): " + ", ".join(warming))
    if young:
        parts.append(f"моложе {MIN_COMBAT_AGE_DAYS} дн. — в холодную не пускаем, "
                     f"Telegram отбивает их на первом же контакте: "
                     + ", ".join(young))
    if no_sess:
        parts.append("без TG-сессии (нужен вход в «Аккаунтах»): " + ", ".join(no_sess))
    if banned:
        parts.append("забанены: " + ", ".join(banned))
    if frozen:
        parts.append(f"заморожены Telegram (незнакомцам писать не дают; повторная проба "
                     f"через {FROZEN_RETRY_DAYS} дн.): " + ", ".join(frozen))
    if dead:
        parts.append("сессия сожжена (поднять запаску или войти заново): " + ", ".join(dead))
    if service:
        parts.append("служебные, в холодную рассылку не идут: " + ", ".join(service))
    if spamblock:
        parts.append("СПАМБЛОК (@SpamBot: писать первым незнакомым запрещено; годятся "
                     "только под ответы, чаты и комментарии): " + ", ".join(spamblock))
    head = (f"ни один из {len(rows)} аккаунтов команды сейчас не может слать холодную.")
    if not parts:
        return head
    return head + "\n\n" + "\n\n".join(parts)


def _tme_user_check(username: str) -> bool | None:
    """Есть ли такой ник в Telegram — по публичной странице t.me, без аккаунта.

    У существующего ника на странице есть блок tgme_page_title (имя), у свободного —
    только заглушка «Contact @ник». None — t.me не ответила, вердикта нет."""
    import re
    import urllib.request
    u = (username or "").strip().lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_]{4,32}", u):
        return False
    req = urllib.request.Request(f"https://t.me/{u}", headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            html = resp.read(200_000).decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001 — сеть/таймаут: не знаем, значит не хороним
        return None
    return "tgme_page_title" in html


async def _tme_user_exists(username: str) -> bool | None:
    return await asyncio.to_thread(_tme_user_check, username)


async def _send_opener_voice(camp, contact_id: int, client, entity, test: bool):
    """Голосовое первым касанием (campaigns.opener_voice_id). Возвращает
    (tg_msg_id, строка для книжки) или None — нет заготовки, файла или ошибка."""
    from channels import voice_notes
    try:
        vid = int(camp["opener_voice_id"] or 0)
    except (KeyError, IndexError, TypeError, ValueError):
        vid = 0
    if not vid:
        return None
    try:
        with database.get_conn() as conn:
            vn = conn.execute("SELECT * FROM campaign_voices WHERE id=? AND campaign_id=? "
                              "AND COALESCE(enabled,1)=1", (vid, camp["id"])).fetchone()
        path = voice_notes.path_of(vn["file"]) if vn else None
        if path is None:
            print(f"[opener voice] заготовка #{vid} без файла — шлю только текст")
            return None
        await asyncio.sleep(random.uniform(2, 5) if test else random.uniform(6, 15))
        mid = await voice_notes.send_voice(client, entity, path, int(vn["duration"] or 0))
        with database.get_conn() as conn:
            voice_notes.mark_sent(conn, contact_id, vid)
        said = (vn["transcript"] or "").strip()
        title = vn["name"] or vn["file"]
        return mid, f"[голосовое «{title}»" + (f": {said}]" if said else "]")
    except Exception as e:  # noqa: BLE001
        print(f"[opener voice error] contact {contact_id}: {e}")
        return None


def _now_sql() -> str:
    """Текущее UTC-время в том же формате, что datetime('now') в SQLite."""
    import datetime as _d
    return _d.datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")


def _team(cid: int) -> list[dict]:
    """Аккаунты кампании с ЖИВОЙ сессией (для мультиаккаунт-рассылки).
    Берём из campaign_accounts, исключаем забаненных и без сессии. Лимит на аккаунт —
    из campaign_accounts.daily_limit (если задан), иначе из accounts.daily_limit."""
    with database.get_conn() as conn:
        rows = conn.execute(
            "SELECT a.id, a.label, a.username, a.phone, a.tg_session, a.proxy, "
            "a.api_id, a.api_hash, a.description, a.avatar, a.status, a.tg_name, "
            "COALESCE(a.protected,0) AS protected, "
            "COALESCE(ca.daily_limit, a.daily_limit) AS cap, "
            # Номер на «тихом заходе» (см. quiet_opener_template в database.py).
            "CASE WHEN ca.quiet_until > datetime('now') THEN 1 ELSE 0 END AS quiet, "
            # Возраст номера нужен, чтобы срезать дневную норму молодым (см. _age_cap).
            "CAST(julianday('now') - julianday(COALESCE(a.bought_at, a.created_at)) "
            "     AS INTEGER) AS days_alive, "
            # Пауза после PeerFlood закончилась меньше суток назад — номер «на
            # восстановлении», шлёт половину нормы (см. RECOVERY_HOURS).
            "CASE WHEN a.spam_pause_until > datetime('now', ?) THEN 1 ELSE 0 END "
            "     AS recovering, "
            # Сколько раз номер ловил PeerFlood — с FLOOD_TRICKLE_AT он шлёт по одному.
            "COALESCE(a.spam_flood_count,0) AS floods "
            "FROM accounts a JOIN campaign_accounts ca ON ca.account_id = a.id "
            "WHERE ca.campaign_id = ? AND a.status <> 'banned' "
            # Аккаунт на прогреве ещё не готов к холодным ЛС незнакомцам — ловит PeerFlood
            # и вместо прогрева сгорает (см. инцидент 29.08 с Василий317). В команду его
            # можно занести заранее, но реально слать он начнёт только когда прогреется.
            "AND a.status <> 'warming' "
            # Автопауза после PeerFlood (см. spam_pause_until ниже) — не берём отправителя
            # в этот заход вообще, не тратя время на подключение заведомо приторможенного
            # Telegram'ом номера. Снимается сама по дате, руками ничего чинить не нужно.
            "AND (a.spam_pause_until IS NULL OR a.spam_pause_until < datetime('now')) "
            # FloodWait от Telegram с точной датой снятия: до неё отправка с номера
            # физически запрещена — ломиться туда значит копить отказы на аккаунте.
            "AND (a.flood_wait_until IS NULL OR a.flood_wait_until < datetime('now')) "
            "AND a.tg_session IS NOT NULL AND a.tg_session <> '' "
            # Сожжённый ключ подключать бессмысленно: 30.09.2026 каждый заход 9407 заново
            # ломился в мёртвые 5353/5459. Поднимут запаску — session_alive станет 1.
            "AND COALESCE(a.session_alive,1) <> 0 "
            f"AND (a.frozen_at IS NULL OR a.frozen_at < datetime('now','-{FROZEN_RETRY_DAYS} day')) "
            # Служебный аккаунт (уведомления/отчёты/пробив) в холодную рассылку не идёт,
            # даже если его по ошибке добавили в команду кампании: сгорит отправитель
            # уведомлений — и владелец перестанет узнавать о встречах (так 24.08 был
            # пропущен живой созвон). Родной (own) сюда и так не попадал по protected.
            "AND COALESCE(a.acc_role,'') <> 'service' "
            # Спамблок от @SpamBot: первое ЛС незнакомому Telegram не доставит, а
            # каждая попытка копит отказы на номере. 13.10.2026 так приехали 11 из
            # 15 купленных «без спамблока». В чатах и комментариях они работают.
            "AND COALESCE(a.spam_status,'') <> 'limited' "
            # Тихие номера — первыми в очереди. Заход берёт первого с остатком нормы
            # (_pick, rr=0), и 25.09.2026 каждый заход уходил на старый номер, у
            # которого только что истекла пауза: он тут же снова ловил PeerFlood,
            # отправлено 0, а стук до очереди не доходил. Норма у всех своя, так что
            # старые пойдут следом, когда тихие её выберут.
            "ORDER BY quiet DESC, a.id",
            (f"-{RECOVERY_HOURS} hours", cid),
        ).fetchall()
    return [dict(r) for r in rows]


# Потолок холодных ЛС в сутки по возрасту номера. Telegram смотрит на аккаунт не
# «сколько ему выставил оператор», а «сколько незнакомцев он пишет, и давно ли он
# вообще существует». Молодой номер с 15 холодными в день — это почерк, за который
# прилетает PeerFlood: 17.09 по кампании 9407 (ГГКрым) так встали ВСЕ 13 боевых
# номеров возрастом 8-23 дня, у семи из них лимит в кампании даже не был задан и
# брался accounts.daily_limit = 15. Кампания встала на двое суток.
# Ступени намеренно консервативные: недельный номер — 2 ЛС, месячный — выходит на
# операторский лимит. Это ПОТОЛОК, а не цель: заданный лимит ниже — он и работает.
AGE_CAP_STEPS = ((7, 2), (14, 4), (21, 6), (30, 10))

# МЛАДШЕ ЭТОГО ВОЗРАСТА В ХОЛОДНУЮ РАССЫЛКУ НЕ ПУСКАЕМ ВООБЩЕ.
#
# Ступени выше дают молодому номеру маленький, но НЕНУЛЕВОЙ лимит — и он всё равно
# идёт в бой, просто с квотой 2-4. Практика 18-19.09 по кампании 9407 показала, что
# для 8-9-дневных номеров это фикция: Telegram отбивает их PeerFlood'ом на ПЕРВОМ
# же контакте, шесть таких номеров за сутки не отправили ни одного письма, зато
# накопили десятки отказов — каждый заход планировщика заново.
#
# Отказ на молодом номере ничего не даёт и портит сам номер, поэтому до 14 дней его
# место в прогреве, а не в рассылке. Взрослые (14+) работают как работали.
# 23.09.2026 порог снижен 14 -> 13 по решению владельца: шесть номеров команды
# 9407 закончили прогрев (14/14 ступеней), сессии живы, прокси рабочие, старые
# паузы истекли 19.09 — ждать ровно сутки ради формальной цифры смысла нет.
# Ниже 13 не опускать: та самая практика 18-19.09 с 8-9-дневными номерами.
MIN_COMBAT_AGE_DAYS = 13

# БОНУС ЗА ЧИСТЫЙ ДЕНЬ. 24.09.2026 владелец поставил команде 9407 норму 1 ЛС в
# сутки на номер и тест на 30 дней: если номер свою норму отправил и PeerFlood
# сегодня не словил — пусть допишет ещё одному контакту. Бонус выдаётся не сразу
# следом за первым письмом, а через BONUS_GAP_HOURS, чтобы два холодных ЛС подряд
# не выглядели очередью. Общий дневной объём кампании бонус не превышает.
CLEAN_DAY_BONUS = 1
BONUS_GAP_HOURS = 3

# ПЛАВНЫЙ ВОЗВРАТ ПОСЛЕ PeerFlood. Пауза снялась — это не значит, что Telegram
# забыл: вернуть номер сразу на полную норму значит снова писать тем же темпом,
# за который его и придержали. Первые RECOVERY_HOURS после снятия паузы номер
# шлёт половину нормы (но не меньше одного) и без бонуса за чистый день.
RECOVERY_HOURS = 24

# НОМЕР С ПОВТОРНЫМИ PeerFlood ОСТАЁТСЯ В КОМАНДЕ, НО ШЛЁТ ПО ОДНОМУ.
#
# Раньше третий флуд выводил номер из команд всех кампаний. 12-13.10.2026 по 9407
# так выпали все 32 взрослых номера, и кампания с планом 40 в день встала на ноль.
# Решение владельца 14.10: номер не выкидываем, а держим на одной попытке в сутки
# с суточной передышкой после каждого отказа. Неудачная попытка письма не доставляет,
# а одно холодное ЛС в день — не тот почерк, за который Telegram банит.
FLOOD_TRICKLE_AT = 3
FLOOD_TRICKLE_PAUSE_HOURS = 24


# --- ЧЕЛОВЕЧЕСКИЙ РИТМ (решение владельца 23.12.2026) ---------------------------
# Ровное «1 в день» у десятков номеров сразу — машинный почерк. Включается на
# кампании флагом human_rhythm. Без хранения состояния: по (номер, неделя) хеш
# выбирает узор из набора и сдвиг, поэтому узор у каждого номера свой и раз в
# 7 дней меняется. 1 = слать сегодня (одно новое касание), 0 = пауза.
#   A. Чистые номера (PeerFlood не было): почти каждый день, иногда день отдыха.
#   B. Номера с историей PeerFlood: растущие паузы 1/2/2/3 дня (в разном порядке).
RHYTHM_EPOCH_DAYS = 7
_RHYTHM_BASE = datetime(2026, 1, 5).date()   # понедельник — точка отсчёта недель
_RHYTHM_A = (
    (1,), (1,), (1,),                        # каждый день — самый частый
    (1, 1, 0), (1, 1, 0),                    # два дня подряд, день отдыха
    (1, 0),                                  # через день
    (1, 1, 1, 0, 1, 1, 0),
)
def _gaps_mask(gaps) -> tuple[int, ...]:
    out: list[int] = []
    for g in gaps:
        out += [1] + [0] * g
    return tuple(out)
_RHYTHM_B = (
    _gaps_mask((1, 2, 2, 3)),                # пример владельца: 1,2,2,3
    _gaps_mask((2, 1, 3, 2)),
    _gaps_mask((2, 2, 1, 3)),
    _gaps_mask((3, 1, 2, 2)),
    _gaps_mask((1, 3, 2, 2)),
)


def _rhythm_today(account_id: int, floods: int, today=None) -> tuple[bool, str]:
    """Можно ли номеру слать сегодня: (да/нет, пояснение для лога)."""
    import hashlib
    d = today or datetime.utcnow().date()
    day = (d - _RHYTHM_BASE).days
    epoch = day // RHYTHM_EPOCH_DAYS
    h = hashlib.sha256(f"{int(account_id)}:{epoch}".encode()).digest()
    pats = _RHYTHM_B if int(floods or 0) >= 1 else _RHYTHM_A
    pat = pats[h[0] % len(pats)]
    phase = int.from_bytes(h[1:3], "big") % len(pat)
    on = bool(pat[(day + phase) % len(pat)])
    name = "".join("●" if x else "·" for x in pat)
    return on, f"узор недели {epoch}: {name}"


RHYTHM_DOUBLE_PCT = 40   # доля рабочих дней, когда чистый номер шлёт 2 вместо 1


def _rhythm_load(account_id: int, floods: int, today=None) -> int:
    """Сколько новых касаний в рабочий день: 1 или 2 (решение владельца 25.12.2026).
    Хеш (номер, дата) — без хранения состояния, переживает рестарт, у каждого номера
    свой хаотичный порядок. Номера с историей PeerFlood — всегда 1."""
    import hashlib
    if int(floods or 0) >= 1:
        return 1
    d = today or datetime.utcnow().date()
    h = hashlib.sha256(f"load:{int(account_id)}:{d.isoformat()}".encode()).digest()
    return 2 if (h[0] % 100) < RHYTHM_DOUBLE_PCT else 1


def _age_cap(days_alive, cap: int) -> tuple[int, str | None]:
    """(разрешённая норма, пояснение-если-срезали) для номера возрастом days_alive."""
    try:
        d = int(days_alive)
    except (TypeError, ValueError):
        return cap, None          # возраст неизвестен — не гадаем, оставляем как есть
    for days, allowed in AGE_CAP_STEPS:
        if d < days:
            if allowed < cap:
                return allowed, (f"номеру {d} дн. — холодных не больше {allowed}/сут "
                                 f"(вместо {cap}), иначе PeerFlood")
            return cap, None
    return cap, None


def _pick(live: list[dict], rr: int) -> dict | None:
    """Следующий отправитель в ротации среди тех, у кого осталась квота."""
    avail = [s for s in live if s["remaining"] > 0]
    if not avail:
        return None
    return avail[rr % len(avail)]


def _pick_for(row, live: list[dict], rr: int) -> dict | None:
    """Отправитель для контакта: закреплённый номер (contacts.outreach_account_id),
    если он в заходе и норма не выбрана, иначе None — контакт ждёт свой номер.
    Незакреплённый — по кругу, как раньше (_pick)."""
    pinned = row["outreach_account_id"] if "outreach_account_id" in row.keys() else None
    if not pinned:
        return _pick(live, rr)
    for s in live:
        if s["id"] is not None and int(s["id"]) == int(pinned) and s["remaining"] > 0:
            return s
    return None


def _human_conn_error(e: Exception) -> str:
    """Ошибка подключения Telethon → фраза, по которой понятно, что чинить.
    Сырое «The authorization key (session file) was used under two different IP
    addresses simultaneously...» в колокольчике не читается, а действие за ним
    всегда одно и то же — повторный вход."""
    t = str(e)
    low = t.lower()
    if "two different ip" in low or "authkeyduplicated" in low:
        return ("сессия сожжена — ключ засветился с двух IP сразу. Нужен повторный "
                "вход, прокси менять не надо")
    if "not authorized" in low or "не авторизован" in low:
        return "сессия разлогинена — нужен повторный вход"
    if "нет своего прокси" in low:
        return "нет своего прокси (общий IP жжёт сессию) — раздай прокси в «Аккаунтах»"
    if "timeout" in low or "таймаут" in low:
        return "таймаут — прокси не отвечает (сессия при этом может быть жива)"
    if "banned" in low or "deactivated" in low:
        return "аккаунт заблокирован Telegram"
    return t[:200]


# ───────────────────────────── WhatsApp ─────────────────────────────
#
# Потолок холодных первых сообщений в сутки с одного WA-номера на время теста
# канала. WhatsApp банит номер за жалобы «спам» от незнакомцев, и бан там —
# навсегда, без паузы, как у PeerFlood. Поднимать — только по итогам теста,
# когда будет видно, как номер переносит холодные.
WA_MAX_DAILY = 5
WA_OPENER_PARTS = 2        # первое + второе сообщение; третьего «через сутки» в WA пока нет


def _wa_team(cid: int, camp: dict, test: bool, test_account: int | None) -> list[dict]:
    """WA-отправители кампании: номера из команды (или campaigns.account_id).
    Родной (protected) номер холодную не шлёт — только тест на свои номера, если
    владелец явно не разрешил ему WhatsApp (accounts.wa_cold_ok=1).
    Служебный (acc_role='service') — шлёт: его запрет в Telegram защищает канал
    уведомлений владельцу, а бан номера в WhatsApp Telegram-аккаунт не задевает."""
    sel = ("SELECT a.id, a.label, a.phone, a.tg_name, a.status, a.wa_authed, "
           "COALESCE(a.protected,0) protected, COALESCE(a.acc_role,'') acc_role, "
           "COALESCE(a.wa_cold_ok,0) wa_cold_ok, "
           "COALESCE(ca.daily_limit, a.daily_limit) cap "
           "FROM accounts a LEFT JOIN campaign_accounts ca "
           "ON ca.account_id=a.id AND ca.campaign_id=? ")
    with database.get_conn() as conn:
        if test and test_account:
            rows = conn.execute(sel + "WHERE a.id=?", (cid, test_account)).fetchall()
        else:
            rows = conn.execute(
                sel + "WHERE a.id IN (SELECT account_id FROM campaign_accounts WHERE campaign_id=?) "
                "OR a.id=? ORDER BY a.id", (cid, cid, camp.get("account_id") or -1)).fetchall()
    out = []
    for r in rows:
        r = dict(r)
        if r["status"] == "banned":
            continue
        if not test and r["protected"] and not r["wa_cold_ok"]:
            continue
        out.append(r)
    return out


def queue_whatsapp(cid: int, camp: dict, limit: int, test: bool = False,
                   test_account: int | None = None, test_contacts: list[int] | None = None,
                   tg_too: bool = False) -> int:
    """Поставить первые сообщения кампании в очередь WhatsApp (wa_outbox).

    Доставляет Node-процесс номера (whatsapp/index.js) — он держит единственный
    сокет, второй параллельный коннект WhatsApp рвёт кодом 440. Здесь только решение
    «кому и с какого номера»: рабочие часы и воскресенье уже проверил run(), тут —
    дневные лимиты кампании и номеров, тест-режим и сегмент. Возвращает сколько."""
    tmpl = camp.get("message_template") or ""
    if opener_lint.severe(opener_lint.lint(tmpl)) or not _parts(tmpl, "", strict=False):
        print("[WA] шаблон первого сообщения пуст или похож на промпт — в очередь не ставлю")
        return 0
    team = _wa_team(cid, camp, test, test_account)
    authed = [a for a in team if a["wa_authed"] == "yes"]
    if not authed:
        why = ("в команде кампании нет номера с привязанным WhatsApp — привяжи его в "
               "«Аккаунтах» кнопкой WA (код привязки)")
        if not test:
            why += ". Родные номера холодную по WhatsApp не шлют — только тест"
        print(f"[WA] {why}")
        with database.get_conn() as conn:
            database.add_event(conn, "campaign_wa", f"⚠️ «{camp['name']}»: WhatsApp слать не с кого",
                               why, level="warn", campaign_id=cid)
        return 0

    # Сколько ещё можно сегодня — кампании целиком и каждому номеру. Строки в очереди
    # считаем как уже отправленные, иначе два захода подряд поставят вдвое больше.
    with database.get_conn() as conn:
        camp_left = limit
        day_cap = int(camp.get("daily_limit") or 0)
        if day_cap > 0 and not test:
            used = conn.execute(
                "SELECT (SELECT COUNT(*) FROM campaign_contacts WHERE campaign_id=? "
                "        AND date(sent_at)=date('now')) + "
                "       (SELECT COUNT(*) FROM wa_outbox WHERE campaign_id=? AND is_test=0 "
                "        AND status IN ('pending','sending')) n", (cid, cid)).fetchone()["n"]
            camp_left = min(camp_left, day_cap - used)
        senders = []
        for a in authed:
            if test:
                left = limit
            else:
                cap = min(int(a["cap"] or WA_MAX_DAILY), WA_MAX_DAILY)
                used = conn.execute(
                    "SELECT COUNT(*) n FROM wa_outbox WHERE account_id=? AND is_test=0 "
                    "AND (status IN ('pending','sending') OR date(sent_at)=date('now'))",
                    (a["id"],)).fetchone()["n"]
                left = cap - used
            if left > 0:
                senders.append({**a, "left": left})
    if camp_left <= 0 or not senders:
        print("[WA] дневной объём выбран (кампании или номеров) — продолжу завтра")
        return 0

    where = ("c.status='new' AND c.deleted_at IS NULL AND c.phone IS NOT NULL AND c.phone<>'' "
             "AND COALESCE(c.has_wa,'unknown') IN ('yes','unknown') "
             "AND c.id NOT IN (SELECT contact_id FROM campaign_paused_contacts WHERE campaign_id=?) "
             "AND c.id NOT IN (SELECT contact_id FROM wa_outbox WHERE status IN ('pending','sending'))")
    params: list = [cid]
    if not test:
        where += " AND (c.outreach_campaign_id IS NULL OR c.outreach_campaign_id=?)"
        params.append(cid)
        # Закреплённый за Telegram человек ждёт Telegram, а закреплённый за WhatsApp
        # идёт сюда, даже если в Telegram он тоже есть.
        where += " AND COALESCE(c.outreach_channel,'')<>'telegram'"
    if tg_too and not test:
        # остальных достанет Telegram-часть захода
        where += " AND (c.outreach_channel='whatsapp' OR c.has_tg='no')"
    where += " AND COALESCE(c.is_test,0)=" + ("1" if test else "0")
    if test:
        where += " AND (c.test_campaign_id IS NULL OR c.test_campaign_id=?)"
        params.append(cid)
        if test_contacts:
            where += " AND c.id IN ({})".format(",".join("?" * len(test_contacts)))
            params.extend(test_contacts)
    else:
        tag = (camp.get("audience_tag") or "").strip()
        if not tag:
            print("[WA] у кампании нет сегмента (тега) — всю базу не рассылаем")
            return 0
        where += (" AND c.id NOT IN (SELECT contact_id FROM wa_outbox "
                  "WHERE campaign_id=? AND status IN ('sent','no_wa'))")
        where += " AND c.tags LIKE ?"
        params += [cid, f"%{tag}%"]
    with database.get_conn() as conn:
        # С запасом: закреплённые за номером с выбранной нормой пропускаются ниже.
        rows = conn.execute(f"SELECT c.* FROM contacts c WHERE {where} ORDER BY c.id LIMIT ?",
                            (*params, max(camp_left, 0) * 5)).fetchall()
    if not rows:
        print("[WA] " + ("тест: нет своих номеров (is_test=1) с телефоном" if test
                         else "аудитория для WhatsApp пуста"))
        return 0

    queued = 0
    rr = 0
    with database.get_conn() as conn:
        for row in rows:
            if queued >= camp_left:
                break
            avail = [s for s in senders if s["left"] > 0]
            if not avail:
                break
            if not test and not database.outreach_allowed(camp, database.contact_tz(row)):
                continue          # по часам человека сейчас не рабочее время
            pinned = row["outreach_account_id"] if not test else None
            if pinned:
                # Знакомому пишет только его номер; норма выбрана — ждёт завтра.
                s = next((x for x in avail if int(x["id"]) == int(pinned)), None)
                if s is None:
                    continue
            else:
                s = avail[rr % len(avail)]
                rr += 1
            own = own_knock_template(camp)
            if own:
                # Свой стук: в WhatsApp первым уходит только он, дальше ведёт агент.
                parts = _own_knock_parts(
                    own, _greeting(row) if (row["person_name"] or "").strip() else "")
            else:
                parts = _parts(tmpl, _greeting(row), row["agency"] or row["name"],
                               _decision_phrase(row), sender=_sender_name(s),
                               spec=_spec_of(row))[:WA_OPENER_PARTS]
            if not parts:
                continue
            # Контакт закрепляем за кампанией сразу: иначе Telegram-заход другой
            # кампании возьмёт его, пока строка ждёт своей очереди в WhatsApp.
            if not test:
                conn.execute("UPDATE contacts SET outreach_campaign_id=? WHERE id=? "
                             "AND outreach_campaign_id IS NULL", (cid, row["id"]))
            conn.execute("INSERT INTO wa_outbox (campaign_id, contact_id, account_id, phone, "
                         "parts, is_test) VALUES (?,?,?,?,?,?)",
                         (cid, row["id"], s["id"], row["phone"],
                          json.dumps(parts, ensure_ascii=False), 1 if test else 0))
            s["left"] -= 1
            queued += 1
        if queued:
            database.add_event(
                conn, "campaign_wa",
                f"🟢 «{camp['name']}»: {queued} в очередь WhatsApp" + (" (тест)" if test else ""),
                "С номеров: " + ", ".join(s["label"] or f"#{s['id']}" for s in senders)
                + ". Номер шлёт по одному с паузой в несколько минут и только в рабочие "
                  "часы кампании (тест — сразу).",
                level="good", campaign_id=cid)
    print(f"[WA] поставлено в очередь: {queued}")
    return queued


async def run(cid: int, limit: int, test: bool = False,
              test_account: int | None = None,
              test_contacts: list[int] | None = None) -> None:
    camp = _load_campaign(cid)
    if not camp:
        print(f"кампания #{cid} не найдена")
        return
    # Окно открыто хоть в одном поясе людей кампании (у знакомых в Казахстане свои
    # часы, contacts.work_tz) — заход идёт, а каждый человек проверяется по своим.
    with database.get_conn() as conn:
        zones = database.campaign_tzs(conn, camp)
    if not test and not any(database.in_work_hours(camp, z) for z in zones):
        print(f"кампания #{cid} «{camp['name']}»: сейчас вне рабочих часов "
              f"({camp.get('work_hours_start')}–{camp.get('work_hours_end')} "
              f"{camp.get('work_hours_tz') or 'UTC'}) — не шлём, живым людям ночью не пишем")
        with database.get_conn() as conn:
            database.add_event(conn, "info", f"⏰ Кампания «{camp['name']}»: вне рабочих часов",
                               "заход пропущен — попадаешь в окно тишины кампании. "
                               "Запусти снова в рабочие часы, или поправь их в настройках кампании.",
                               level="warn", campaign_id=cid)
        return
    if not test and all(database.is_rest_day(camp, z) for z in zones):
        print(f"кампания #{cid} «{camp['name']}»: воскресенье — первыми не пишем "
              f"(ответы на входящие идут как обычно)")
        return
    chans = _channels(camp["channel"])
    if "whatsapp" in chans:
        # WhatsApp не шлёт отсюда сам: кладём строки в очередь wa_outbox, а доставит
        # Node-процесс номера (он держит единственный сокет). В мультиканале WA берёт
        # только тех, кого Telegram не достанет (has_tg='no'), — дубля не будет.
        queue_whatsapp(cid, camp, limit, test=test, test_account=test_account,
                       test_contacts=test_contacts, tg_too="telegram" in chans)
    if "telegram" not in chans:
        return
    # ДНЕВНОЙ потолок кампании — именно дневной, а не «на заход».
    # Раньше здесь стояло min(limit, daily_limit), то есть daily_limit резал КАЖДЫЙ
    # заход по отдельности: при автозапуске «каждый час по 3» выходило до 45 сообщений
    # в сутки при написанном лимите 3, а вручную кнопку можно было нажать десять раз
    # подряд с тем же результатом. Название обещало одно, поведение давало другое.
    # Теперь вычитаем уже отправленное за сегодня: выбрали объём — заход не идёт.
    # Тест (свои номера) под дневной лимит не попадает: он ничего не рассылает.
    cap = limit
    day_cap = int(camp["daily_limit"] or 0)
    if day_cap > 0 and not test:
        with database.get_conn() as conn:
            sent_today = conn.execute(
                "SELECT COUNT(*) c FROM campaign_contacts WHERE campaign_id=? "
                "AND date(COALESCE(knock_at, sent_at))=date('now')", (cid,)).fetchone()["c"]
        left_today = day_cap - sent_today
        if left_today <= 0:
            print(f"кампания #{cid}: дневной лимит выбран ({sent_today}/{day_cap}) — "
                  f"заход не идёт, продолжу завтра")
            with database.get_conn() as conn:
                database.add_event(
                    conn, "info", f"⏸ Кампания «{camp['name']}»: дневной объём выбран",
                    f"Сегодня уже отправлено {sent_today} из {day_cap}. Следующие "
                    f"контакты уйдут завтра — так задан темп в настройках кампании.",
                    level="info", campaign_id=cid)
            return
        cap = min(cap, left_today)
    # С запасом: закреплённые за номером, у которого норма уже выбрана, в этом заходе
    # пропускаются (см. _pick_for), и без запаса они съели бы весь заход. Стоп по-прежнему
    # по sent >= cap.
    rows = _audience(cid, camp["audience_tag"], camp["channel"], max(cap * 5, 50), test=test,
                     only_contacts=test_contacts if test else None)
    if not rows:
        msg = ("тест: нет тест-контактов (is_test=1) в аудитории" if test
               else "аудитория пуста — некому слать. " + _audience_report(cid, camp))
        print(msg)
        if not test:
            # Молчаливый выход отсюда и выглядел как «рассылка не работает»: кнопка
            # отвечала «запущено», а в ленте не появлялось ничего. Пишем разбор.
            with database.get_conn() as conn:
                database.add_event(
                    conn, "info", f"⚠️ Кампания «{camp['name']}»: слать некому",
                    _audience_report(cid, camp), level="warn", campaign_id=cid)
        if test:
            # Тест запускается кнопкой и работает отдельным процессом: без записи в
            # колокольчик его провал виден только в логе сервера, а в пульте остаётся
            # бодрое «✅ Тест пошёл». Оператор ждёт сообщение в Telegram, а его нет.
            with database.get_conn() as conn:
                database.add_event(
                    conn, "campaign_test", f"⚠️ Тест «{camp['name']}»: слать некому",
                    "тестовые номера есть, но ни один не прошёл в аудиторию кампании. "
                    "Частая причина: тег аудитории кампании не совпадает с тегом контактов.",
                    level="warn", campaign_id=cid)
        return
    if test:
        print(f"[ТЕСТ] шлём только на свои номера (is_test=1): {min(len(rows), cap)} шт.")
    if not _parts(camp["message_template"], "", strict=False):
        print("пустой шаблон сообщения — нечего слать")
        return
    # ГЕЙТ «это промпт, а не письмо». Первое касание не генерит модель: шаблон режется
    # по строкам и каждая строка уходит человеку отдельным сообщением. Если оператор
    # (или копайлот визарда) оставил в поле инструкцию — «# Формат вывода первого
    # сообщения», «ВАЖНО:», «- каждая новая строка = отдельное сообщение» — она уйдёт
    # как 15 сообщений подряд. Ловим ДО подключения аккаунтов, кампанию ставим на
    # паузу и пишем в колокольчик, чтобы не тикало молча.
    problems = opener_lint.lint(camp["message_template"])
    if opener_lint.severe(problems):
        msg = opener_lint.blocking_message(problems)
        print(msg)
        with database.get_conn() as conn:
            conn.execute("UPDATE campaigns SET status='paused' WHERE id=?", (cid,))
            database.add_event(conn, "campaign_blocked",
                               f"🛑 Кампания «{camp['name']}»: в первом сообщении промпт, не текст",
                               msg, level="bad", campaign_id=cid)
        return
    if problems:  # мягкие замечания: слать можно, но оператор должен знать
        print("предупреждения по шаблону:\n" + opener_lint.report(problems))

    # Команда кампании (мультиаккаунт). Если команда не задана/без сессий —
    # откатываемся на основной аккаунт из .env (старое поведение, ничего не ломаем).
    team = _team(cid)
    if not team and not test:
        # БОЕВОЙ заход с пустой командой раньше проваливался в ветку «основной (.env)»:
        # тот аккаунт на сервере без сессии, Telethon просил код со stdin и падал
        # «EOF when reading a line». Кампания 9407 (ГГКрым) так простояла с 17.09: все
        # 13 боевых номеров ушли в автопаузу после PeerFlood, планировщик исправно брал
        # по 3 контакта каждые 15 минут, и каждый заход умирал об EOF. В пульте вместо
        # причины висела строка про EOF, а контакты оставались нетронутыми.
        # Теперь боевой заход с пустой командой останавливается здесь и называет причину.
        why = _team_blocked_reason(cid)
        msg = "отправлять некому: " + why
        print(msg)
        with database.get_conn() as conn:
            database.add_event(
                conn, "info", f"⚠️ Кампания «{camp['name']}»: отправлять некому",
                msg, level="warn", campaign_id=cid)
        return
    if test and test_account:
        # Оператор явно выбрал, С КАКОГО аккаунта идёт тест — команда кампании и
        # ротация тут не при чём: шлём ровно с него. Требования те же, что к любому
        # тестовому отправителю: живая сессия и свой прокси (общий IP жжёт ключ).
        picked = _account_by_id(int(test_account))
        if not picked:
            print(f"[ТЕСТ] аккаунт #{test_account} не найден — тест не запускаю")
            with database.get_conn() as conn:
                database.add_event(
                    conn, "campaign_test", f"⚠️ Тест «{camp['name']}»: отправитель не найден",
                    f"Выбранный для теста аккаунт #{test_account} отсутствует в базе.",
                    level="warn", campaign_id=cid)
            return
        if not (picked.get("tg_session") or "").strip():
            print(f"[ТЕСТ] у аккаунта {picked.get('label') or picked['id']} нет сессии")
            with database.get_conn() as conn:
                database.add_event(
                    conn, "campaign_test", f"⚠️ Тест «{camp['name']}»: отправитель без сессии",
                    f"У аккаунта «{picked.get('label') or picked['id']}» пустая tg_session — "
                    f"войди в него в разделе «Аккаунты» и повтори тест.",
                    level="warn", campaign_id=cid)
            return
        print(f"[ТЕСТ] отправитель задан вручную: {picked.get('label') or picked['id']}")
        team = [picked]
    elif test and not any(a.get("proxy") and a.get("tg_session") for a in team):
        # Вся закреплённая команда сейчас без живого выхода в сеть (частый случай при
        # дефиците прокси в пуле) — тест физически не может уйти. Проверить сам ТЕКСТ
        # важнее, чем строго держаться закреплённых отправителей: берём любой живой
        # аккаунт со своим прокси. На боевой заход это НЕ распространяется — там
        # команда остаётся строгой (см. _any_live_account).
        fallback = _any_live_account()
        if fallback:
            print(f"[ТЕСТ] команда кампании без живого выхода в сеть — беру любой живой: "
                  f"{fallback.get('label') or fallback['id']}")
            team = [fallback]
    # Первый боевой запуск фиксирует размер базы и состав отправителей. Эти значения
    # потом идут в отчёт кампании и не меняются, когда базу/команду редактируют.
    if not test:
        start_ids = [int(a["id"]) for a in team if a.get("id")]
        with database.get_conn() as conn:
            tag = (camp.get("audience_tag") or "").strip()
            base = conn.execute(
                "SELECT COUNT(*) c FROM contacts WHERE deleted_at IS NULL "
                "AND COALESCE(is_test,0)=0 AND tags LIKE ?",
                (f"%{tag}%",),
            ).fetchone()["c"] if tag else 0
            conn.execute(
                "UPDATE campaigns SET initial_audience_count=COALESCE(initial_audience_count, ?), "
                "start_accounts_count=COALESCE(start_accounts_count, ?), "
                "start_account_ids=COALESCE(start_account_ids, ?) WHERE id=?",
                (base, len(start_ids), json.dumps(start_ids), cid),
            )
    senders: list[dict] = []
    if team:
        # Команду не приоритизируем: холодные контакты распределяются строго по
        # кругу в порядке аккаунтов (1 → 2 → … → 1), а не «основному» до его
        # лимита. campaigns.account_id остаётся только legacy-фолбэком для
        # кампаний без команды.
        sent_today_by_account: dict[int, int] = {}
        last_sent_hours_ago: dict[int, float] = {}
        flooded_today: set[int] = set()
        account_ids = [int(a["id"]) for a in team]
        if not test and account_ids:
            marks = ",".join("?" for _ in account_ids)
            with database.get_conn() as conn:
                for row in conn.execute(
                    f"SELECT account_id, COUNT(*) AS n, "
                    f"(julianday('now') - julianday(MAX(COALESCE(knock_at, sent_at)))) * 24 AS ago "
                    f"FROM campaign_contacts "
                    # Стук тихого номера — такое же холодное касание незнакомца и
                    # тратит ту же суточную норму, хотя sent_at у него пустой.
                    f"WHERE account_id IN ({marks}) "
                    f"AND date(COALESCE(knock_at, sent_at))=date('now') "
                    "GROUP BY account_id", account_ids
                ):
                    sent_today_by_account[int(row["account_id"])] = int(row["n"])
                    last_sent_hours_ago[int(row["account_id"])] = float(row["ago"] or 0)
                # PeerFlood за сегодня: событие пишет обработчик отказа ниже, а тихая
                # 8-часовая передышка (номер без единой отправки) видна по самой паузе.
                for row in conn.execute(
                    f"SELECT DISTINCT account_id FROM events WHERE account_id IN ({marks}) "
                    f"AND type='ban' AND title LIKE '%PeerFlood%' AND date(ts)=date('now')",
                    account_ids
                ):
                    flooded_today.add(int(row["account_id"]))
                for row in conn.execute(
                    f"SELECT id FROM accounts WHERE id IN ({marks}) "
                    f"AND spam_pause_until >= date('now')",
                    account_ids
                ):
                    flooded_today.add(int(row["id"]))
        for acc in team:
            label = acc["label"] or acc["username"] or acc["phone"] or f"#{acc['id']}"
            try:
                client = build_client(StringSession(acc["tg_session"]), acc["proxy"],
                                      acc.get("api_id"), acc.get("api_hash"))
            except Exception as e:  # noqa: BLE001
                # Чаще всего это «нет своего прокси» (build_client запрещает общий IP:
                # он сжигает ключ). Один такой аккаунт не должен ронять ВЕСЬ заход
                # кампании — остальная команда работает, а этот пропускаем с причиной.
                print(f"[{label}] ⏭ пропуск: {e}")
                continue
            # Слишком молодой для боя — в заход не берём вообще (см. MIN_COMBAT_AGE_DAYS).
            # Маленькая квота таким номерам не помогает: Telegram отбивает их на первом
            # контакте, отправок ноль, а отказы копятся. Их место в прогреве.
            # Тихий номер (quiet) шлёт только стук «Добрый день, Татьяна?» — его и
            # задумывали для молодых номеров (warmup: стук идёт с первой ступени
            # прогрева), поэтому возрастной порог к нему не применяем. 25.09.2026,
            # решение владельца: партия 17-18.09 стучится сразу, не ждёт 13 дней.
            if not test and not acc.get("quiet"):
                try:
                    days = int(acc.get("days_alive"))
                except (TypeError, ValueError):
                    days = None          # возраст неизвестен — не гадаем, пускаем
                if days is not None and days < MIN_COMBAT_AGE_DAYS:
                    print(f"[{label}] ⏳ пропуск: номеру {days} дн., в холодную пускаем "
                          f"с {MIN_COMBAT_AGE_DAYS} — пусть дозревает в прогреве")
                    try:
                        await client.disconnect()
                    except Exception:  # noqa: BLE001 — не подключались, отключать нечего
                        pass
                    continue
            # Возрастной потолок: молодой номер физически не тянет операторский
            # лимит по холодным ЛС. На тесте не режем — тест уходит на свои номера.
            acc_cap = int(acc["cap"] or cap)
            if not test:
                acc_cap, why_cut = _age_cap(acc.get("days_alive"), acc_cap)
                if why_cut:
                    print(f"[{label}] ⏬ {why_cut}")
            recovering = not test and bool(acc.get("recovering"))
            if recovering:
                half = max(1, acc_cap // 2)
                if half < acc_cap:
                    print(f"[{label}] 🩹 после PeerFlood сутки на восстановлении — "
                          f"норма {half} вместо {acc_cap}")
                acc_cap = half
            trickle = not test and int(acc.get("floods") or 0) >= FLOOD_TRICKLE_AT
            if trickle and acc_cap > 1:
                print(f"[{label}] 💧 PeerFlood {acc['floods']}-й раз — норма 1 в сутки "
                      f"вместо {acc_cap}")
                acc_cap = 1
            aid = int(acc["id"])
            sent_n = sent_today_by_account.get(aid, 0)
            # Человеческий ритм (флаг кампании human_rhythm): в день паузы норма 0.
            # Если номер уже слал сегодня (рестарт), день не отнимаем — докручиваем норму.
            rest_day = False
            if not test and camp.get("human_rhythm"):
                on, why_rhythm = _rhythm_today(aid, acc.get("floods"))
                if not on and sent_n == 0:
                    rest_day = True
                    acc_cap = 0
                    print(f"[{label}] 😴 день отдыха ({why_rhythm})")
                elif on and acc_cap > 1:
                    # ритм = 1–2 новых касания в рабочий день (хаотично, по хешу дня)
                    acc_cap = min(acc_cap, _rhythm_load(aid, acc.get("floods")))
            # Бонус за чистый день (см. CLEAN_DAY_BONUS): норма выбрана, PeerFlood
            # сегодня не было, с прошлого письма прошло BONUS_GAP_HOURS — ещё одно.
            if (not test and not recovering and not trickle and not rest_day
                    and not camp.get("human_rhythm") and CLEAN_DAY_BONUS
                    and sent_n >= acc_cap
                    and aid not in flooded_today
                    and last_sent_hours_ago.get(aid, 0) >= BONUS_GAP_HOURS):
                acc_cap += CLEAN_DAY_BONUS
                if sent_n < acc_cap:
                    print(f"[{label}] ➕ PeerFlood сегодня не было — ещё {CLEAN_DAY_BONUS} "
                          f"контакт сверх нормы")
            senders.append({
                "id": acc["id"], "acc": acc, "label": label,
                "client": client,
                # Лимит аккаунта — именно на сутки, в том числе если кампанию
                # запускали несколько раз. Не даём второму заходу превратить
                # «3/день» в 3 сообщения каждый час.
                "remaining": max(0, acc_cap - sent_n),
            })
    else:
        senders.append({
            "id": camp.get("account_id"), "acc": None, "label": "основной (.env)",
            "client": _build_client(), "remaining": cap,
        })

    # Подключаем отправителей: старт сессии + оформление профиля (фото/bio, если пусто).
    # Антибан-правило: холодную шлём ТОЛЬКО с прогретых (status='active'). Непрогретые
    # (warming/paused) пропускаем — иначе свежий аккаунт сгорит на первой же рассылке.
    live: list[dict] = []
    skipped_warm: list[str] = []
    why_dead: list[str] = []   # почему конкретно не поднялся каждый отправитель
    quota_done: list[str] = []  # норма на сутки выбрана — не подключали вовсе
    needs_sender = any(v in (camp["message_template"] or "") for v in ("{sender}", "{от_кого}"))
    for s in senders:
        acc = s["acc"]
        # В тест-режиме гейт прогрева НЕ применяем: тест уходит только на свои номера
        # (is_test), бана быть не может, а проверить скрипт надо ДО окончания прогрева.
        if not test and acc and acc.get("status") != "active":
            skipped_warm.append(f"{s['label']} ({acc.get('status')})")
            print(f"[{s['label']}] ⏳ пропуск: не прогрет (статус {acc.get('status')}). "
                  f"Холодную шлём только с 'active' — заверши прогрев или переведи в 'active' вручную.")
            continue
        # НОРМА ВЫБРАНА — СЕССИЮ НЕ ТРОГАЕМ. Раньше заход подключал всю команду, даже
        # номера с нулевым остатком: каждые 15 минут слушатель отдавал их рассылке и
        # забирал обратно ради одного письма (28.09 по 9407 — 13 подключений на 1
        # отправку). Каждая такая передача сессии между модулями — шанс, что Telegram
        # увидит ключ с двух IP и сожжёт его: 26.09 так ушли 24 номера из 54.
        if not test and acc and s["remaining"] <= 0:
            quota_done.append(s["label"])
            continue
        try:
            await s["client"].start()
            if s["acc"]:
                try:
                    await _setup_profile(s["client"], s["acc"])
                except Exception as e:  # оформление не критично для отправки
                    print(f"[{s['label']}] профиль: {e}")
            me = await s["client"].get_me()
            # Шаблон представляется от имени аккаунта, а имени у аккаунта нет —
            # ушло бы «меня зовут ,». Такой отправитель в заход не идёт.
            if needs_sender and not _sender_name(s["acc"]):
                print(f"[{s['label']}] ⏭ пропуск: в шаблоне есть {{sender}}, а у аккаунта "
                      f"не заполнено имя (tg_name/label) — представиться нечем")
                await s["client"].disconnect()
                continue
            print(f"[{s['label']}] готов: @{me.username or me.id}, квота {s['remaining']}")
            live.append(s)
        except Exception as e:
            print(f"[{s['label']}] не удалось подключить (сессия/прокси): {e}")
            # Причина нужна не только в логе: без неё «отправлено 0» ниже объясняло
            # заход разбором АУДИТОРИИ («ещё не писали 1094»), хотя аудитория ни при
            # чём — не подключился отправитель. Текст ошибки Telethon кладём рядом.
            why_dead.append(f"{s['label']}: {_human_conn_error(e)}")
    if not live and quota_done and not why_dead:
        # Штатный исход, а не сбой: все, кто мог слать, свою норму уже выбрали.
        # В колокольчик не пишем — иначе предупреждение каждые 15 минут до вечера.
        print(f"кампания #{cid}: суточная норма выбрана у всех отправителей "
              f"({', '.join(quota_done)}) — сессии не поднимаю, продолжу завтра")
        return
    if not live:
        if skipped_warm:
            msg = (f"нет ПРОГРЕТЫХ (active) аккаунтов: {', '.join(skipped_warm)} ещё в прогреве. "
                   f"Холодную с непрогретых не шлём (антибан). Дождись окончания прогрева "
                   f"или вручную переведи аккаунт в статус 'active'.")
        else:
            msg = ("ни один отправитель не подключился:\n" + "\n".join(why_dead)
                   if why_dead else
                   "нет живых аккаунтов-отправителей — проверь сессии и прокси команды")
        print(msg)
        # Раньше здесь был голый return: заход умирал молча, в колокольчике не
        # появлялось ничего, и оператор (особенно на тесте) видел только то, что
        # сообщение не пришло. Теперь причина доезжает до пульта.
        with database.get_conn() as conn:
            database.add_event(
                conn, "campaign_test" if test else "info",
                ("⚠️ Тест «{}»: отправить не с чего" if test
                 else "⚠️ Кампания «{}»: отправить не с чего").format(camp["name"]),
                msg + ("\n\nСессию чинят повторным входом в разделе «Аккаунты» "
                       "(для купленных — загрузкой .session/tdata, не по SMS)."
                       if why_dead else ""),
                level="warn", campaign_id=cid)
        return

    # «Родные» (protected) аккаунты слушатель ТЕПЕРЬ подключает (channels/listener.
    # _listenable) — раньше это была глухая связка: письмо ушло, человек ответил, а
    # входящее не ловил никто. Осталась только пометка в лог: авто-ответ агента на
    # родном аккаунте ограничен своими же диалогами (см. listener._should_reply) —
    # чужая личная переписка на этом номере агентом не трогается.
    deaf = [s["label"] for s in live if (s["acc"] or {}).get("protected")]
    if deaf:
        print(f"ℹ️ {', '.join(deaf)}: аккаунт «родной» — входящие ловятся, но агент "
              f"отвечает только тем, кому мы сами написали с него (не всей личке подряд)")

    tag = f"кампания #{cid}"
    print(f"кампания #{cid} «{camp['name']}»: отправителей {len(live)}, всего до {cap} контактов")

    sent = 0
    rr = 0
    taken_by_others = 0        # разобрал параллельный заход — это не сбой отправки
    out_of_quota = False       # уперлись в дневные лимиты аккаунтов, а не в бан
    search_blind: list[str] = []  # номера, от которых Telegram прячет живые ники
    for row in rows:
        if sent >= cap:
            break
        if not test and not database.outreach_allowed(camp, database.contact_tz(row)):
            # У этого человека сейчас не рабочее время (по его поясу) — ждёт своего окна.
            continue
        if not any(x["remaining"] > 0 for x in live):
            print("дневные квоты всех аккаунтов исчерпаны — стоп до следующего захода")
            out_of_quota = True
            break
        s = _pick_for(row, live, rr)
        if s is None:
            # Закреплён за номером, которого нет в заходе или чья норма выбрана.
            # Чужим номером знакомому не пишем — ждёт следующего захода.
            continue
        rr += 1
        # ЗАЩИТА ОТ ДУБЛЯ (атомарный захват). Тот же номер мог попасть в этот заход
        # дважды: параллельный запуск, тест сбросил статус в 'new' и боевой заход
        # догнал, гонка между процессами. Атомарно «забираем» контакт: переводим
        # 'new'→'messaged' ОДНИМ UPDATE с условием status='new'. Кто выиграл гонку —
        # у того rowcount=1, он и шлёт; проигравшему вернётся 0, и он пропускает.
        # Так один человек физически не получит два первых сообщения.
        with database.get_conn() as conn:
            claimed = conn.execute(
                "UPDATE contacts SET status='messaged', updated_at=datetime('now') "
                "WHERE id=? AND status='new' "
                "AND (outreach_campaign_id IS NULL OR outreach_campaign_id=?)", (row["id"], cid)
            ).rowcount
        if not claimed:
            print(f"[skip] contact {row['id']}: уже занят другим заходом/аккаунтом — дубль не шлём")
            taken_by_others += 1
            continue
        # обращение: из ФИО директора берём «Имя Отчество», иначе имя/название агентства
        name = _greeting(row)
        # sender — имя ИМЕННО того аккаунта, что сейчас шлёт (ротация команды):
        # «меня зовут {sender}» вместо зашитого в текст чужого имени.
        # ТИХИЙ НОМЕР (campaign_accounts.quiet_until) не шлёт питч, а стучится, как
        # прогреваемый: «Добрый день, Татьяна?» (warmup._knock_text). Ответит —
        # предложение уйдёт из слушателя (listener._knock_pitch_due), не ответит —
        # молчим: контакт остаётся 'new', дожимы его не видят.
        own_knock = own_knock_template(camp)
        knock = bool(not test and s["acc"] and (s["acc"].get("quiet") or own_knock))
        if own_knock:
            # На тесте стук уходит обычным первым сообщением (без knock_at): ответ
            # тест-номера сразу ведёт агент, так видно и стук, и его реплику.
            # Имя только из person_name: в name у импорта лежит подпись из книжки
            # («Илья ПП Сочи»), её целиком в «Привет, …!» не подставишь.
            knock_name = name if (row["person_name"] or "").strip() else ""
            parts = _own_knock_parts(own_knock, knock_name)
        elif knock:
            from channels.warmup import _knock_text
            parts = [_knock_text(row)]
        else:
            from channels.invite_links import link_for
            parts = _parts(camp["message_template"], name, row["agency"] or row["name"],
                           _decision_phrase(row), sender=_sender_name(s["acc"]),
                           spec=_spec_of(row), invite=link_for(s["id"]))[:MAX_OPENER_PARTS]
        # РЕЗОЛВ — В ОТДЕЛЬНОМ try, НЕ ВМЕСТЕ С ОТПРАВКОЙ.
        #
        # Раньше поиск человека (_resolve_entity: get_entity по @нику, а при неудаче
        # ImportContactsRequest по телефону) стоял в одном try с _send_parts. Telegram
        # лимитирует РЕЗОЛВ отдельно от отправки и отвечает на него тем же PeerFlood —
        # и общий except ловил это как «слишком много ЛС незнакомцам». Аккаунт получал
        # растущую паузу и на третьем флуде вылетал из команды кампании, НЕ ОТПРАВИВ
        # НИ ОДНОГО СООБЩЕНИЯ: на 18.09 так наказаны 13 из 21 номера (#9324 — 7 флудов
        # при нуле отправок, #9342 вылетел из 9407 после одного письма за всю жизнь).
        # Система молча выбивала собственную команду и показывала «отправлено 0».
        #
        # Теперь флуд на резолве — это проблема КОНТАКТА в этом заходе, а не улика
        # против аккаунта: контакт возвращаем в 'new' (достанется другому заходу),
        # аккаунту даём короткую передышку без счётчика spam_flood_count.
        # Ошибки про АККАУНТ (FloodWait, бан, отзыв сессии, заморозка) запоминаем и
        # пробрасываем в начале try отправки ниже — их разбирают его except. Голый raise
        # отсюда вылетал мимо них и ронял весь заход, оставляя контакт в 'messaged'.
        account_err: BaseException | None = None
        resolve_exc: BaseException | None = None
        cat = None
        entity = None
        try:
            entity = await _resolve_entity(s["client"], row)
        except FloodWaitError as ex:
            account_err = ex
        except Exception as ex:  # noqa: BLE001
            cat = classify_error(ex)
            if cat in ("ban", "session_revoked", "frozen"):
                account_err = ex
            else:
                resolve_exc = ex
        if resolve_exc is not None:
            e = resolve_exc
            with database.get_conn() as conn:
                conn.execute("UPDATE contacts SET status='new' WHERE id=? AND status='messaged'",
                             (row["id"],))
            if cat == "spam":
                # Telegram придержал ПОИСК людей с этого номера. Сообщений не было —
                # счётчик спама не трогаем и из команды аккаунт не выводим. Просто
                # больше не дёргаем его в этом заходе: следующий резолв прилетит в ту
                # же стену, а лишние попытки копят отказы на номере.
                print(f"[{s['label']}] ⏸ Telegram придержал ПОИСК контактов (не отправку) — "
                      f"аккаунт выведен из этого захода, счётчик спама не трогаю")
                s["remaining"] = 0
            else:
                # Ника нет в Telegram совсем — это навсегда, а не сбой захода. Без
                # отметки контакт оставался 'new' и каждый заход вставал в голову
                # очереди: 28.09 по 9407 три мёртвых ника съедали весь заход «до 4»,
                # и до живых контактов рассылка не доходила. Заодно номер впустую
                # долбил поиск — лишние неудачные резолвы тоже признак спамера.
                not_found = ("No user has" in str(e) or type(e).__name__ in
                             ("UsernameNotOccupiedError", "UsernameInvalidError"))
                # НО «No user has» — ответ Telegram ЭТОМУ номеру, а не правда о нике.
                # Придержанному номеру (PeerFlood, заморозка) Telegram отвечает так на
                # вполне живые ники. 01.10.2026 по 9407 Василий060 за утро «похоронил»
                # 19 живых людей подряд (@willerhouse_shtory, @mcherkezova…) — у всех
                # открывается t.me-страница с тем же именем, что в CRM. Перед отметкой
                # спрашиваем публичную t.me: страница есть — слеп номер, а не ник.
                tme = (await _tme_user_exists(row["username"])
                       if not_found and row["username"] else None)
                if tme:
                    print(f"[{s['label']}] 🙈 Telegram прячет от этого номера живой ник "
                          f"@{row['username']} (на t.me он есть) — номер ограничен в поиске, "
                          f"выведен из захода; контакт не трогаю")
                    s["remaining"] = 0
                    search_blind.append(s["label"])
                    continue
                print(f"[{s['label']}] ⏭ контакт {row['id']}: не нашёл в Telegram ({e})")
                # tme is None — t.me не ответила: не знаем, не хороним.
                if not_found and (tme is False or not row["username"]):
                    with database.get_conn() as conn:
                        # tg_checked_at обязателен: без него database._repair_unverified_has_tg
                        # при следующем init_db считает вердикт мусором и вернёт 'unknown'.
                        conn.execute("UPDATE contacts SET has_tg='no', tg_checked_at=datetime('now') "
                                     "WHERE id=?", (row["id"],))
            continue
        try:
            if account_err is not None:
                raise account_err
            # СВЕРКА ЛИЧНОСТИ. Резолв идёт по @нику (см. telegram._resolve_entity), а
            # ники приходят выгрузкой со стороннего сайта, где имя с ником разъезжаются:
            # карточка «Дмитрий Иванович Норка», ник @Anna_Dobrokhodskaya. Без сверки
            # письмо уходит ДРУГОМУ человеку с обращением «Дмитрий Иванович, добрый
            # день!» — и это не видно ни в статистике, ни в отчёте. 26.08 так ушло 20
            # из 22 сообщений (ни один контакт не был пробит).
            #
            # При явном расхождении НЕ ШЛЁМ: написать не тому хуже, чем пропустить.
            # Контакт не удаляем и не хороним — метим и оставляем оператору.
            tg_name = _book_label(entity)
            crm_name = (row["name"] or "") or (row["person_name"] if "person_name" in row.keys() else "")
            verdict, why = name_check.compare(crm_name, tg_name)
            with database.get_conn() as conn:
                conn.execute(
                    "UPDATE contacts SET tg_name=?, name_match=?, name_checked_at=datetime('now') "
                    "WHERE id=?", (tg_name or None, verdict, row["id"]))
                database.adopt_book_name(conn, row["id"], tg_name)
            if verdict == "mismatch":
                with database.get_conn() as conn:
                    conn.execute("UPDATE contacts SET status='new' WHERE id=?", (row["id"],))
                    database.add_event(
                        conn, "name_mismatch",
                        f"🙅 Не тот человек за ником: {row['name'] or row['id']}",
                        f"В карточке «{row['name'] or '—'}», а @{row['username']} в Telegram "
                        f"подписан «{tg_name or '—'}» ({why}). Сообщение НЕ отправлено. "
                        f"Ник взят из импорта и, похоже, чужой — проверь карточку: "
                        f"поправь ник или удали контакт.",
                        level="warn", contact_id=row["id"], campaign_id=cid)
                print(f"[{s['label']}] ⛔ {row['name']} → @{row['username']} это «{tg_name}» ({why}) — не шлю")
                continue
            if own_knock and not knock_name:
                # В карточке имени нет (список номеров) — берём его из книжки номера.
                parts = _own_knock_parts(own_knock, _contact_first_name(entity))
            # ЗДЕСЬ БЫЛО ВТОРОЕ ДОБАВЛЕНИЕ КОНТАКТА В КНИЖКУ — УБРАНО.
            #
            # Тот же контакт уже добавлен внутри _resolve_entity (telegram.py), сразу
            # после get_entity. Дубль означал, что на ОДНО письмо номер делал четыре
            # обращения к Telegram: резолв ника, AddContact, ещё раз AddContact, и лишь
            # потом send_message. AddContactRequest — это «действие с незнакомцем», его
            # Telegram лимитирует наравне с холодными ЛС, поэтому счёт шёл не по числу
            # писем, а по числу касаний: четыре вместо одного.
            #
            # Так и выходило 18.09 по 9407: Антон419 отправил ОДНО сообщение в 17:37 и
            # уже в 17:52 словил PeerFlood — по действиям это была не одна операция, а
            # четыре. Комментарий у дубля гласил «антибан», но работал он ровно наоборот.
            # Первое касание уходит сейчас. Второе шлём этим же процессом РОВНО
            # через 15–30 секунд (фоновый тик раз в минуту для такой паузы неточен).
            # Третье затем уйдёт из очереди через 24 часа.
            sent_ids = await _send_parts(s["client"], entity, parts[:1], fast=test)
            burst = parts[:1]
            rest = parts[1:]
            # Тёплая база: сразу за приветствием — голосовое «это Василий, мы с вами
            # обсуждали…». Ошибка голоса не отменяет уже ушедший текст.
            ov = await _send_opener_voice(camp, row["id"], s["client"], entity, test)
            if ov:
                sent_ids.append(ov[0])
                burst = burst + [ov[1]]
                rest = []
            if rest:
                await asyncio.sleep(random.uniform(*OPENER_SECOND_PAUSE))
                with database.get_conn() as conn:
                    answered = conn.execute(
                        "SELECT 1 FROM messages WHERE contact_id=? AND direction='in' LIMIT 1",
                        (row["id"],),
                    ).fetchone() is not None
                if not answered:
                    second_ids = await _send_parts(s["client"], entity, rest[:1], fast=test)
                    sent_ids += second_ids
                    burst = parts[:2]
                    rest = parts[2:]
                else:
                    rest = []
        except FloodWaitError as e:
            hrs = round(e.seconds / 3600, 1)
            print(f"[{s['label']}] floodwait {e.seconds}с (~{hrs}ч) — вывожу из ротации на этот заход")
            # отправки НЕ было — возвращаем контакт в 'new', достанется другому заходу
            with database.get_conn() as conn:
                conn.execute("UPDATE contacts SET status='new' WHERE id=? AND status='messaged'", (row["id"],))
                # Запрет Telegram'а запоминаем с ТОЧНОЙ датой снятия. Без этого номер
                # выпадал только из текущего захода, а пульт через минуту снова
                # показывал его «готов слать» — оператор выбирал его для теста и не
                # понимал, почему сообщение не приходит.
                if s["id"]:
                    conn.execute(
                        "UPDATE accounts SET flood_wait_until=datetime('now', ?) WHERE id=?",
                        (f"+{int(e.seconds)} seconds", s["id"]))
                database.add_event(conn, "ban", f"⏳ Флуд-лимит: «{s['label']}»",
                                   f"Telegram запретил отправку на ~{hrs}ч (FloodWait). Холодных ЛС с этого "
                                   f"аккаунта пока слишком много — нужен прогрев и медленнее темп.",
                                   level="warn", campaign_id=cid, account_id=s["id"])
            s["remaining"] = 0
            continue
        except Exception as e:
            cat = classify_error(e)
            if cat == "frozen":
                # Раньше это шло веткой «не нашёл в Telegram»: замороженный номер оставался
                # в заходе и перебирал контакты один за другим, получая отказ на каждом.
                print(f"[{s['label']}] ❄️ номер заморожен Telegram — из холодной на "
                      f"{FROZEN_RETRY_DAYS} дн.")
                with database.get_conn() as conn:
                    conn.execute("UPDATE contacts SET status='new' WHERE id=? AND status='messaged'", (row["id"],))
                    if s["id"]:
                        prev = conn.execute("SELECT frozen_at FROM accounts WHERE id=?",
                                            (s["id"],)).fetchone()
                        conn.execute("UPDATE accounts SET frozen_at=datetime('now') WHERE id=?", (s["id"],))
                        if not (prev and prev["frozen_at"]):
                            database.add_event(
                                conn, "ban", f"❄️ Заморожен Telegram: «{s['label']}»",
                                f"Telegram ограничил номер: писать незнакомцам и искать людей нельзя, "
                                f"читать и отвечать в старых диалогах можно. Из холодной рассылки "
                                f"выведен, проба снова через {FROZEN_RETRY_DAYS} дн. Разморозку можно "
                                f"запросить апелляцией через @SpamBot с этого номера.",
                                level="warn", campaign_id=cid, account_id=s["id"])
                s["remaining"] = 0
                continue
            if cat == "ban":
                # НОМЕР мёртв/деактивирован Telegram'ом: помечаем banned и выводим из работы.
                # контакт НЕ теряем — возвращаем в 'new', достанется живому аккаунту.
                print(f"[{s['label']}] ⛔ аккаунт забанен/деактивирован ({e}) — статус banned, из ротации")
                with database.get_conn() as conn:
                    conn.execute("UPDATE contacts SET status='new' WHERE id=? AND status='messaged'", (row["id"],))
                    if s["id"]:
                        conn.execute("UPDATE accounts SET status='banned' WHERE id=?", (s["id"],))
                        database.add_event(conn, "account_banned", f"⛔ Аккаунт «{s['label']}» забанен",
                                           f"Telegram: {e}", level="bad", campaign_id=cid, account_id=s["id"])
                s["remaining"] = 0
                continue
            if cat == "session_revoked":
                # НОМЕР жив, отозвана только эта сессия (часто — конфликт наших же
                # параллельных подключений). НЕ banned — просто session_alive=0,
                # лечится перелогином через 🔌 Подключить.
                print(f"[{s['label']}] 🔴 сессия отозвана ({e}) — нужен перелогин, из ротации")
                with database.get_conn() as conn:
                    conn.execute("UPDATE contacts SET status='new' WHERE id=? AND status='messaged'", (row["id"],))
                    if s["id"]:
                        conn.execute(
                            "UPDATE accounts SET session_alive=0, session_state='revoked', "
                            "session_reason=? WHERE id=?", (str(e)[:200], s["id"]))
                        database.add_event(conn, "ban", f"🔴 Сессия отозвана: «{s['label']}»",
                                           f"номер жив — переподключи (🔌 Подключить). {e}",
                                           level="warn", campaign_id=cid, account_id=s["id"])
                s["remaining"] = 0
                continue
            if cat == "spam":
                # PeerFlood: слишком много ЛС незнакомцам → пауза аккаунта на этот заход
                # отправки не было — контакт обратно в 'new'.
                #
                # Раньше это оседало ТОЛЬКО в консольном print — журнал сервера никто
                # не читает на регулярной основе, а вот «отправлено 0» в колокольчике
                # выглядело как «дело в прокси/аудитории» (сообщение об этом коде и
                # предлагает искать там). PeerFlood — это Telegram уже насторожился на
                # ЭТОТ номер за холодные ЛС незнакомцам, то есть сигнал риска бана
                # приближается, а не рядовая помеха — прятать его в логе нельзя.
                print(f"[{s['label']}] ⚠ PeerFlood (много ЛС незнакомцам) — пауза аккаунта на заход")
                # ВТОРОЙ РУБЕЖ ЗАЩИТЫ (первый — отдельный try вокруг резолва выше).
                # Счётчик spam_flood_count наказывает номер за холодные ЛС, поэтому
                # растить его можно ТОЛЬКО если этот номер реально хоть раз отправлял.
                # Иначе повторяется история 08-09.2026: #9324 накрутил 7 флудов при нуле
                # отправок, #9335/#9337/#9340/#9341 — по 4-5, и все они были выведены из
                # рассылки ни за что. Если отправок нет — это лимит на служебные вызовы,
                # а не на рассылку: даём паузу до конца захода и идём дальше.
                ever_sent = 0
                if s["id"] and not test:
                    with database.get_conn() as conn:
                        ever_sent = conn.execute(
                            "SELECT COUNT(*) c FROM campaign_contacts WHERE account_id=?",
                            (s["id"],)).fetchone()["c"]
                if s["id"] and not ever_sent and not test:
                    with database.get_conn() as conn:
                        conn.execute("UPDATE contacts SET status='new' WHERE id=? AND status='messaged'",
                                     (row["id"],))
                        # ПЕРЕДЫШКА, А НЕ ВЫХОД ТОЛЬКО ИЗ ЗАХОДА.
                        #
                        # Вывод из одного захода не помогал: планировщик заходит раз в
                        # 15 минут, и номер, которому Telegram отказал, получал отказ
                        # снова и снова. 19.09 по кампании 9407 шесть 9-дневных номеров
                        # так ловили PeerFlood по кругу всё утро — ноль отправок и
                        # растущий счёт отказов на молодых номерах, то есть чистый вред.
                        #
                        # Отказ на номере БЕЗ ЕДИНОЙ ОТПРАВКИ означает «этот аккаунт
                        # Telegram сейчас не пускает вообще» — такое не меняется за
                        # четверть часа. Даём ему отлежаться до конца дня и пробуем
                        # завтра. Это НЕ наказание: spam_flood_count по-прежнему не
                        # трогаем, из команды не выводим, при следующем прогоне номер
                        # снова полноправный участник.
                        conn.execute(
                            "UPDATE accounts SET spam_pause_until=datetime('now','+8 hour') "
                            "WHERE id=?", (s["id"],))
                    print(f"[{s['label']}] ⏸ …но этот номер НИ РАЗУ не отправлял — "
                          f"счётчик спама не трогаю; Telegram его сейчас не пускает, "
                          f"даю отлежаться 8 ч вместо попыток каждые 15 мин")
                    s["remaining"] = 0
                    continue
                if s["id"]:
                    with database.get_conn() as conn:
                        conn.execute("UPDATE contacts SET status='new' WHERE id=? AND status='messaged'", (row["id"],))
                        # Автозамедление: растущая пауза (1 → 2 → 3… дней) НА ХОЛОДНУЮ
                        # рассылку этим аккаунтом — раньше PeerFlood выводил его только из
                        # ТЕКУЩЕГО захода, а на завтра daily_limit возвращался прежним, и
                        # номер мог словить PeerFlood снова в тот же день (см. #9324/#9332,
                        # оба поймали дважды за сутки). Прогрев/переписку с уже знакомыми
                        # людьми пауза НЕ трогает — это ограничение только _team()/campaign_send.
                        prev = conn.execute(
                            "SELECT COALESCE(spam_flood_count,0) c FROM accounts WHERE id=?",
                            (s["id"],)).fetchone()
                        n = (prev["c"] if prev else 0) + 1
                        # ПАУЗА В ЧАСАХ, А НЕ В СУТКАХ.
                        #
                        # Было min(n, 7) ДНЕЙ: второй PeerFlood = двое суток простоя,
                        # третий — трое. Для взрослого номера это несоразмерно: он
                        # отправляет 1-2 письма, получает придержку и выпадает из работы
                        # на дни. 19.09 по кампании 9407 четыре номера не слали с 17-го,
                        # а пауза всё ещё висела — при живой команде кампания стояла.
                        #
                        # Telegram придерживает отправку на часы, а не на дни: PeerFlood
                        # снимается сам, и ежедневный лимит на номер всё равно держит
                        # темп (квота 2 в сутки у 24-дневных). Поэтому ступени теперь
                        # 4 → 8 → 12 … часов с потолком в сутки: номер возвращается в
                        # работу в тот же день и шлёт свои 1-2 письма, а не простаивает.
                        pause_hours = min(4 * n, 24)
                        # РАЗБРОС ВОЗВРАТА. Одинаковая пауза возвращает всю команду в
                        # строй почти одновременно: 22.09 восемь отправителей 9407
                        # слегли за три часа и должны были выйти в окно 07:04-10:49 —
                        # то есть снова начать писать незнакомцам синхронно, тем же
                        # почерком, за который их и придержали. Добавляем каждому свой
                        # случайный сдвиг, чтобы номера выходили вразнобой.
                        # С FLOOD_TRICKLE_AT-го флуда номер из команды НЕ выводим (так
                        # 12-13.10 выпали все 32 номера 9407), а держим на одной попытке
                        # в сутки: пауза ровно сутки плюс разброс, норма 1 (см. _team).
                        if n >= FLOOD_TRICKLE_AT:
                            pause_hours = FLOOD_TRICKLE_PAUSE_HOURS
                        pause_hours += random.randint(0, 6)
                        conn.execute(
                            "UPDATE accounts SET spam_flood_count=?, "
                            "spam_pause_until=datetime('now', ?) WHERE id=?",
                            (n, f"+{pause_hours} hour", s["id"]))
                        database.add_event(conn, "ban", f"⚠ PeerFlood: «{s['label']}»",
                                           f"слишком много ЛС незнакомцам подряд ({n}-й раз) — Telegram "
                                           f"придержал отправку. Автоматически выведен из холодной "
                                           f"рассылки на {pause_hours} ч. Снимется само"
                                           + (f"; номер остаётся в команде с нормой 1 в сутки."
                                              if n >= FLOOD_TRICKLE_AT else "."),
                                           level="warn", campaign_id=cid, account_id=s["id"])
                else:
                    with database.get_conn() as conn:
                        conn.execute("UPDATE contacts SET status='new' WHERE id=? AND status='messaged'", (row["id"],))
                s["remaining"] = 0
                continue
            if cat == "blocked":
                # Контакт заблокировал ЭТОТ аккаунт — не общий "lost", а отдельный
                # статус: в CRM сразу видно причину, а не гадать по логам.
                print(f"[{s['label']}] 🚫 контакт {row['id']} заблокировал аккаунт")
                with database.get_conn() as conn:
                    database.set_status(conn, row["id"], "blocked")
                continue
            print(f"[skip] contact {row['id']} ({s['label']}): {e}")
            with database.get_conn() as conn:
                database.set_status(conn, row["id"], "lost")
            continue

        with database.get_conn() as conn:
            database.set_tg_user_id(conn, row["id"], int(entity.id))
            for i, p in enumerate(burst):
                mid = sent_ids[i] if i < len(sent_ids) else None
                database.add_message(conn, row["id"], "out", p, intent=None,
                                     account_id=s["id"], tg_msg_ids=[mid] if mid else None)
            if knock:
                # Стук — ещё не первое касание кампании: статус возвращаем в 'new'
                # (захват выше его поднял), в книжку кладём knock_at вместо sent_at.
                # Из очереди рассылки контакт выпадает по knock_at (см. _audience).
                database.set_status(conn, row["id"], "new")
                conn.execute("UPDATE contacts SET tags=? WHERE id=?",
                             (_add_tag(_add_tag(row["tags"], tag), "стук"), row["id"]))
                conn.execute(
                    "INSERT INTO campaign_contacts (campaign_id, contact_id, account_id, "
                    "sent_at, knock_at) VALUES (?,?,?,NULL,datetime('now')) "
                    "ON CONFLICT(campaign_id, contact_id) DO UPDATE SET "
                    "account_id=excluded.account_id, knock_at=excluded.knock_at",
                    (cid, row["id"], s["id"]),
                )
            else:
                database.set_status(conn, row["id"], "messaged")
                conn.execute("UPDATE contacts SET tags=? WHERE id=?", (_add_tag(row["tags"], tag), row["id"]))
                conn.execute(
                    "INSERT OR IGNORE INTO campaign_contacts (campaign_id, contact_id, account_id) VALUES (?,?,?)",
                    (cid, row["id"], s["id"]),
                )
            if rest and s["id"] is not None:
                next_at = (datetime.utcnow()
                           + timedelta(hours=24)).isoformat(
                               sep=" ", timespec="seconds")
                conn.execute(
                    "INSERT INTO opener_queue (contact_id, account_id, campaign_id, parts_json, next_at) "
                    "VALUES (?,?,?,?,?)",
                    (row["id"], s["id"], cid, json.dumps(rest, ensure_ascii=False), next_at),
                )
            # В ленту: кому и ЧТО именно ушло. Раньше отправка жила только в campaign_logs,
            # и в колокольчике нельзя было увидеть текст первого сообщения.
            to = name or (f"@{row['username']}" if row["username"] else row["phone"])
            database.add_event(
                conn, "outreach", f"{'👋 стук' if knock else '📨'} {s['label']} → {to}",
                parts[0][:400] + (f" (+{len(rest)} строк(и) следом)" if rest else ""),
                contact_id=row["id"], campaign_id=cid, account_id=s["id"])
        s["remaining"] -= 1
        sent += 1
        print(f"[sent {sent}/{cap}] {s['label']} -> {name or row['username'] or row['phone']}"
              + (f" (+{len(rest)} строк(и) следом, если не ответит)" if rest and s["id"] is not None else ""))
        if sent < cap:
            if test:
                # Тест идёт на свои же номера и его ЖДУТ у экрана: боевые 40-130 сек
                # между сообщениями превращали проверку текста в «ничего не пришло».
                # Антибан здесь не при чём — спамом себе быть нельзя. Потолок 10 сек:
                # проверка нескольких номеров подряд должна укладываться в минуту.
                await asyncio.sleep(random.uniform(6.0, 10.0))
            else:
                # темп делим на число аккаунтов (пропускная выше), но каждый аккаунт
                # всё равно паузит между своими сообщениями; не меньше 2 сек.
                await asyncio.sleep(max(2.0, random.uniform(*OUTREACH_PAUSE) / len(live)))

    # Если в аудитории больше никого не осталось — кампания отработана. Пауза не в счёт:
    # контакты на паузе ещё вернутся, из-за них одних "done" ставить нельзя.
    remaining = _audience(cid, camp["audience_tag"], camp["channel"], 1, exclude_paused=False)
    if not remaining and "whatsapp" in chans:
        # Telegram-часть разобрана, но люди WhatsApp ещё ждут очереди номера —
        # кампания не отработана.
        remaining = _audience(cid, camp["audience_tag"], "whatsapp", 1, exclude_paused=False)
    with database.get_conn() as conn:
        done = not remaining
        conn.execute(
            "UPDATE campaigns SET status=? WHERE id=?",
            ("done" if done else "running", cid),
        )
        if done:
            database.add_event(conn, "campaign_done", f"✅ Кампания «{camp['name']}» отработана",
                               f"аудитория исчерпана, в этот заход отправлено {sent}",
                               level="good", campaign_id=cid)
        elif sent == 0 and not taken_by_others:
            # Про «уже занят другим заходом» в колокольчик не пишем вовсе: это не
            # сбой, а нормальная работа защиты от дубля, и раньше именно она давала
            # пугающее «отправлено 0 — проверь бан», хотя сообщения уходили.
            why = ("дневные лимиты всех аккаунтов на сегодня исчерпаны — заход продолжится завтра"
                   if out_of_quota else
                   f"Telegram ограничил поиск людей для {', '.join(search_blind)}: живые ники "
                   f"этим номерам отвечают «такого нет». Контакты не тронуты, достанутся "
                   f"номерам без ограничений."
                   if search_blind else
                   "ни одного не ушло. Причина обычно одна из двух: некому слать (см. разбор ниже) "
                   "или отправка падает на резолве контакта — открой лог сервера. "
                   "Флуд-лимит и бан пишутся в колокольчик отдельными строками.")
            database.add_event(conn, "info", f"⚠️ Кампания «{camp['name']}»: отправлено 0",
                               f"{why}\n{_audience_report(cid, camp)}",
                               level="warn", campaign_id=cid)
    accs = ", ".join(s["label"] for s in live)
    print(f"кампания #{cid}: отправлено {sent} (аккаунты: {accs})")
    # Первая за сутки успешная отправка — сообщаем владельцу в личку. «Кампания
    # запущена» и «письма уходят» — разные вещи: 17-19.09 по 9407 статус был
    # running трое суток при нуле отправок, и узнать об этом можно было только
    # открыв пульт. Внутри стоит защита от повтора: одно сообщение на кампанию в день.
    if sent and not test:
        try:
            from channels import notify as _notify
            await _notify.notify_sending_resumed(cid)
        except Exception as e:  # noqa: BLE001 — уведомление не должно ронять заход
            print(f"[notify] старт отправок не отправился: {e}")
    for s in live:
        try:
            await s["client"].disconnect()
        except Exception:
            pass


def main() -> None:
    p = argparse.ArgumentParser(description="Отправка кампании AXIOM")
    p.add_argument("cid", type=int, help="id кампании")
    p.add_argument("--limit", type=int, default=3, help="сколько контактов взять в этот заход")
    p.add_argument("--test", action="store_true",
                   help="тест-режим: слать ТОЛЬКО на свои номера (is_test=1), в обход гейта прогрева")
    p.add_argument("--test-account", type=int, default=None,
                   help="id аккаунта-отправителя для теста (пусто — команда кампании)")
    p.add_argument("--test-contacts", default="",
                   help="id тест-контактов через запятую (пусто — все тест-номера)")
    args = p.parse_args()
    only = [int(x) for x in str(args.test_contacts).split(",") if x.strip().isdigit()]
    lock = _RunLock(args.cid)
    if not lock.acquire():
        print(f"кампания #{args.cid}: заход уже идёт (лок {lock.path}) — второй процесс "
              f"не запускаю, иначе оба будут драться за одни и те же контакты")
        return
    # Сторож в отдельном потоке: зависший event loop сам себя не остановит, а
    # os._exit срабатывает независимо от него. Лок снимаем вручную — finally
    # при _exit не выполнится.
    import os
    import threading

    def _watchdog() -> None:
        print(f"кампания #{args.cid}: заход идёт дольше {RUN_MAX_SEC // 60} мин — "
              f"завис, завершаю процесс, чтобы освободить сессии", flush=True)
        lock.release()
        os._exit(3)
    guard = threading.Timer(RUN_MAX_SEC, _watchdog)
    guard.daemon = True
    guard.start()
    try:
        asyncio.run(run(args.cid, args.limit, test=args.test,
                        test_account=args.test_account, test_contacts=only))
    finally:
        lock.release()


if __name__ == "__main__":
    main()
