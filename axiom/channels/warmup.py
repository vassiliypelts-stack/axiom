"""Прогрев Telegram-аккаунтов AXIOM.

Два режима:
  • --ping  — БЫСТРЫЙ ТЕСТ: с основного аккаунта (TG_STRING_SESSION) шлёт N коротких
              сообщений на указанные номера/юзернеймы. Нужен, чтобы вживую увидеть,
              что отправка и человеческий темп работают. Логин других номеров не нужен.
  • --run   — ПОЛНЫЙ ПРОГРЕВ: берёт аккаунты в статусе 'warming' (у кого есть сессия,
              залогинены через `python -m channels.account_login --id N`), и раз в
              запуск (= «день») имитирует живую активность: вступает в пару каналов,
              шлёт немного сообщений «якорям» (твоим активным номерам) и другим
              прогреваемым (взаимный прогрев), выходит в онлайн. По стадиям нарастает,
              после READY_STAGE аккаунт переводится в 'active'.

Примеры:
    python -m channels.warmup --ping "+79137876067,+77027417272" --n 3
    python -m channels.warmup --run
"""
from __future__ import annotations

import argparse
import asyncio
import random
import time
from datetime import datetime

from telethon import TelegramClient, functions
from telethon.errors import FloodWaitError
from telethon.sessions import StringSession
from telethon.tl.functions.account import UpdateStatusRequest
from telethon.tl.functions.channels import JoinChannelRequest
from telethon.tl.functions.contacts import ImportContactsRequest
from telethon.tl.functions.messages import SendReactionRequest
from telethon.tl.types import InputPhoneContact, ReactionEmoji

import config
from channels.telegram import _build_client, build_client
from db import database

# Живые короткие фразы для имитации переписки (между своими аккаунтами).
CHATTER = ["привет)", "как дела?", "ты тут?", "норм всё?", "на связи", "что нового",
           "добрый день", "ок, понял", "хорошего дня)", "тест связи"]
# Безопасные публичные каналы для вступления (правь под себя). Берём по чуть-чуть.
CHANNELS = ["telegram", "durov", "tginfo", "telegram_tips", "trends"]
# Эмодзи-реакции (лайки постов) — как живой пользователь.
LIKE_EMOJIS = ["👍", "❤️", "🔥", "👌", "😁", "🙏"]
# Лайки сторис. Живой человек лайкает не каждую историю, и в разные дни по-разному:
# сегодня под половиной, завтра ни одной. Ровные «40% каждый день у каждого» — такой
# же почерк накрутки, как лайк подряд под всеми. Поэтому доля своя у каждого аккаунта
# на каждый день: в STORY_LIKE_OFF_DAY дней лайков нет вовсе, в остальные — случайная
# доля из STORY_LIKE_RANGE.
STORY_LIKE_OFF_DAY = 0.2
# Прогон обрывает планировщик (subprocess timeout: прогрев 1800 с, поддержка 3600 с).
# Раньше обрыв приходился на хвост списка по id: 14.10.2026 тридцать новых номеров
# ни разу не прогрелись, а прогон обрывался посреди сессии аккаунта. Теперь первыми
# идут те, кого дольше не грели, а следующий аккаунт прогон не начинает, если до
# обрыва осталось мало времени, — остаток берёт следующий заход.
WARM_RUN_BUDGET_SEC = 1500
UPKEEP_RUN_BUDGET_SEC = 3300
STORY_LIKE_RANGE = (0.1, 0.75)


def _story_like_chance(account_id: int | None) -> float:
    """Доля лайков под просмотренными сторис для аккаунта на сегодня (по МСК).

    Зерно — аккаунт + дата: повторный прогрев в тот же день держит ту же долю, а
    на следующий день она другая."""
    rnd = random.Random(f"story-like:{account_id}:{_msk_now().date().isoformat()}")
    if rnd.random() < STORY_LIKE_OFF_DAY:
        return 0.0
    return rnd.uniform(*STORY_LIKE_RANGE)

# План прогрева на ~2 недели (один запуск = одна «ступень»/день). Плавно нарастает.
# Первые дни — ТОЛЬКО пассив: вступил в канал, почитал ленту, лайкнул, был онлайн.
# Личные сообщения (msgs) начинаются со 2-3 дня и растут медленно — без рывка в спам.
WARM_PLAN = {
    0:  {"channels": 1, "msgs": 0, "react": 1, "read": 5},
    1:  {"channels": 1, "msgs": 0, "react": 1, "read": 6},
    2:  {"channels": 0, "msgs": 1, "react": 2, "read": 6},
    3:  {"channels": 1, "msgs": 1, "react": 2, "read": 8},
    4:  {"channels": 0, "msgs": 2, "react": 2, "read": 8},
    5:  {"channels": 1, "msgs": 2, "react": 3, "read": 10},
    6:  {"channels": 0, "msgs": 2, "react": 3, "read": 10},
    7:  {"channels": 1, "msgs": 3, "react": 3, "read": 10},
    8:  {"channels": 0, "msgs": 3, "react": 4, "read": 12},
    9:  {"channels": 0, "msgs": 3, "react": 4, "read": 12},
    10: {"channels": 1, "msgs": 4, "react": 4, "read": 12},
    11: {"channels": 0, "msgs": 4, "react": 5, "read": 14},
    12: {"channels": 0, "msgs": 4, "react": 5, "read": 14},
    13: {"channels": 0, "msgs": 5, "react": 5, "read": 14},
}
READY_STAGE = 14  # ~2 недели плавного прогрева → 'active'


# --------------------------------------------------------------------------- #
#  РАССИНХРОНИЗАЦИЯ ПРОГРЕВА (анти-ферма)                                     #
# --------------------------------------------------------------------------- #
# ЗАЧЕМ. Партия @vasiliy (04-06.12) слегла 26.12 вся разом, PeerFlood=0 —
# рассылок не было. Колумбийская партия заморожена секунда-в-секунду
# (frozen_at 06:35:48-06:35:57). Бан не за спам, а за ПОХОЖЕСТЬ: пачка
# аккаунтов с одним почерком прогрева — одна ступень в один день, один и тот
# же набор действий у соседних номеров. Чтобы парк не выглядел фермой, каждый
# номер идёт по лестнице в свой календарь и своим количеством действий.
#
# Всё детерминировано от (id аккаунта + дата): в пределах суток стабильно
# (перезапуск планировщика не превращает график в лотерею), изо дня в день
# сдвигается. Образец — _upkeep_due_now и _story_like_chance.

def _warm_rng(account_id: int, day: str, salt: str) -> random.Random:
    """Персональный детерминированный ГПСЧ номера на конкретные сутки."""
    return random.Random(f"warm:{salt}:{account_id}:{day}")


def _warm_active_day(account_id: int, day: str) -> bool:
    """Поднимаем ли сегодня ступень этого номера.

    Раньше full_day срабатывал на первом заходе КАЖДОЙ новой даты UTC: все
    номера, прогнанные вчера, поднимали ступень сегодня — лестница у всей
    пачки шла в ногу. Теперь каждый номер «дозревает» примерно 3 дня из 4,
    по своему календарю: соседи оказываются на разных ступенях и не делают
    одинаковый набор действий в один день. На ступени 0 — всегда активны
    (оформление профиля в первый заход)."""
    return _warm_rng(account_id, day, "day").random() < 0.75


def _warm_jitter_plan(plan: dict, account_id: int, day: str) -> dict:
    """Персональный разброс количеств действий на сутки.

    Весь парк на одной ступени брал одинаковые channels/msgs/react/read —
    идентичный почерк. Качаем каждую величину на ±1 (не ниже нуля, msgs не
    выше плана, чтобы не ускорять выход в холодную рассылку), детерминированно
    от номера и даты."""
    rng = _warm_rng(account_id, day, "jit")
    out = dict(plan)
    for key in ("react", "read"):
        base = plan.get(key, 0)
        if base > 0:
            out[key] = max(0, base + rng.choice((-1, 0, 0, 1)))
    msgs = plan.get("msgs", 0)
    if msgs > 0:
        out["msgs"] = max(0, msgs + rng.choice((-1, 0, 0)))  # только вниз или ровно
    return out


# --------------------------------------------------------------------------- #
#  ПОДДЕРЖИВАЮЩИЙ ПРОГРЕВ боевых (active) номеров                             #
# --------------------------------------------------------------------------- #
# ЗАЧЕМ. Прогрев кончался на 14-й стадии, и живость обрывалась ровно в тот день,
# когда номер уходил в бой: дальше он ТОЛЬКО писал незнакомцам. Telegram видит
# резкую смену поведения там, где риск максимален — по кампании 9407 все 13
# боевых словили PeerFlood за двое суток.
#
# КАК ИМЕННО (иначе поддержка сама станет почерком фермы):
#   • ПАРЫ, а не «все пишут всем». 56 номеров, каждый пишет двум случайным — это
#     112 ЛС в сутки внутри замкнутой группы, где связан каждый с каждым. Такой
#     граф читается мгновенно. Поэтому на прогон номер общается с ОДНИМ партнёром.
#   • СВОЙ ЧАС У КАЖДОГО НОМЕРА (_upkeep_due_now). Прогон идёт часто, но номер
#     выходит на связь в свой час дня и примерно два дня из трёх. Без этого
#     23.09 в 22-23 часа ожили 34 аккаунта подряд, а в 4-5 утра — ещё 11:
#     десятки «личных» переписок в одну минуту и ночью выдают ферму вернее,
#     чем любой текст. Ночью (вне UPKEEP_HOURS) прогон не идёт вовсе.
#   • ОЧЕРЕДЬ по давности (last_upkeep_at) и доля UPKEEP_SHARE=1.0: кандидатами
#     считаем всех боевых, а кто реально пишет — решает личный час. Доля 0.25
#     давала номеру живость раз в четыре дня, и 22.09 по 9407 восемь
#     отправителей слегли в PeerFlood за три часа: холодные исходящие есть,
#     ничего другого нет.
#   • ДИАЛОГ, а не пинг. Реплики идут парой «вопрос → ответ» из одного сценария:
#     партнёр отвечает по смыслу. Старый CHATTER («тест связи», «ты тут?») слали
#     оба конца вразнобой, и переписка читалась как обмен пингами двух ботов.
#   • ТИШИНА И ПРОПУСКИ. Живой человек пишет не каждый день: часть прогонов
#     UPKEEP_SKIP проходит вообще без ЛС — только чтение ленты и лайки.
UPKEEP_SHARE = 1.0       # какую долю боевых берём за один прогон (все)
UPKEEP_SKIP = 0.35       # с какой вероятностью номер в этот раз молчит (только пассив)
UPKEEP_READ = (6, 14)    # сколько постов прочитать
UPKEEP_REACT = (1, 3)    # сколько лайков поставить

# Короткие бытовые сценарии: (первая реплика, ответ партнёра). Отвечает ПАРТНЁР,
# поэтому в чате видно нормальную беседу, а не два независимых потока реплик.
UPKEEP_DIALOGS = [
    ("привет, как сам?", "да норм, потихоньку) у тебя как?"),
    ("слушай, ты далеко?", "не, на районе. а что?"),
    ("видел новости сегодня?", "краем глаза) а что там"),
    ("ты на выходных свободен?", "вроде да, а что планируешь"),
    ("как погода у вас?", "с утра лил дождь, сейчас норм"),
    ("привет) давно не списывались", "и не говори, закрутился совсем"),
    ("ты кофе пьёшь по утрам?", "литрами) без него никак"),
    ("как на работе, завал?", "та как обычно, к вечеру разгребу"),
    ("с наступающими выходными)", "спасибо) и тебя"),
    ("ты фильм тот смотрел?", "ещё нет, всё руки не доходят"),
    ("отдыхал куда-нибудь летом?", "на море выбрался ненадолго, а ты"),
    ("привет, всё в силе?", "да, конечно) договорились"),
    # Дюжины сценариев мало: на 22 номерах пары повторяются за пару дней, и
    # одинаковые реплики в разных чатах — такой же почерк, как одинаковое время.
    ("о, привет) как жизнь", "да ничего, всё по-старому) сам как"),
    ("ты сегодня занят вечером?", "пока не знаю, а что хотел"),
    ("как настроение?", "рабочее) пятницу жду"),
    ("давно тебя не слышно", "да закрутился, сам хотел написать"),
    ("ты где сейчас, в городе?", "ага, никуда не уезжал"),
    ("как сам, не болеешь?", "тьфу-тьфу) нормально всё"),
    ("слушай, а ты спортом занимаешься?", "так, по мелочи) зал иногда"),
    ("что делаешь?", "да так, дела разгребаю"),
    ("привет) не отвлекаю?", "не, нормально) говори"),
    ("как прошли выходные?", "тихо) отоспался наконец"),
    ("у тебя всё нормально?", "да, всё хорошо) а что"),
    ("читал что-нибудь интересное?", "да руки не доходят честно говоря"),
    ("как работа идёт?", "потихоньку, не жалуюсь"),
    ("ты обедал уже?", "только собираюсь) а ты"),
    ("привет, как дела на личном фронте)", "та всё стабильно) не жалуюсь"),
    ("холодает уже, заметил?", "ага, куртку достал вчера"),
    ("ты машину так и не поменял?", "не) пока езжу на старой"),
    ("что нового у тебя?", "да ничего особенного, всё как обычно"),
]


async def _resolve_target(client: TelegramClient, target: str):
    """@username или телефон → сущность Telegram."""
    t = target.strip()
    if t.startswith("@") or not any(ch.isdigit() for ch in t):
        return await client.get_entity(t.lstrip("@"))
    res = await client(ImportContactsRequest(
        [InputPhoneContact(client_id=0, phone=t, first_name="warm", last_name="")]
    ))
    if res.users:
        return res.users[0]
    raise ValueError(f"номер {t} не найден в Telegram")


async def _go_online(client) -> None:
    """Выйти в онлайн (живой пользователь заходит в приложение)."""
    try:
        await client(UpdateStatusRequest(offline=False))
    except Exception:  # noqa: BLE001
        pass


async def _read_feed(client, n: int) -> int:
    """Почитать ленту: пройти по диалогам, «прочитать» последние сообщения."""
    cnt = 0
    try:
        async for d in client.iter_dialogs(limit=max(n, 1)):
            try:
                async for _ in client.iter_messages(d.entity, limit=3):
                    pass
                await client.send_read_acknowledge(d.entity)
                cnt += 1
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(random.uniform(1.0, 3.0))
    except Exception:  # noqa: BLE001
        pass
    return cnt


async def _react_feed(client, n: int) -> int:
    """Лайкнуть посты в каналах/группах, где состоит аккаунт (как живой юзер)."""
    done = 0
    try:
        async for d in client.iter_dialogs(limit=20):
            if done >= n:
                break
            ent = d.entity
            if not (getattr(ent, "broadcast", False) or getattr(ent, "megagroup", False)):
                continue
            try:
                async for m in client.iter_messages(ent, limit=6):
                    if not m.id:
                        continue
                    await client(SendReactionRequest(
                        peer=ent, msg_id=m.id,
                        reaction=[ReactionEmoji(emoticon=random.choice(LIKE_EMOJIS))],
                    ))
                    done += 1
                    print(f"  лайк в «{getattr(ent, 'title', '?')}»")
                    await asyncio.sleep(random.uniform(3.0, 9.0))
                    break
            except Exception:  # noqa: BLE001
                continue  # реакции могут быть выключены — идём дальше
    except Exception:  # noqa: BLE001
        pass
    return done


async def _setup_profile(client, acc: dict, force: bool = False) -> list[str]:
    """Оформление профиля: био, аватар и приватность (спрятать номер) из карточки.
    По умолчанию (force=False) — только пустое (прогрев, не перезатираем).
    force=True — поставить поверх существующего + применить приватность (кнопка
    «оформить сейчас»). Заполненный профиль + спрятанный номер реже флагают как спам.
    Возвращает список выполненных действий (для отчёта в интерфейсе)."""
    done: list[str] = []
    # имя профиля: tg_name (чистое «Имя Фамилия», без цифр) в приоритете — так
    # ставится по массовой «🎭 Личности». Если его нет — берём ярлык карточки
    # (ручной ввод), но не трогаем номера/плейсхолдеры вида «+7…» или «#12».
    full_name = (acc.get("tg_name") or "").strip() or (acc.get("label") or "").strip()
    try:
        if full_name and not full_name.startswith(("+", "#")):
            first, _, last = full_name.partition(" ")
            me = await client.get_me()
            if force or not (me.first_name or "").strip():
                from telethon.tl.functions.account import UpdateProfileRequest
                await client(UpdateProfileRequest(first_name=first[:64], last_name=last[:64] or ""))
                done.append("имя профиля")
                print(f"  профиль: поставил имя «{full_name}»")
    except Exception as e:  # noqa: BLE001
        print(f"  [name] {e}")
    # ник (@username): РАЗНЫЙ у каждого аккаунта и НЕ по шаблону «translit(имя)+цифры».
    # Раньше все ники строились от имени (@vasiliy…), и 13 тёзок давали 13 однотипных
    # ников — по этому Telegram и вычислил ферму 31.12. Теперь основа, разделитель и
    # хвост расходятся по парку (make_varied_username), а повтор внутри парка исключаем
    # по used_usernames_in_park. Ставим только явным оформлением и только если ника
    # ещё нет ИЛИ он явно ботский/от продавца (не совпадает ни с именем, ни с фамилией).
    if force:
        try:
            me = await client.get_me()
            from channels.ru_names import (_name_only, _translit_initial,
                                           make_varied_username,
                                           used_usernames_in_park, translit)
            cur = (me.username or "").strip().lower()
            want = (translit(_name_only(full_name, "")) or "").lower() if full_name else ""
            surn = (translit((full_name or "").split()[-1]) or "").lower() \
                if len((full_name or "").split()) > 1 else ""
            ini = (_translit_initial(full_name) or "").lower()
            # Ник уже «про этого человека» (содержит имя, фамилию или инициал+фамилию) —
            # не трогаем, прижившийся ник менять незачем. Пустой или чужой — переставляем.
            personal = bool(cur) and (
                (want and want in cur) or (surn and surn in cur)
                or (ini and surn and cur.startswith(ini) and surn in cur))
            if full_name and not personal:
                from telethon.tl.functions.account import CheckUsernameRequest, UpdateUsernameRequest
                with database.get_conn() as conn:
                    park_taken = used_usernames_in_park(conn)
                # несколько НЕПОХОЖИХ кандидатов от одного зерна — перебираем, пока
                # Telegram не подтвердит свободный; каждый уже уникален по парку
                candidates: list[str] = []
                seen: set[str] = set()
                for _ in range(8):
                    c = make_varied_username(full_name, acc.get("phone"), acc["id"], park_taken)
                    if c and c.lower() not in seen:
                        seen.add(c.lower())
                        candidates.append(c)
                candidate = None
                for cand in candidates:
                    if len(cand) < 5:
                        continue
                    try:
                        if await client(CheckUsernameRequest(username=cand)):
                            candidate = cand
                            break
                    except Exception:  # noqa: BLE001 — занят/невалиден — следующий вариант
                        continue
                if candidate and candidate.lower() != cur:
                    await client(UpdateUsernameRequest(username=candidate))
                    done.append(f"ник @{candidate}")
                    print(f"  профиль: поставил ник @{candidate}")
                    with database.get_conn() as conn:
                        conn.execute("UPDATE accounts SET username=? WHERE id=?", (candidate, acc["id"]))
        except Exception as e:  # noqa: BLE001
            print(f"  [username] {e}")
    # био из описания агента
    try:
        about = (acc.get("description") or "").strip()[:70]
        if about:
            full = await client(functions.users.GetFullUserRequest("me"))
            if force or not getattr(full.full_user, "about", None):
                from telethon.tl.functions.account import UpdateProfileRequest
                await client(UpdateProfileRequest(about=about))
                done.append("описание")
                print("  профиль: заполнил bio")
    except Exception as e:  # noqa: BLE001
        print(f"  [bio] {e}")
    # аватар из загруженного в карточке агента файла
    try:
        if acc.get("avatar"):
            from pathlib import Path
            p = Path(config.DB_PATH).parent / "avatars" / acc["avatar"]
            if p.exists():
                # При force СНАЧАЛА сносим ВСЕ старые фото — иначе на аккаунте копится
                # мешанина из разных людей (Telegram добавляет новое поверх старых, а
                # не заменяет). Должно остаться ровно одно согласованное лицо.
                if force:
                    try:
                        old = await client.get_profile_photos("me")
                        if old:
                            from telethon.tl.functions.photos import DeletePhotosRequest
                            await client(DeletePhotosRequest(id=list(old)))
                            done.append(f"снял старых фото ({len(old)})")
                            print(f"  профиль: удалил {len(old)} старых фото")
                    except Exception as e:  # noqa: BLE001
                        print(f"  [avatar/del] {e}")
                existing = await client.get_profile_photos("me", limit=1)
                if force or not existing:
                    from telethon.tl.functions.photos import UploadProfilePhotoRequest
                    f = await client.upload_file(str(p))
                    await client(UploadProfilePhotoRequest(file=f))
                    done.append("аватар")
                    print("  профиль: поставил аватар")
    except Exception as e:  # noqa: BLE001
        print(f"  [avatar] {e}")
    # Приватность (спрятать номер + защита от репортов) — ставим ОДИН РАЗ на аккаунт,
    # а не при каждом подключении.
    #
    # Раньше apply_privacy вызывался безусловно, а это 5 запросов SetPrivacy. Перед
    # КАЖДЫМ заходом рассылки _setup_profile вызывается для каждого отправителя — и
    # восемь номеров тратили 40 служебных обращений к Telegram ещё до первого письма.
    # Telegram считает не письма, а действия: отсюда PeerFlood на первом же контакте
    # (18.09, кампания 9407 — Антон419 словил флуд, отправив одно сообщение).
    #
    # Настройки приватности в Telegram постоянны: выставленные однажды, они не
    # слетают. Повторная установка тех же значений ничего не меняет, но расходует
    # лимит. Отмечаем в accounts.notes факт установки и больше не трогаем; кнопка
    # «оформить сейчас» (force=True) по-прежнему применяет их принудительно.
    acc_id = acc.get("id")
    already = False
    if acc_id and not force:
        try:
            from db import database as _db
            with _db.get_conn() as _c:
                r = _c.execute("SELECT COALESCE(notes,'') n FROM accounts WHERE id=?",
                               (acc_id,)).fetchone()
            already = bool(r and "[privacy-set]" in (r["n"] or ""))
        except Exception:  # noqa: BLE001 — не смогли прочитать: ставим, как раньше
            already = False
    if not already:
        try:
            from channels.privacy import apply_privacy
            if await apply_privacy(client):
                done.append("🔒 приватность (номер спрятан)")
                if acc_id:
                    try:
                        from db import database as _db
                        with _db.get_conn() as _c:
                            _c.execute(
                                "UPDATE accounts SET notes=COALESCE(notes,'')||' [privacy-set]' "
                                "WHERE id=? AND COALESCE(notes,'') NOT LIKE '%[privacy-set]%'",
                                (acc_id,))
                    except Exception:  # noqa: BLE001 — отметка не критична
                        pass
        except Exception as e:  # noqa: BLE001
            print(f"  [privacy] {e}")
    return done


async def _view_stories(client, n: int, account_id: int | None = None) -> int:
    """Посмотреть и «прочитать» сторис из ленты (ещё живее). Best-effort —
    если версия Telethon без stories API, тихо пропускаем."""
    if n <= 0:
        return 0
    try:
        from telethon.tl.functions.stories import GetPeerStoriesRequest, ReadStoriesRequest
        from telethon.tl.functions.stories import SendReactionRequest as StoryReactionRequest
        from telethon.tl.functions.contacts import AddContactRequest
        from telethon.tl.types import User
    except Exception:  # noqa: BLE001
        return 0
    done = 0
    like_chance = _story_like_chance(account_id)
    try:
        async for d in client.iter_dialogs(limit=25):
            if done >= n:
                break
            try:
                # Сториз групп/каналов не является личным знакомством. В личную
                # книжку кладём только реальных пользователей, уже видимых в ленте.
                if not isinstance(d.entity, User):
                    continue
                res = await client(GetPeerStoriesRequest(peer=d.entity))
                items = getattr(getattr(res, "stories", None), "stories", None) or []
                if items:
                    await client(ReadStoriesRequest(peer=d.entity, max_id=max(s.id for s in items)))
                    who = getattr(d, "name", None) or getattr(d.entity, "username", None) or "?"
                    if account_id:
                        with database.get_conn() as conn:
                            database.log_activity(conn, account_id, "story_view", 1, who)
                    if random.random() < like_chance:
                        try:
                            await asyncio.sleep(random.uniform(1.5, 4.0))
                            await client(StoryReactionRequest(peer=d.entity, story_id=max(s.id for s in items),
                                                              reaction=ReactionEmoji(emoticon="❤")))
                            print(f"  лайк сторис «{who}»")
                            if account_id:
                                with database.get_conn() as conn:
                                    database.log_activity(conn, account_id, "story_like", 1, who)
                        except Exception:  # noqa: BLE001 — реакции на сторис могут быть закрыты
                            pass
                    if account_id:
                        name = " ".join(x for x in [getattr(d.entity, "first_name", ""),
                                                       getattr(d.entity, "last_name", "")] if x).strip()
                        # Telegram разрешает добавить уже известного пользователя
                        # в контакты без номера; номер не передаём и не раскрываем.
                        try:
                            await client(AddContactRequest(id=d.entity, first_name=getattr(d.entity, "first_name", "") or "Контакт",
                                                           last_name=getattr(d.entity, "last_name", "") or "", phone=""))
                            action = "contact_added"
                        except Exception:
                            action = "story_seen"
                        with database.get_conn() as conn:
                            contact_id = database.upsert_contact(conn, source="story_seen", tg_user_id=d.entity.id,
                                                                 username=getattr(d.entity, "username", None), name=name,
                                                                 tags="story_seen")
                            conn.execute(
                                "INSERT INTO account_story_contacts (account_id,tg_user_id,username,name,contact_id,last_story_at,last_action) "
                                "VALUES (?,?,?,?,?,datetime('now'),?) "
                                "ON CONFLICT(account_id,tg_user_id) DO UPDATE SET username=excluded.username, "
                                "name=excluded.name, contact_id=excluded.contact_id, last_story_at=datetime('now'), last_action=excluded.last_action",
                                (account_id, d.entity.id, getattr(d.entity, "username", None), name, contact_id, action),
                            )
                    done += 1
                    print(f"  смотрю сторис «{getattr(d.entity, 'title', getattr(d, 'name', '?'))}»")
                    await asyncio.sleep(random.uniform(2.0, 6.0))
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        pass
    return done


async def _send_chatter(client, ent, n: int, label: str = "") -> int:
    sent = 0
    for _ in range(n):
        msg = random.choice(CHATTER)
        try:
            async with client.action(ent, "typing"):
                await asyncio.sleep(random.uniform(1.0, 3.0))
            await client.send_message(ent, msg)
            sent += 1
            print(f"  -> {label}: {msg}")
        except FloodWaitError as e:
            print(f"  [floodwait] {e.seconds}с"); await asyncio.sleep(e.seconds + 5)
        except Exception as e:  # noqa: BLE001
            print(f"  [skip] {label}: {e}")
            break
        await asyncio.sleep(random.uniform(4.0, 12.0))
    return sent


# --------------------------------------------------------------------------- #
#  PING — быстрый тест отправки с основного аккаунта                           #
# --------------------------------------------------------------------------- #
async def ping(targets: list[str], n: int) -> None:
    client = _build_client()
    await client.start()
    me = await client.get_me()
    print(f"шлю с @{me.username or me.id} на {len(targets)} номер(ов), по {n} сообщ.")
    for t in targets:
        try:
            ent = await _resolve_target(client, t)
        except Exception as e:  # noqa: BLE001
            print(f"[skip] {t}: {e}")
            continue
        await _send_chatter(client, ent, n, label=t)
    await client.disconnect()
    print("готово (ping)")


# --------------------------------------------------------------------------- #
#  RUN — полный прогрев аккаунтов в статусе 'warming'                          #
# --------------------------------------------------------------------------- #
async def _ca_mix(client, acc: dict, stage: int) -> int:
    """АНТИ-БАН ОПЦИЯ (выкл по умолчанию): на поздних стадиях вплести немного
    реальных первых касаний ЦА по кампании аккаунта. Ramping: стадия5→1, 6→2, 7+→3.
    Шлёт от ПРОГРЕВАЕМОГО аккаунта (не с основного). Реальные люди — осознанно."""
    cap = min(max(stage - 4, 0), 3)
    if cap <= 0:
        return 0
    from channels.campaign_send import _add_tag, _audience, _greeting, _parts, _sender_name
    from channels.telegram import _resolve_entity, _send_parts
    with database.get_conn() as conn:
        camp = conn.execute(
            "SELECT c.* FROM campaigns c JOIN campaign_accounts ca ON ca.campaign_id=c.id "
            "WHERE ca.account_id=? AND (',' || REPLACE(c.channel,' ','') || ',') LIKE '%,telegram,%' AND IFNULL(c.message_template,'')<>'' "
            "ORDER BY c.id DESC LIMIT 1", (acc["id"],),
        ).fetchone()
    if not camp:
        return 0
    camp = dict(camp)
    # Тот же гейт, что и в рассылке: в ЦА-микс идут РЕАЛЬНЫЕ люди, и если в шаблоне
    # кампании лежит промпт, а не письмо, — прогрев не должен его разослать.
    from channels import opener_lint
    if opener_lint.severe(opener_lint.lint(camp["message_template"])):
        print(f"  [ca-mix] пропуск: у кампании #{camp['id']} в первом сообщении промпт, не текст")
        return 0
    rows = _audience(camp["id"], camp["audience_tag"], "telegram", cap, sender_id=acc["id"])
    sent = 0
    for row in rows:
        if sent >= cap:
            break
        name = _greeting(row)
        from channels.invite_links import link_for
        parts = _parts(camp["message_template"], name, row["agency"] or row["name"],
                       sender=_sender_name(acc), invite=link_for(acc["id"]))
        if not parts:
            break
        try:
            ent = await _resolve_entity(client, row)
            sent_ids = await _send_parts(client, ent, parts)
        except Exception as e:  # noqa: BLE001
            print(f"  [ca-mix skip {row['id']}] {e}")
            continue
        with database.get_conn() as conn:
            database.set_tg_user_id(conn, row["id"], int(ent.id))
            database.add_message(conn, row["id"], "out", "\n".join(parts), intent=None,
                                 tg_msg_ids=sent_ids)
            database.set_status(conn, row["id"], "messaged")
            conn.execute("UPDATE contacts SET tags=? WHERE id=?",
                         (_add_tag(row["tags"], f"кампания #{camp['id']}"), row["id"]))
            conn.execute("INSERT OR IGNORE INTO campaign_contacts (campaign_id, contact_id, account_id) "
                         "VALUES (?,?,?)", (camp["id"], row["id"], acc["id"]))
        sent += 1
        print(f"  [ca-mix {sent}/{cap}] -> {name or row['username']}")
        await asyncio.sleep(random.uniform(20, 60))
    return sent


# --------------------------------------------------------------------------- #
#  ТИХИЙ СТУК — короткое «Здравствуйте, Максим?» на время прогрева              #
# --------------------------------------------------------------------------- #
# Проверка «читает ли человек вообще», а не продажа. Молодой номер (до 14 дней) в
# холодную рассылку не допускается — он ловит PeerFlood на первом же полноценном
# письме (18-19.09 по 9407 так встали шесть номеров). Но короткий человеческий
# вопрос «Здравствуйте, Максим?» — это не рассылочный почерк: одно предложение,
# без ссылок, без оффера, без переносов строк. Такой стук Telegram не читает как
# спам, а мы узнаём, живой ли контакт и читает ли он личку.
#
# РОВНО ОДНО сообщение в сутки на аккаунт. Не «до одного» и не «одно за заход»:
# заходов прогрева в день несколько, и без суточного счёта номер разослал бы по
# числу заходов.
#
# Ответил — питч уходит ВТОРЫМ сообщением (KNOCK_PITCH ниже), уже по-человечески:
# человек откликнулся, значит пишем живому. Дальше диалог ведёт обычный агент
# кампании, как после любого первого касания.
KNOCK_HELLO = ("Добрый день", "Здравствуйте", "Приветствую", "Салют")

# Имени в базе нет у половины контактов (573 из 1073 по 9407). Молчать по ним —
# терять половину проверки, а «Здравствуйте?» без имени выглядит как бот. Поэтому
# для безымянных стук другой: называем общий контекст (пересеклись в крымских
# чатах) и спрашиваем, как обращаться. Вопрос про имя человек воспринимает как
# нормальное начало разговора и отвечает охотнее, чем на «вам интересно?».
KNOCK_NONAME = (
    "Добрый день! Мы с вами пересекались в чатах по Крыму) Как могу к вам обращаться?",
    "Здравствуйте! Кажется, мы с вами в одних крымских чатах) Как к вам обращаться?",
    "Приветствую! Мы с вами в чатах по Крыму пересекаемся) Как вас зовут?",
)

# Второе сообщение — уходит ТОЛЬКО тому, кто ответил на стук. Текст Василия
# (22.09.2026): знакомство через комментарии + вопрос про сообщество и землю.
KNOCK_PITCH = (
    "Обратил внимание на вас в комментариях в крымских каналах — "
    "значит, тема Крыма вам близка 🙂\n"
    "Вам интересно участие в сообществе, где у каждого участника своя земля "
    "1-2 га в шаговой доступности к морю в Крыму, с миндальным садом, который "
    "при этом приносит доход от 1,5 млн рублей в год?"
)


def personal_knock_pitch(contact_id: int) -> str:
    """Питч после ответа на стук, первая фраза — от профиля человека.

    KNOCK_PITCH начинается одинаково для всех: «Обратил внимание на вас в
    комментариях в крымских каналах». Если в досье есть его описание или канал
    (channels/enrich_tg), первую фразу пишет модель — связывает тему человека с
    землёй у моря, как в удачном диалоге 30.09.2026 с путешественницей. Само
    предложение (вторая строка) остаётся дословным: цифры и формулировку оффера
    модели не доверяем. Профиль пустой или модель не ответила — общий текст."""
    head, offer = KNOCK_PITCH.split("\n", 1)
    with database.get_conn() as conn:
        row = conn.execute("SELECT name, person_name, bio, niche, interests, hook, offer "
                           "FROM contacts WHERE id=?", (contact_id,)).fetchone()
    if not row:
        return KNOCK_PITCH
    facts = {k: row[k] for k in ("bio", "niche", "interests", "hook", "offer") if row[k]}
    if not facts:
        return KNOCK_PITCH
    try:
        from agent import llm
        line = llm.text(
            config.agent_model(),
            "Ты пишешь ОДНУ первую фразу личного сообщения в Telegram от живого человека. "
            "Собеседник только что ответил на наше «Здравствуйте». Следом за твоей фразой "
            "пойдёт вопрос: интересно ли участие в сообществе, где у каждого своя земля у "
            "моря в Крыму с миндальным садом, который приносит доход.\n"
            "Твоя фраза объясняет, почему пишем именно ему: простой факт о нём + короткая "
            "мысль, как это связано с землёй у моря. Образец, который сработал: «Вы "
            "описывали в канале, как путешествуете, и я подумал, что вам может быть "
            "интересна земля у моря, которая работает на вас, пока вы в дороге.» Ещё: «У "
            "вас свой салон, и я подумал, что вам может быть близка идея ещё одного "
            "актива, который работает без вашего участия.»\n"
            "Правила: утверждение, НЕ вопрос; до 170 знаков; на «вы»; не повторяй детали "
            "вопроса (миндаль, сад, доход, гектары): они идут следом; простые слова, без "
            "метафор, поэзии и оценок человека («ваша теплота», «вы цените свободу»); не "
            "пересказывай профиль; не пиши «изучил/посмотрел/видел ваш профиль»; без "
            "длинного тире, буквы «ё», кавычек и приветствия. Опирайся только на факты "
            "ниже. Если честной связи нет (например, только «люблю детей» или цитата) — "
            "ответь одним словом НЕТ.",
            [{"role": "user", "content": "Факты о человеке:\n" + "\n".join(
                f"{k}: {str(v)[:400]}" for k, v in facts.items())}],
            max_tokens=200, timeout=40,
        )
    except Exception as e:  # noqa: BLE001 — питч не должен ломаться из-за модели
        print(f"[стук] персональная фраза не получилась: {e}")
        return KNOCK_PITCH
    line = " ".join((line or "").split()).strip(" \"«»")
    if (not line or line.upper().startswith("НЕТ") or len(line) > 220
            or "профил" in line.lower() or "изучил" in line.lower()):
        return KNOCK_PITCH
    line = line.replace("—", ",").replace("ё", "е").replace("Ё", "Е")
    return f"{line}\n{offer}"


def _knock_text(row) -> str:
    """«Здравствуйте, Максим?» — приветствие плюс имя с вопросительным знаком.

    Имя берём тем же разбором ФИО, что и рассылка (_greeting), иначе на половине
    базы выходит «Викторович?» вместо «Максим?».

    Имени нет (половина базы, плюс организации и латиница) — шлём вариант из
    KNOCK_NONAME: общий контекст и вопрос «как могу к вам обращаться?». Пустую
    строку эта функция больше не возвращает — стук уходит всем.
    """
    from channels.campaign_send import _greeting
    from channels import fio
    # person_name — разобранное ФИО живого человека; name может оказаться названием
    # фирмы («Эталон недвижимость»), и тогда _greeting вернёт её первое слово.
    # «Добрый день, Эталон?» — мгновенный провал проверки, поэтому берём имя только
    # из person_name, а из name — лишь когда это узнаваемое русское имя.
    pn = (row["person_name"] or "").strip()
    name = (_greeting(row) or "").strip() if pn else ""
    if not name:
        cand = (row["name"] or "").strip().split()
        first_raw = cand[0] if cand else ""
        if first_raw and fio._is_known_first(first_raw):
            name = first_raw
    first = name.split()[0] if name else ""
    if not first or not first.isalpha() or len(first) < 3:
        return random.choice(KNOCK_NONAME)
    return f"{random.choice(KNOCK_HELLO)}, {first}?"


def _knock_sent_today(conn, acc_id: int) -> int:
    """Сколько стуков этот аккаунт уже отправил за сутки (UTC, как пишет БД)."""
    return conn.execute(
        "SELECT COUNT(*) c FROM campaign_contacts WHERE account_id=? "
        "AND knock_at IS NOT NULL AND date(knock_at)=date('now')", (acc_id,)
    ).fetchone()["c"]


async def _knock(client, acc: dict) -> int:
    """Один короткий стук от прогреваемого аккаунта. Возвращает 1, если отправлен."""
    from channels.campaign_send import _add_tag, _audience
    from channels.telegram import _resolve_entity

    with database.get_conn() as conn:
        if _knock_sent_today(conn, acc["id"]):
            return 0                      # суточная норма уже выбрана
        # Стук — холодное касание аудитории кампании, поэтому подчиняется её же
        # правилам: только запущенная кампания и только в её рабочие часы. Раньше
        # стук не смотрел ни на то, ни на другое: 01.10.2026 9413/9414/9415 стучались
        # людям ГГКрыма в 04:30 МСК, а пауза кампании (номера отлёживаются после
        # волны PeerFlood) не остановила бы холодные ЛС с этих же номеров.
        camp = conn.execute(
            "SELECT c.* FROM campaigns c "
            "JOIN campaign_accounts ca ON ca.campaign_id=c.id "
            "WHERE ca.account_id=? AND (',' || REPLACE(c.channel,' ','') || ',') LIKE '%,telegram,%' AND COALESCE(c.archived,0)=0 "
            "AND c.status='running' "
            "ORDER BY c.id DESC LIMIT 1", (acc["id"],),
        ).fetchone()
    if not camp:
        return 0
    with database.get_conn() as conn:
        if not database.outreach_open_anywhere(conn, camp):
            return 0
    # Берём с запасом: часть контактов не отрезолвится в Telegram. Только свои для
    # номера: знакомый, закреплённый за другим номером, получит стук оттуда.
    rows = _audience(camp["id"], camp["audience_tag"], "telegram", 12, sender_id=acc["id"])
    # Свой стук кампании важнее общего: общий без имени говорит про «чаты по Крыму»,
    # а «ИИ‑Прорыв» стучится знакомым Василия с его же номеров.
    from channels.campaign_send import (_book_label, _contact_first_name, _greeting,
                                        _own_knock_parts, own_knock_template)
    own = own_knock_template(dict(camp))
    for row in rows:
        if not database.outreach_allowed(camp, database.contact_tz(row)):
            continue                      # у человека сейчас не рабочее время
        try:
            ent = await _resolve_entity(client, row)
            if own:
                with database.get_conn() as conn:   # «lead» в карточке → подпись из книжки
                    database.adopt_book_name(conn, row["id"], _book_label(ent))
                name = (_greeting(row) or "").strip() if (row["person_name"] or "").strip() else ""
                text = _own_knock_parts(own, name or _contact_first_name(ent))[0]
            else:
                text = _knock_text(row)
            msg = await client.send_message(ent, text)
        except Exception as e:  # noqa: BLE001
            print(f"  [стук skip {row['id']}] {e}")
            continue
        with database.get_conn() as conn:
            database.set_tg_user_id(conn, row["id"], int(ent.id))
            database.add_message(conn, row["id"], "out", text, intent=None, account_id=acc["id"],
                                 tg_msg_ids=[int(msg.id)] if msg else None)
            # Статус НЕ трогаем: стук — не первое касание кампании, человек ещё
            # ничего о проекте не услышал. Пометим контакт как «постучались»,
            # чтобы рассылка не написала ему заново своё первое сообщение.
            conn.execute("UPDATE contacts SET tags=? WHERE id=?",
                         (_add_tag(row["tags"], "стук"), row["id"]))
            # sent_at — ЯВНО NULL: у колонки DEFAULT datetime('now'), и без этого стук
            # выглядел как полноценная отправка. _audience отсеивает стукнутых по
            # «knock_at есть, sent_at пуст» — с заполненным sent_at человек оставался
            # в очереди, и 26-28.09 Гога (#17812) получил 82 «Здравствуйте, Гога?».
            conn.execute(
                "INSERT INTO campaign_contacts (campaign_id, contact_id, account_id, sent_at, knock_at) "
                "VALUES (?,?,?,NULL,datetime('now')) "
                "ON CONFLICT(campaign_id, contact_id) DO UPDATE SET "
                "account_id=excluded.account_id, knock_at=excluded.knock_at",
                (camp["id"], row["id"], acc["id"]))
        print(f"  [стук] -> {text}")
        return 1
    return 0


def _log_online_time(acc_id: int, since: float | None, src: str) -> None:
    """Сколько секунд аккаунт провёл в сети за этот заход — для отчёта по активности."""
    if since is None:
        return
    try:
        with database.get_conn() as conn:
            database.log_activity(conn, acc_id, "online_sec", int(time.monotonic() - since), src=src)
    except Exception as e:  # noqa: BLE001 — статистика не должна ронять прогрев
        print(f"  [#{acc_id}] время в сети не записано: {e}")


async def _warm_one(acc, anchors, peers, ca_mix: bool = False, knock: bool = False) -> None:
    """Обёртка: гарантирует, что клиент закроется, чем бы ни кончилась ступень.

    Тело прогрева — ~90 строк сетевых вызовов (вступления, реакции, ЛС), и любой из них
    может бросить (FloodWait, обрыв прокси, отозванная сессия). Вызывающий цикл ошибку
    ловит и идёт к следующему аккаунту, но клиент оставался жить с висящими
    _send_loop/_recv_loop. На 50 прогреваемых аккаунтах это заметная утечка.
    """
    client = build_client(StringSession(acc["tg_session"]), acc["proxy"],
                          acc.get("api_id"), acc.get("api_hash"))
    try:
        await _warm_one_body(client, acc, anchors, peers, ca_mix, knock)
    finally:
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            pass
        _log_online_time(acc["id"], getattr(client, "_axiom_online_at", None), "warmup")


async def _warm_one_body(client, acc, anchors, peers, ca_mix: bool = False,
                         knock: bool = False) -> None:
    await client.connect()
    if not await client.is_user_authorized():
        print(f"[skip #{acc['id']}] сессия не авторизована — перелогинь: python -m channels.account_login --id {acc['id']}")
        return
    stage = acc["warm_stage"] or 0
    today = datetime.utcnow().strftime("%Y-%m-%d")
    plan = WARM_PLAN.get(min(stage, max(WARM_PLAN)), WARM_PLAN[max(WARM_PLAN)])
    # ПРАВИЛО 4 (анти-ферма): у каждого номера свой разброс количеств на сутки,
    # чтобы соседи на одной ступени не делали идентичный набор действий.
    plan = _warm_jitter_plan(plan, acc["id"], today)
    # ОДНА СТУПЕНЬ — ОДИН ДЕНЬ. Планировщик заходит каждые warm_interval_min
    # (на сервере 6 ч), и раньше каждый заход поднимал ступень: 14 «дней» прогрева
    # проходились за 3,5 суток, после чего номер сразу писал незнакомцам и ловил
    # PeerFlood на первом же письме (9407, 24.09.2026). Теперь первый заход суток —
    # полный, со ступенью; остальные — «глянул ленту»: чтение и лайк, без вступлений,
    # переписки, стука и новой ступени. Частые короткие заходы — как у живого человека.
    last_day = str(acc.get("last_warm_at") or "")[:10]
    # Полный день = первый заход новой даты И личный «активный день» номера
    # (ПРАВИЛО 4: ~3 дня из 4, свой календарь у каждого — лестница у пачки не
    # идёт в ногу). Ступень 0 всегда полная: в первый заход оформляем профиль.
    full_day = stage == 0 or (
        last_day != today and _warm_active_day(acc["id"], today))
    if not full_day:
        plan = {"channels": 0, "msgs": 0, "react": min(1, plan.get("react", 0)),
                "read": max(2, plan.get("read", 6) // 3)}
        ca_mix = knock = False
    me = await client.get_me()
    def audit(text: str, kind: str | None = None, n: int = 1, detail: str | None = None) -> None:
        """Поштучный журнал для пульта: фактическое действие и его время. kind —
        вид действия для отчёта «Активность» (account_activity)."""
        with database.get_conn() as conn:
            database.add_event(conn, "warm_action", f"🌱 {acc.get('label') or acc['id']}",
                               text, level="info", account_id=acc["id"])
            if kind:
                database.log_activity(conn, acc["id"], kind, n, detail, src="warmup")
    print(f"[#{acc['id']} @{me.username or me.id}] стадия {stage}: каналы {plan['channels']}, "
          f"ЛС {plan['msgs']}, лайки {plan.get('react', 0)}, чтение {plan.get('read', 0)}")

    # 1) заходим в онлайн (живой пользователь открыл приложение)
    await _go_online(client)
    client._axiom_online_at = time.monotonic()
    audit("зашёл в Telegram онлайн", "online")
    await asyncio.sleep(random.uniform(2, 6))

    # на старте — оформляем профиль (bio/аватар), если пусто
    if stage == 0:
        await _setup_profile(client, acc)

    # Считаем, что реально сделали — для отчёта в карточке аккаунта («что делал сегодня»).
    joined = reads = reacts = stories = sent_total = 0

    # 2) вступаем в каналы (по плану, по чуть-чуть)
    for ch in random.sample(CHANNELS, min(plan["channels"], len(CHANNELS))):
        try:
            await client(JoinChannelRequest(ch))
            joined += 1
            audit(f"вступил в канал @{ch}", "join_channel", detail=f"@{ch}")
            print(f"  вступил в @{ch}")
        except Exception as e:  # noqa: BLE001
            print(f"  [канал @{ch}] {e}")
        await asyncio.sleep(random.uniform(5, 15))

    # 3) Со стадии 5 один слот чтения заменяем полезной проверкой публичного чата.
    # Это не дополнительная активность: вместо чтения своей ленты аккаунт читает
    # незнакомую группу — для Telegram поведение то же, а каталог наполняется.
    #
    # Верхней границы больше нет. Было «5–7», и аккаунт, перешагнувший 7-ю ступень,
    # переставал исследовать совсем: на 23.09 в прогреве 36 номеров, почти все выше
    # 7-й стадии, и очередь в 16 тысяч групп двигали единицы. Дневную квоту (1-2
    # группы) держит сам group_research._daily_budget, поэтому снятие потолка темп
    # не разгоняет — оно лишь возвращает в работу тех, кто просто дозревает.
    research = None
    if stage >= 5 and full_day:
        try:
            from channels import group_research
            research = await group_research.run_one(client, acc["id"])
        except Exception as exc:  # одна карточка не должна срывать весь прогрев
            print(f"  [исследование] пропущено: {type(exc).__name__}: {exc}")
    reads = await _read_feed(client, max(0, plan.get("read", 8) - (1 if research else 0)))
    if reads:
        audit(f"прочитал ленту: {reads} чатов", "read", reads)

    # 4) лайкаем посты (реакции в каналах/группах)
    reacts = await _react_feed(client, plan.get("react", 0))
    if reacts:
        audit(f"поставил реакции: {reacts} постов", "react", reacts)

    # 4b) смотрим сторис из ленты (ещё живее)
    stories = await _view_stories(client, plan.get("react", 1), acc["id"])
    if stories:
        audit(f"посмотрел сторис: {stories}")

    # 5) лёгкая переписка со «своими» (якоря + другие прогреваемые) — только если по плану есть ЛС
    targets = [a for a in anchors] + [p for p in peers if p["id"] != acc["id"]]
    random.shuffle(targets)
    left = plan["msgs"]
    for t in targets:
        if left <= 0:
            break
        peer = t["username"] or t["phone"]
        if not peer:
            continue
        try:
            ent = await _resolve_target(client, peer)
        except Exception as e:  # noqa: BLE001
            print(f"  [цель {peer}] {e}")
            continue
        s = await _send_chatter(client, ent, 1, label=peer)
        if s:
            audit(f"написал своему аккаунту {peer}", "msg_own", s, detail=peer)
        left -= s
        sent_total += s

    # 6) опционально: вплести немного реальной ЦА (анти-бан, выкл по умолчанию)
    if ca_mix and stage >= 5:
        await _ca_mix(client, acc, stage)

    # 7) тихий стук: одно короткое «Здравствуйте, Максим?» в сутки. Работает с
    # первой же ступени — в этом и смысл, проверять читаемость базы, пока номер
    # дозревает до холодной рассылки. Ответившим питч уходит отдельно, из
    # channels.listener, а не отсюда.
    if knock:
        try:
            if await _knock(client, acc):
                audit("постучался в один контакт базы", "knock")
        except Exception as e:  # noqa: BLE001
            print(f"  [стук] пропуск: {e}")

    if not full_day:
        # Ступень за сегодня уже засчитана — отмечаем только сам заход.
        with database.get_conn() as conn:
            conn.execute("UPDATE accounts SET last_warm_at=datetime('now') WHERE id=?",
                         (acc["id"],))
        print(f"  лёгкий заход (ступень {stage} за сегодня уже есть): "
              f"лента {reads}, лайки {reacts}, сторис {stories}")
        return

    new_stage = stage + 1
    activate = new_stage >= READY_STAGE
    who = acc.get("label") or acc.get("phone") or f"#{acc['id']}"
    # Человекочитаемый отчёт «что сделал за прогон» — его показывает карточка аккаунта,
    # чтобы было видно: прогрев реально работал, а не «нажал кнопку и тишина».
    parts = []
    if joined:      parts.append(f"вступил в {joined} канал(а)")
    if reads:       parts.append(f"прочитал ленту ({reads})")
    if reacts:      parts.append(f"лайкнул {reacts}")
    if stories:     parts.append(f"глянул {stories} сторис")
    if sent_total:  parts.append(f"написал {sent_total} сообщ.")
    if research:    parts.append(f"исследовал чат #{research['chat_id']} ({research['status']})")
    summary = ", ".join(parts) if parts else "зашёл онлайн (без активных действий в этот раз)"
    with database.get_conn() as conn:
        database.bump_warm(conn, acc["id"], new_stage, activate=activate)
        database.add_event(conn, "warm_run", f"🌱 Прогрев: {who}",
                           f"стадия {stage}→{new_stage}: {summary}",
                           level="info", account_id=acc["id"])
        if activate:
            database.add_event(conn, "warm_ready", f"🌡 Аккаунт прогрет: {who}",
                               "переведён в «активен» — можно ставить в рассылку",
                               level="good", account_id=acc["id"])
    print(f"  стадия → {new_stage} · {summary}{' · ГОТОВ (active)' if activate else ''}")
    # disconnect делает обёртка _warm_one (finally) — здесь он больше не нужен


# Продолжения диалога: третья и четвёртая реплики. Живая переписка редко
# обрывается ровно на «вопрос — ответ»; но и тянуться бесконечно не должна.
UPKEEP_TAILS = [
    ("понял тебя)", "ага"),
    ("ну ок, тогда спишемся", "давай) на связи"),
    ("ясно) удачи там", "спасибо, и тебе"),
    ("а, ну норм тогда", "ну да)"),
    ("понятно) ладно, не буду отвлекать", "да не, всё норм) пиши если что"),
    ("окей, добро", "ага, до связи"),
    ("хорошо) тогда до завтра", "давай, хорошего вечера"),
    ("вот и отлично", "ну а что) всё путём"),
]

# Как часто диалог идёт дальше второй реплики и как часто обрывается на первой.
UPKEEP_TAIL_CHANCE = 0.45      # шанс, что после ответа будет продолжение
UPKEEP_TAIL2_CHANCE = 0.40     # шанс четвёртой реплики, если была третья
UPKEEP_NOREPLY_CHANCE = 0.18   # шанс, что собеседник просто не ответит


def _build_chain() -> list[str]:
    """Реплики диалога по порядку: чётные от первого номера, нечётные от второго.

    Длина случайная. Иногда это одна фраза без ответа — человек написал, второй
    не ответил, и это нормально: у живых людей так бывает постоянно, а у ботов
    никогда. Иногда четыре реплики с прощанием. Фиксированные пары «вопрос —
    ответ» во всех чатах подряд — такой же почерк, как одинаковое время выхода.
    """
    ask, reply = random.choice(UPKEEP_DIALOGS)
    if random.random() < UPKEEP_NOREPLY_CHANCE:
        return [ask]                       # написал и не дождался ответа
    chain = [ask, reply]
    if random.random() < UPKEEP_TAIL_CHANCE:
        tail_a, tail_b = random.choice(UPKEEP_TAILS)
        chain.append(tail_a)
        if random.random() < UPKEEP_TAIL2_CHANCE:
            chain.append(tail_b)
    return chain


async def _upkeep_pair(a: dict, b: dict) -> int:
    """Живой диалог между двумя своими номерами: a спрашивает, b отвечает.

    Отправку ведут ОБА клиента, поэтому в чате остаётся нормальная переписка.
    Холодных ЛС здесь нет: собеседник — свой же аккаунт, контакт уже знакомый,
    и PeerFlood такой трафик не считает.
    """
    from channels.telegram import build_client
    from telethon.sessions import StringSession
    # Живой диалог редко укладывается в ровные «вопрос — ответ»: иногда это
    # четыре реплики, иногда человек не отвечает вовсе. Строим цепочку
    # переменной длины (_build_chain), а не фиксированную пару.
    chain = _build_chain()
    ca = build_client(StringSession(a["tg_session"]), a["proxy"],
                      a.get("api_id"), a.get("api_hash"))
    cb = build_client(StringSession(b["tg_session"]), b["proxy"],
                      b.get("api_id"), b.get("api_hash"))
    na = a.get("label") or f"#{a['id']}"
    nb = b.get("label") or f"#{b['id']}"
    sent = 0
    since = None
    try:
        await ca.start()
        await cb.start()
        since = time.monotonic()
        peer_b = b["username"] or b["phone"]
        peer_a = a["username"] or a["phone"]
        if not (peer_a and peer_b):
            return 0
        ent_b = await _resolve_target(ca, peer_b)
        ent_a = await _resolve_target(cb, peer_a)
        # Реплики идут по очереди: чётные от a, нечётные от b. Пауза перед
        # каждой — время «прочитал и печатает», и она тем длиннее, чем
        # длиннее сам текст: мгновенный ответ на длинную фразу читается
        # как бот.
        for idx, text in enumerate(chain):
            from_a = (idx % 2 == 0)
            client, ent = (ca, ent_b) if from_a else (cb, ent_a)
            who_from, who_to = (na, nb) if from_a else (nb, na)
            if idx:
                await asyncio.sleep(random.uniform(20, 110))
            async with client.action(ent, "typing"):
                await asyncio.sleep(min(6.0, 1.2 + len(text) / random.uniform(9, 16)))
            await client.send_message(ent, text)
            sent += 1
            print(f"  {who_from} -> {who_to}: {text}")
            with database.get_conn() as conn:
                database.log_activity(conn, (a if from_a else b)["id"], "msg_own", 1,
                                      f"{who_to} · {text}", src="chatter")
    except FloodWaitError as e:
        print(f"  [floodwait] {e.seconds}с — пару пропускаю")
    except Exception as e:  # noqa: BLE001
        print(f"  [пара {na}/{nb}] {e}")
    finally:
        for c in (ca, cb):
            try:
                await c.disconnect()
            except Exception:  # noqa: BLE001
                pass
        for acc in (a, b):
            _log_online_time(acc["id"], since, "chatter")
    return sent


def _msk_now():
    """Текущее время по Москве — в нём живут получатели и владелец."""
    import datetime as _dt
    try:
        from zoneinfo import ZoneInfo
        return _dt.datetime.now(ZoneInfo("Europe/Moscow"))
    except Exception:  # noqa: BLE001 — нет tzdata: сервер в UTC, МСК = +3
        return _dt.datetime.utcnow() + _dt.timedelta(hours=3)


# Окно, в котором люди переписываются. Ночью прогон не идёт вовсе.
UPKEEP_HOURS = (9, 23)


def _upkeep_daytime() -> bool:
    return UPKEEP_HOURS[0] <= _msk_now().hour < UPKEEP_HOURS[1]


def _upkeep_due_now(acc: dict) -> bool:
    """Пришёл ли «личный час» этого номера.

    Раньше прогон брал всю команду разом: 23.09 в 22-23 часа ожили 34 номера
    подряд. Даже с разными сценариями это один почерк — десятки аккаунтов
    начинают переписку в одну и ту же минуту.

    Каждому номеру считаем СВОЙ час активности внутри дневного окна: хеш от id и
    даты, поэтому в пределах суток он стабилен (перезапуск не превращает график в
    лотерею), а изо дня в день сдвигается. Плюс номер выходит на связь не каждый
    день: примерно два дня из трёх, как обычный человек.
    """
    import hashlib
    now = _msk_now()
    seed = hashlib.sha256(f"{acc['id']}:{now.date().isoformat()}".encode()).digest()
    lo, hi = UPKEEP_HOURS
    my_hour = lo + seed[0] % (hi - lo)
    if seed[1] % 3 == 0:
        return False                      # сегодня этот номер молчит
    return now.hour >= my_hour            # его час настал (и позже — догоняем)


async def _upkeep_passive(acc: dict) -> bool:
    """Пассивная живость номера: онлайн, чтение ленты, лайки, сторис. Без ЛС.

    Возвращает True, если номер реально побывал в сети. По False вызывающий не
    ждёт «человеческую» паузу: за неудачным подключением ждать нечего, а эти
    паузы на мёртвых номерах съедали час прогона."""
    from channels.telegram import build_client
    from telethon.sessions import StringSession
    client = build_client(StringSession(acc["tg_session"]), acc["proxy"],
                          acc.get("api_id"), acc.get("api_hash"))
    who = acc.get("label") or f"#{acc['id']}"
    since = None
    try:
        # НЕ client.start(): на слетевшей сессии он спрашивает номер в консоли
        # («Please enter your phone… EOF»). connect + проверка авторизации.
        await client.connect()
        if not await client.is_user_authorized():
            print(f"  [{who}] пассив: сессия не авторизована — пропускаю")
            with database.get_conn() as conn:
                conn.execute("UPDATE accounts SET session_alive=0, session_checked_at=datetime('now'), "
                             "session_reason='upkeep: не авторизован' WHERE id=?", (acc["id"],))
            return False
        await _go_online(client)
        since = time.monotonic()
        # Исследование не заканчивается вместе с 14-й ступенью прогрева: аккаунт
        # остаётся в уже взятых группах и дальше спокойно пополняет свою долю
        # каталога. run_one сам держит дневную квоту, поэтому частый upkeep не
        # ускорит вступления сверх безопасного темпа.
        research = None
        try:
            from channels import group_research
            research = await group_research.run_one(client, acc["id"])
        except Exception as exc:  # один проблемный чат не отменяет обычную живость
            print(f"  [{who}] исследование: {type(exc).__name__}: {exc}")
        reads = await _read_feed(client, random.randint(*UPKEEP_READ))
        reacts = await _react_feed(client, random.randint(*UPKEEP_REACT))
        stories = await _view_stories(client, random.randint(1, 2), acc["id"])
        with database.get_conn() as conn:
            database.log_activity(conn, acc["id"], "online", 1, src="upkeep")
            database.log_activity(conn, acc["id"], "read", reads, src="upkeep")
            database.log_activity(conn, acc["id"], "react", reacts, src="upkeep")
        suffix = (f", исследовал #{research['chat_id']} ({research['status']})"
                  if research else "")
        print(f"  [{who}] прочитано {reads}, лайков {reacts}, сторис {stories}{suffix}")
        return True
    except Exception as e:  # noqa: BLE001
        print(f"  [{who}] пассив: {e}")
        return False
    finally:
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            pass
        _log_online_time(acc["id"], since, "upkeep")


async def run_upkeep(only_id: int | None = None) -> None:
    """Поддерживающий прогрев боевых номеров: очередь, пары, диалоги.

    Обычный run() трогает только status='warming' и, дойдя до 14-й стадии,
    забывает про аккаунт навсегда — этим и держится живость уже боевых.
    """
    database.init_db()
    # НОЧЬЮ НЕ ПИШЕМ. Прогон шёл каждые 6 часов по часам сервера, и 23.09 в 4-5 утра
    # по Москве одиннадцать номеров «переписывались» между собой. Живой человек в это
    # время спит; пачка личных сообщений среди ночи — готовый признак фермы, ради
    # борьбы с которым вся эта живость и существует. Ручной запуск (only_id) не
    # ограничиваем: оператор проверяет конкретный номер осознанно.
    # Ночью гасим только ПЕРЕПИСКУ между своими: личные сообщения в 4 утра —
    # почерк фермы. Пассивная часть (онлайн, лента, лайки) и исследование групп
    # ночью безопасны: это чтение, а не ЛС, и именно там наполняется каталог.
    # Раньше гейт стоял на входе и отменял прогон целиком — 24.09 из-за этого
    # за ночь не исследовано ни одной группы, хотя накануне их было 87.
    night = only_id is None and not _upkeep_daytime()
    with database.get_conn() as conn:
        accs = [dict(a) for a in database.upkeep_accounts(conn)]
    if only_id is not None:
        accs = [a for a in accs if a["id"] == only_id]
        if not accs:
            print(f"аккаунт #{only_id} не годится: нужен active + сессия + живой прокси")
            return
    if not accs:
        print("нет боевых аккаунтов для поддержки (нужен active + сессия + живой прокси)")
        return

    # Очередь: первыми идут те, кого дольше всех не трогали. Так каждый номер
    # выходит на связь раз в несколько дней, а не каждый прогон.
    accs.sort(key=lambda a: (a.get("last_upkeep_at") or ""))
    take = max(2, int(len(accs) * UPKEEP_SHARE)) if only_id is None else len(accs)
    # ОТПРАВИТЕЛИ ИДУТ ВНЕ ОЧЕРЕДИ. Доля 25% от всех боевых означала, что конкретный
    # номер получает поддержку раз в четыре дня. Для аккаунта, который каждый день
    # пишет незнакомцам, это и есть почерк бота: исходящие холодные есть, а живой
    # активности между ними нет. 22.09 так слегли все восемь отправителей 9407 —
    # PeerFlood за три часа, при том что у каждого свой прокси и лимит 2/сутки.
    # Поэтому тех, кто реально в команде запущенных кампаний, берём КАЖДЫЙ прогон
    # и сверх общей доли: им живость нужнее всех.
    if only_id is None:
        with database.get_conn() as conn:
            senders = {r["account_id"] for r in conn.execute(
                "SELECT DISTINCT ca.account_id FROM campaign_accounts ca "
                "JOIN campaigns c ON c.id = ca.campaign_id "
                "WHERE c.status='running' AND COALESCE(c.archived,0)=0")}
        hot = [a for a in accs if a["id"] in senders]
        rest = [a for a in accs if a["id"] not in senders]
        batch = hot + rest[:max(0, take - len(hot))]
        # Каждый номер выходит на связь в СВОЙ час дня, а не вся команда разом.
        # Без этого 23.09 в 22-23 часа ожили 34 аккаунта подряд — для Telegram это
        # один почерк, сколько бы разных сценариев внутри ни было.
        batch = batch if night else [a for a in batch if _upkeep_due_now(a)]
        if not batch:
            print("поддержка: сейчас ничей «личный час» не наступил — прогон пропускаю")
            return
    else:
        batch = accs[:take]
    print(f"поддержка: {len(batch)} из {len(accs)} боевых "
          f"(очередь по давности, доля {int(UPKEEP_SHARE * 100)}%)")

    # Разбиваем на пары для диалогов; кому пары не хватило — только пассив.
    #
    # UPKEEP_SKIP касается ТОЛЬКО переписки между своими: живой человек пишет не
    # каждый день, и часть номеров в этот раз молчит. Но «молчит» здесь никогда не
    # значило «выпал из прогона»: пропущенные всё равно идут в silent и проходят
    # _upkeep_passive — онлайн, лента, лайки и исследование одной группы. Именно
    # там вызывается group_research, поэтому каталог наполняют все боевые каждый
    # заход, а не четверть из них.
    if night:
        pool, silent = [], list(batch)
        print("поддержка: ночь по Москве — только лента, лайки и группы, без ЛС")
    else:
        pool = [a for a in batch if not (random.random() < UPKEEP_SKIP)]
        silent = [a for a in batch if a not in pool]
    random.shuffle(pool)
    pairs = [(pool[i], pool[i + 1]) for i in range(0, len(pool) - 1, 2)]
    if len(pool) % 2:
        silent.append(pool[-1])

    t0 = time.monotonic()
    over = lambda: only_id is None and time.monotonic() - t0 > UPKEEP_RUN_BUDGET_SEC  # noqa: E731
    for a, b in pairs:
        if over():
            print("время поддержки вышло — остаток возьмёт следующий заход")
            break
        # Обе стороны сначала ведут себя как люди: полистали ленту, полайкали.
        await _upkeep_passive(a)
        await _upkeep_passive(b)
        await _upkeep_pair(a, b)
        with database.get_conn() as conn:
            conn.execute("UPDATE accounts SET last_upkeep_at=datetime('now') "
                         "WHERE id IN (?,?)", (a["id"], b["id"]))
        await asyncio.sleep(random.uniform(60, 240))

    for acc in silent:
        if over():
            print("время поддержки вышло — остаток возьмёт следующий заход")
            break
        ok = await _upkeep_passive(acc)
        with database.get_conn() as conn:
            conn.execute("UPDATE accounts SET last_upkeep_at=datetime('now') WHERE id=?",
                         (acc["id"],))
        if ok:   # пауза нужна только между живыми заходами в сеть
            await asyncio.sleep(random.uniform(30, 120))

    print(f"поддержка закончена: диалогов {len(pairs)}, "
          f"только пассив {len(silent)}")


async def run(only_id: int | None = None) -> None:
    database.init_db()
    # само-лечение прокси: проверяем прокси прогреваемых и битые заменяем на живые
    # бесплатные из пула — чтобы прогрев не коннектился через мёртвый/мусорный IP
    # (иначе застревает на ступени). Сбой лечения не должен ронять прогрев.
    try:
        from channels import proxy_pool
        ids = [only_id] if only_id is not None else None
        await proxy_pool.heal(ids=ids, warming_only=True)
    except Exception as e:  # noqa: BLE001
        print(f"[warmup] авто-лечение прокси пропущено: {e}")
    with database.get_conn() as conn:
        accs = [dict(a) for a in database.warming_accounts(conn)]
        anchors = [dict(a) for a in database.warm_anchors(conn)]
        ca_mix = database.get_setting(conn, "warm_ca_mix", "off") == "on"
        knock = database.get_setting(conn, "warm_knock", "off") == "on"
    if only_id is not None:
        accs = [a for a in accs if a["id"] == only_id]
        if not accs:
            print(f"аккаунт #{only_id} не годится для прогрева: нужен статус 'прогрев', "
                  f"авторизованная сессия (TG ✓) И назначенный НЕ мёртвый прокси (проверь в колонке "
                  f"«Прокси» — без прокси не греем, чтобы не светить Telegram общим IP пачки аккаунтов).")
            return
    if not accs:
        print("нет готовых к прогреву аккаунтов: нужен статус 'прогрев' + сессия + живой прокси "
              "у каждого. Разда́й прокси (кнопка «🆓 Бесплатный прокси» или «🌐 Раздать прокси»), "
              "потом запускай прогрев.")
        return
    print(f"прогреваю {len(accs)} аккаунт(ов); якорей-получателей: {len(anchors)}; "
          f"ЦА-микс: {'вкл' if ca_mix else 'выкл'}; тихий стук: {'вкл' if knock else 'выкл'}")
    accs.sort(key=lambda a: a.get("last_warm_at") or "")
    t0 = time.monotonic()
    for i, acc in enumerate(accs):
        if only_id is None and time.monotonic() - t0 > WARM_RUN_BUDGET_SEC:
            print(f"время прогона вышло: осталось {len(accs) - i} — их возьмёт следующий заход")
            break
        try:
            await _warm_one(acc, anchors, accs, ca_mix=ca_mix, knock=knock)
        except Exception as e:  # noqa: BLE001
            from channels.antiban import classify_error
            cat = classify_error(e)
            if cat == "ban":
                print(f"[#{acc['id']}] ⛔ забанен/деактивирован во время прогрева ({e}) — статус banned")
                with database.get_conn() as conn:
                    conn.execute("UPDATE accounts SET status='banned' WHERE id=?", (acc["id"],))
                    database.add_event(conn, "account_banned",
                                       f"⛔ Аккаунт «{acc.get('label') or acc['id']}» забанен при прогреве",
                                       f"Telegram: {e}", level="bad", account_id=acc["id"])
            elif cat == "session_revoked":
                # номер жив, отозвана только сессия — не banned, просто пометить и перелогинить
                print(f"[#{acc['id']}] 🔴 сессия отозвана при прогреве ({e}) — нужен перелогин")
                with database.get_conn() as conn:
                    conn.execute("UPDATE accounts SET session_alive=0, session_state='revoked', "
                                "session_reason=? WHERE id=?", (str(e)[:200], acc["id"]))
            else:
                print(f"[fail #{acc['id']}] {e}")
        await asyncio.sleep(random.uniform(8, 20))
    print("прогрев за этот заход завершён")


def main() -> None:
    p = argparse.ArgumentParser(description="Прогрев Telegram-аккаунтов AXIOM")
    p.add_argument("--ping", help="тест: номера/юзернеймы через запятую, кому слать с основного аккаунта")
    p.add_argument("--n", type=int, default=3, help="сколько сообщений на цель в режиме --ping")
    p.add_argument("--run", action="store_true", help="полный прогрев аккаунтов в статусе 'warming'")
    p.add_argument("--id", type=int, help="прогреть только один аккаунт по id (для теста из пульта)")
    p.add_argument("--upkeep", action="store_true",
                   help="поддерживающий прогрев БОЕВЫХ (active) номеров: пары, диалоги, живость")
    args = p.parse_args()
    if args.ping:
        targets = [t.strip() for t in args.ping.split(",") if t.strip()]
        asyncio.run(ping(targets, args.n))
    elif args.upkeep:
        asyncio.run(run_upkeep(only_id=args.id))
    elif args.run or args.id:
        asyncio.run(run(only_id=args.id))
    else:
        p.print_help()


if __name__ == "__main__":
    main()
