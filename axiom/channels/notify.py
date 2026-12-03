"""Уведомление владельца в личку Telegram, когда агент договорился о встрече.

ЗАЧЕМ. Встреча и так видна в колокольчике пульта, но туда нужно зайти и посмотреть.
Гораздо надёжнее долетает то, что упало прямо в личку Telegram — там оператор и так
весь день. Шлёт один из аккаунтов (обычно «родной» личный — назначается в пульте),
обычным сообщением через Telethon, а не через бота — выглядит как обычная личка,
не служебное уведомление.

Настройка — пульт → Аккаунты → «уведомляет о встречах» (кому назначить отправителем)
+ поле «получатель уведомлений» (телефон/@ник, куда слать). Хранится в app_settings
под ключами notify_sender_account_id / notify_owner_target. Не настроено — молча
пропускаем: в отличие от listen_account_id здесь нет безопасного отката (слать
уведомление больше некому и незачем гадать получателя).
"""
from __future__ import annotations

import asyncio
import json

import config
from channels.telegram import client_for_account
from db import database

NOTIFY_SENDER_SETTING = "notify_sender_account_id"
NOTIFY_TARGET_SETTING = "notify_owner_target"


def _chat_link(contact_id: int) -> str:
    """Ссылка на РЕАЛЬНУЮ переписку (#chats/{id} → openThread), а не на карточку CRM
    (#dossier). Раньше уведомление вело в досье, а там нужно было ещё сообразить
    нажать «переписка» — оператору важнее всего сразу увидеть, о чём говорили."""
    base = (config.PUBLIC_URL or "").rstrip("/")
    return f"{base}/#chats/{contact_id}" if base else f"#chats/{contact_id}"


def _campaign_line(conn, campaign_id: int | None) -> str | None:
    """Строка «Кампания: «Имя» — ссылка» для уведомлений о лиде.

    Без неё владелец видел только контакт: при нескольких кампаниях сразу непонятно,
    на какое письмо человек откликнулся и каким сценарием с ним говорить дальше.
    Ссылка ведёт на экран кампании (#campaigns), а не на диалог — диалог даёт
    _chat_link отдельной строкой."""
    if not campaign_id:
        return None
    try:
        row = conn.execute("SELECT name FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
    except Exception:  # noqa: BLE001
        return None
    if not row:
        return None
    base = (config.PUBLIC_URL or "").rstrip("/")
    link = f"{base}/#campaigns/{campaign_id}" if base else f"#campaigns/{campaign_id}"
    return f"Кампания: «{row['name']}» → {link}"


def _phone_link(phone: str | None) -> str | None:
    """Номер как кликабельная ссылка Telegram: https://t.me/+79137876067 — открывает
    диалог с этим номером сразу, без ручного набора/копирования в поиск."""
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    return f"https://t.me/+{digits}" if digits else None


def _build_text(row, meeting_at: str | None, notes: str | None, zoom_link: str | None) -> str:
    who = (row["person_name"] or row["name"] or "контакт").strip()
    spec = (row["specialization"] or row["niche"] or "").strip()
    uname = f"@{row['username']}" if row["username"] else "без ника в TG"
    lines = [f"📅 Договорились о встрече: {who}"]
    if spec:
        lines.append(f"Чем занимается: {spec}")
    lines.append(f"TG: {uname}")
    phone_link = _phone_link(row["phone"])
    if phone_link:
        lines.append(f"Номер: {phone_link}")
    if meeting_at:
        lines.append(f"Время: {meeting_at}")
    if zoom_link:
        lines.append(f"Ссылка: {zoom_link}")
    if notes and notes.strip():
        lines.append(f"О чём говорили: {notes.strip()[:300]}")
    lines.append(_chat_link(row["id"]))
    return "\n".join(lines)


def _owner_route(conn, campaign_id: int | None) -> tuple[str | None, str | None]:
    """(sender_id, target) — сначала настройки САМОЙ кампании: разные кампании ведут
    разные люди, уведомление должно падать тому, кто эту встречу/лида ведёт. Пусто в
    кампании → общие настройки пульта. Добираем по отдельности: в кампании может быть
    задан только один из двух, терять из-за этого второй нельзя."""
    sender_id = target = None
    if campaign_id:
        c = conn.execute("SELECT notify_account_id, notify_target FROM campaigns "
                         "WHERE id=?", (campaign_id,)).fetchone()
        if c:
            sender_id = c["notify_account_id"]
            target = (c["notify_target"] or "").strip() or None
    sender_id = sender_id or database.get_setting(conn, NOTIFY_SENDER_SETTING)
    target = target or database.get_setting(conn, NOTIFY_TARGET_SETTING)
    return sender_id, target


def _targets(raw: str | None) -> list[str]:
    """Строка получателей → список. Разделители: запятая, точка с запятой, перенос.

    Получателей теперь МОЖЕТ БЫТЬ НЕСКОЛЬКО (два телефона, @ник и телефон и т.д.):
    один Telegram-аккаунт оператора может оказаться недоступен, а уведомление о
    согласии на встречу пропускать нельзя — цена промаха это пропущенная живая
    встреча."""
    if not raw:
        return []
    parts = [p.strip() for p in str(raw).replace(";", ",").replace("\n", ",").split(",")]
    return [p for p in parts if p]


def _sender_candidates(conn, preferred_id) -> list[int]:
    """Кем слать: сначала назначенный аккаунт, следом — РЕЗЕРВ из живых.

    ЗАЧЕМ РЕЗЕРВ. Отправитель был ровно один, и когда он умер (Василий610 сгорел с
    AuthKeyDuplicatedError), уведомления перестали доходить МОЛЧА — в коде только
    строчка в лог, который никто не читает. 24.08.2026 из-за этого пропущена живая
    встреча с Олегом Дьяконовым: агент договорился, а оператор не узнал.

    ПОРЯДОК: назначенный → явные резервные (настройка notify_backup_ids, оператор
    выбирает их сам) → служебные и родные → все прочие живые.

    Явный резерв нужен, потому что «любой живой» — это и боевой рассыльщик: уведомление
    владельцу уходило бы с номера, который в эту же минуту шлёт холодные сообщения
    незнакомым людям. Такой номер первым попадает под PeerFlood, и уведомление о лиде
    умирает вместе с ним. Служебные (acc_role='service') для того и заведены: они вне
    кампаний, их никто не жжёт рассылкой."""
    out: list[int] = []
    if preferred_id:
        try:
            out.append(int(preferred_id))
        except (TypeError, ValueError):
            pass
    for raw in (database.get_setting(conn, "notify_backup_ids", "") or "").split(","):
        raw = raw.strip()
        if raw.isdigit() and int(raw) not in out:
            out.append(int(raw))
    rows = conn.execute(
        "SELECT id FROM accounts WHERE session_alive=1 AND tg_session IS NOT NULL "
        "AND tg_session<>'' "
        # служебные и родные вперёд боевых: см. docstring
        "ORDER BY CASE WHEN COALESCE(acc_role,'')='service' THEN 0 "
        "              WHEN COALESCE(protected,0)=1 THEN 1 ELSE 2 END, id"
    ).fetchall()
    for r in rows:
        if r["id"] not in out:
            out.append(r["id"])
    return out


TG_MESSAGE_MAX = 4000   # у Telegram 4096; запас на разметку ссылок


def _split_message(text: str, limit: int = TG_MESSAGE_MAX) -> list[str]:
    """Длинный текст → части не длиннее limit, по границам строк. Сводка по
    кампаниям выросла за 4096 знаков, и с 03.10 Telegram отбивал её у пяти
    отправителей из шести («Message was too long»)."""
    parts: list[str] = []
    cur = ""
    for line in text.split("\n"):
        while len(line) > limit:            # одна строка длиннее лимита — режем её
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        cand = f"{cur}\n{line}" if cur else line
        if len(cand) > limit:
            parts.append(cur)
            cur = line
        else:
            cur = cand
    if cur.strip():
        parts.append(cur)
    return parts or [text]


async def _send_to_owner(sender_id, target: str, text: str, what: str, contact_id: int) -> None:
    """Доставка уведомления: перебираем отправителей, пока кто-то не отправит, и шлём
    ВСЕМ получателям. Успехом считается хотя бы одна доставка.

    Раньше здесь была ровно одна попытка одним аккаунтом: не авторизован — тихий
    выход. Теперь мёртвый отправитель просто уступает место следующему живому."""
    targets = _targets(target)
    if not targets:
        return
    with database.get_conn() as conn:
        senders = _sender_candidates(conn, sender_id)
    if not senders:
        print("[notify] нет ни одного живого аккаунта для отправки уведомления")
        return

    delivered: list[str] = []
    pending = list(targets)
    for acc_id in senders:
        if not pending:
            break
        try:
            client, _ = client_for_account(int(acc_id))
            await client.connect()
        except Exception as e:  # noqa: BLE001 — мёртвый/битый аккаунт: пробуем следующий
            print(f"[notify] аккаунт #{acc_id} не поднялся ({str(e)[:60]}) — беру следующий")
            continue
        try:
            if not await client.is_user_authorized():
                print(f"[notify] аккаунт #{acc_id} не авторизован — беру следующий")
                continue
            still: list[str] = []
            for t in pending:
                try:
                    for part in _split_message(text):
                        await client.send_message(t, part)
                    delivered.append(f"{t} (акк #{acc_id})")
                except Exception as e:  # noqa: BLE001 — этот получатель не вышел, копим на ретрай
                    print(f"[notify] «{t}» с акк #{acc_id} не вышло: {str(e)[:70]}")
                    still.append(t)
            pending = still
        finally:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass

    if delivered:
        print(f"[notify] владелец уведомлён: {what} (контакт #{contact_id}) → {', '.join(delivered)}")
    if pending:
        # Не молчим: если не дошло НИКОМУ — это ровно тот случай, который стоил
        # пропущенной встречи. Кладём тревогу в колокольчик пульта.
        print(f"[notify] НЕ ДОСТАВЛЕНО ни одному получателю: {', '.join(pending)}")
        try:
            with database.get_conn() as conn:
                database.add_event(
                    conn, "warn",
                    "🔴 Уведомление владельцу не доставлено",
                    f"«{what}» по контакту #{contact_id} не ушло получателям: "
                    f"{', '.join(pending)}. Проверь живость аккаунтов-отправителей "
                    f"и поле «получатель уведомлений» в «Аккаунтах».",
                    level="bad", contact_id=contact_id)
        except Exception:  # noqa: BLE001 — тревога не должна ронять основной поток
            pass


# Сколько последних реплик показывать владельцу дословно под пересказом.
BRIEF_TAIL = 4


def _dialog_brief(contact_id: int, campaign_id: int | None) -> list[str]:
    """Пересказ переписки для уведомления о лиде: суть в 2-4 строках и последние
    реплики дословно.

    14.10.2026 Василий: «когда приходит лид, нужно краткое содержание диалога: что
    бот сказал и как ответил лид, чтобы я понимал суть и контекст». Раньше в
    уведомлении была только последняя реплика человека, а «+» или «Жду конкретную
    информацию» без контекста ни о чём не говорят: перед звонком приходилось
    открывать пульт и читать всю переписку."""
    with database.get_conn() as conn:
        rows = database.get_history(conn, contact_id)
    msgs = [(r["direction"], (r["text"] or "").strip()) for r in rows if (r["text"] or "").strip()]
    if not msgs:
        return []
    who = {"in": "Лид", "out": "Мы"}
    transcript = "\n".join(f"{who.get(d, d)}: {t[:600]}" for d, t in msgs[-30:])
    out: list[str] = []
    try:
        from agent import llm
        summary = llm.text(
            config.agent_model(campaign_id),
            "Ты помогаешь владельцу быстро понять переписку перед звонком лиду. «Мы» — "
            "наш бот, «Лид» — человек. Перескажи суть в 2-4 коротких строках: что мы "
            "предложили и рассказали, что человек ответил и спросил, на чем "
            "остановились, что важно знать перед звонком (вопросы без ответа, "
            "сомнения, что он выбрал). Только факты из переписки, без вступлений, "
            "оценок и markdown.",
            [{"role": "user", "content": transcript}], max_tokens=300, timeout=30)
        if summary:
            out.append("📝 Суть диалога:\n" + summary.strip()[:900])
    except Exception as e:  # noqa: BLE001 — без пересказа уведомление всё равно уходит
        print(f"[notify] пересказ диалога не получился (контакт #{contact_id}): {e}")
    icon = {"in": "👤", "out": "🤖"}
    tail = "\n".join(f"{icon.get(d, '•')} {t[:250]}" for d, t in msgs[-BRIEF_TAIL:])
    out.append("💬 Последние реплики:\n" + tail)
    return out


async def notify_meeting(contact_id: int, meeting_at: str | None, notes: str | None,
                          zoom_link: str | None = None, campaign_id: int | None = None) -> None:
    """Лучшая попытка — сбой не должен ронять основной поток ответа агента, поэтому
    ничего не бросаем наружу, только логируем."""
    try:
        with database.get_conn() as conn:
            sender_id, target = _owner_route(conn, campaign_id)
            if not sender_id or not target:
                return  # не настроено — тихо пропускаем
            row = conn.execute(
                "SELECT id, name, person_name, username, phone, specialization, niche "
                "FROM contacts WHERE id=?", (contact_id,),
            ).fetchone()
        if not row:
            return
        text = _build_text(row, meeting_at, notes, zoom_link)
        brief = await asyncio.to_thread(_dialog_brief, contact_id, campaign_id)
        if brief:
            text += "\n\n" + "\n\n".join(brief)
        await _send_to_owner(sender_id, target, text, "договорились о встрече", contact_id)
    except Exception as e:  # noqa: BLE001 — вспомогательное уведомление, не должно ронять диалог
        print(f"[notify] сбой отправки владельцу: {e}")


async def notify_meeting_cancelled(contact_id: int, last_message: str | None,
                                   campaign_id: int | None = None) -> None:
    """Человек отменил назначенный созвон. Владелец уже получил «Договорились о
    встрече» со временем и без этого сообщения пришёл бы звонить впустую."""
    try:
        with database.get_conn() as conn:
            sender_id, target = _owner_route(conn, campaign_id)
            if not sender_id or not target:
                return  # не настроено — тихо пропускаем
            row = conn.execute("SELECT id, name, person_name, username FROM contacts WHERE id=?",
                               (contact_id,)).fetchone()
        if not row:
            return
        who = (row["person_name"] or row["name"] or "контакт").strip()
        lines = [f"❌ Созвон отменён: {who}"]
        if row["username"]:
            lines.append(f"TG: @{row['username']}")
        if last_message and last_message.strip():
            lines.append(f"Что написал: {last_message.strip()[:300]}")
        lines.append("Агент предложит другое время. Старое событие в календаре убери сам.")
        lines.append(_chat_link(row["id"]))
        await _send_to_owner(sender_id, target, "\n".join(lines), "созвон отменён", contact_id)
    except Exception as e:  # noqa: BLE001 — вспомогательное уведомление, не должно ронять диалог
        print(f"[notify] сбой отправки владельцу: {e}")


DAILY_REPORT_TARGET_SETTING = "daily_report_target"


async def send_daily_report() -> None:
    """Утренняя сводка по кампаниям в личку — название, всего в кампании, отправлено,
    ответило, выведено на КЭВ (созвон). Одним сообщением по всем активным кампаниям
    (архивные и черновики не в счёт — по ним отчитываться нечем)."""
    try:
        with database.get_conn() as conn:
            sender_id = database.get_setting(conn, NOTIFY_SENDER_SETTING)
            # Отдельная настройка получателя — по умолчанию @neiro_0001 (запрошено явно),
            # но не жёстко зашито: сменится получатель — правится тут же в app_settings.
            target = database.get_setting(conn, DAILY_REPORT_TARGET_SETTING, "@neiro_0001")
            if not sender_id or not target:
                print("[daily report] не настроен отправитель — см. пульт: «Аккаунты» → "
                      "«уведомляет о встречах»")
                return
            camps = conn.execute(
                "SELECT id, name, status, audience_tag, channel, tg_verified_only FROM campaigns "
                "WHERE archived=0 AND status != 'draft' ORDER BY id"
            ).fetchall()
            if not camps:
                return
            # Заголовок по времени суток: утром сводка отвечает на «что делать
            # сегодня», вечером — на «сработало ли». Один и тот же текст «на утро»
            # в 21:00 читался бы как вчерашний и сбивал бы с толку.
            from channels.antiban import msk_now
            hour = msk_now().hour
            head = ("📊 Сводка по кампаниям на утро" if hour < 15
                    else "📊 Итоги дня по кампаниям")
            lines = [head]
            ids = [c["id"] for c in camps]
            marks = ",".join("?" for _ in ids)
            tot = conn.execute(
                "SELECT DISTINCT c.id, c.lead_since, c.owner_contacted_at FROM contacts c "
                f"JOIN campaign_contacts cc ON cc.contact_id=c.id AND cc.campaign_id IN ({marks}) "
                "WHERE c.lead_since IS NOT NULL AND c.deleted_at IS NULL AND COALESCE(c.is_test,0)=0", ids).fetchall()
            today_start = conn.execute("SELECT date('now') d").fetchone()["d"]
            heat = {}
            for r in tot:
                h = database.lead_heat(r["lead_since"], r["owner_contacted_at"])
                heat[h] = heat.get(h, 0) + 1
            n_today = sum(1 for r in tot if (r["lead_since"] or "") >= today_start)
            lines.append(f"🔥 лиды (ушли тебе в ЛС): сегодня {n_today} · всего {len(tot)}")
            if tot:
                lines.append(f"⏱ ждут звонка: 🟢 {heat.get('green', 0)} · 🟡 {heat.get('yellow', 0)} · "
                             f"🔴 {heat.get('red', 0)} · ✅ связался: {heat.get('done', 0)}")
            # Подробный блок — только по идущим кампаниям: остановленные месяцами
            # давали одни нули и раздували сводку. Их лиды, ждущие звонка, остаются
            # в общем счётчике выше.
            for camp in camps:
                if camp["status"] != "running":
                    continue
                # Тот же расчёт, что у отчёта по одной кампании (кнопка «📤 Отчёт в ЛС»
                # и экран кампании) — не заводим второй, похожий, который потом
                # разъедется с первым.
                block = campaign_report_text(conn, camp["id"])
                if block:
                    lines.append("\n" + block.replace("📊 «", "🎯 «", 1))
            text = "\n".join(lines)
        await _send_to_owner(sender_id, target, text, "утренняя сводка", 0)
    except Exception as e:  # noqa: BLE001 — фоновый тик не должен ронять пульт
        print(f"[daily report] сбой: {e}")


def campaign_report_text(conn, cid: int) -> str | None:
    """Строка отчёта по ОДНОЙ кампании: работала ли сегодня/вчера, сколько отправлено
    за сегодня/неделю/всё время, ответы, КЭВ. Общая для показа на экране кампании
    (см. web/app.py: /api/campaign/{cid}/report) и для отправки в личку (см.
    send_campaign_report) — один расчёт, а не два похожих."""
    camp = conn.execute("SELECT id, name, audience_tag, channel, initial_audience_count, "
                        "start_accounts_count, start_account_ids FROM campaigns WHERE id=?",
                        (cid,)).fetchone()
    if not camp:
        return None
    camp_tag, camp_channel = camp["audience_tag"], camp["channel"]

    def sent_since(period_sql: str | None) -> int:
        where = "campaign_id=?" + (f" AND sent_at >= {period_sql}" if period_sql else "")
        return conn.execute(f"SELECT COUNT(*) c FROM campaign_contacts WHERE {where}", (cid,)).fetchone()["c"]

    total = sent_since(None)
    today = sent_since("date('now')")
    yesterday_only = conn.execute(
        "SELECT COUNT(*) c FROM campaign_contacts WHERE campaign_id=? "
        "AND sent_at >= date('now','-1 day') AND sent_at < date('now')", (cid,)
    ).fetchone()["c"]
    week = sent_since("date('now','-7 day')")

    # Число «базы на старте» — снапшот первого запуска. Для старых кампаний, где
    # снимка ещё не было, честный ближайший эквивалент: уже отправленные + оставшаяся
    # доступная аудитория (ниже left вычисляется по тем же правилам).

    def replied_since(period_sql: str | None) -> int:
        """Ответившие — по ПЕРВОМУ входящему в периоде, а не по любому.

        Иначе диалог, который человек начал неделю назад и продолжает отвечать
        сегодня, попадал бы в «ответили вчера» каждый день заново и завышал
        дневную цифру: за день интересны НОВЫЕ отклики, а не активность старых."""
        where = ""
        if period_sql:
            where = f" AND f.first_in >= {period_sql}"
        return conn.execute(
            "SELECT COUNT(*) c FROM ("
            "  SELECT m.contact_id, MIN(m.ts) first_in FROM messages m "
            "  JOIN campaign_contacts cc ON cc.contact_id=m.contact_id AND cc.campaign_id=? "
            "  WHERE m.direction='in' GROUP BY m.contact_id) f"
            f" WHERE 1=1{where}", (cid,)).fetchone()["c"]

    def kev_since(period_sql: str | None) -> int:
        """КЭВ за период — по дате ПОЯВЛЕНИЯ договорённости (created_at сделки), а не
        по meeting_at: встреча может стоять на следующей неделе, но договорились о
        ней вчера — в отчёт за вчера она и должна попасть."""
        where = f" AND d.created_at >= {period_sql}" if period_sql else ""
        return conn.execute(
            "SELECT COUNT(DISTINCT d.contact_id) c FROM deals d "
            "JOIN campaign_contacts cc ON cc.contact_id=d.contact_id AND cc.campaign_id=? "
            f"WHERE d.meeting_at IS NOT NULL{where}", (cid,)).fetchone()["c"]

    def leads_since(period_sql: str | None) -> int:
        """Согласившиеся (agent.Reply.hot → contacts.lead_since) за период.

        Это главная цифра кампании между «ответили» и «КЭВ»: человек сказал «да, пусть
        свяжется представитель». Раньше её в отчёте не было вовсе — лид жил только в
        разделе «Диалоги» и в уведомлении, которое легко пролистать, так что понять
        «сколько лидов дала кампания» можно было лишь пересчётом глазами."""
        where = f" AND c.lead_since >= {period_sql}" if period_sql else ""
        return conn.execute(
            "SELECT COUNT(DISTINCT c.id) n FROM contacts c "
            "JOIN campaign_contacts cc ON cc.contact_id=c.id AND cc.campaign_id=? "
            f"WHERE c.lead_since IS NOT NULL AND COALESCE(c.is_test,0)=0{where}", (cid,)).fetchone()["n"]

    def refused_since(period_sql: str | None) -> int:
        """Явные отказы по времени самого входящего сообщения.

        Статус контакта не хранит дату перехода, поэтому считаем по классификации
        ``not_interested`` в истории. DISTINCT не даёт одному человеку, который
        повторил отказ, раздуть цифру кампании.
        """
        where = f" AND m.ts >= {period_sql}" if period_sql else ""
        return conn.execute(
            "SELECT COUNT(DISTINCT m.contact_id) n FROM messages m "
            "JOIN campaign_contacts cc ON cc.contact_id=m.contact_id AND cc.campaign_id=? "
            f"WHERE m.direction='in' AND m.intent='not_interested'{where}", (cid,)
        ).fetchone()["n"]

    leads = leads_since(None)
    leads_today = leads_since("date('now')")
    leads_week = leads_since("date('now','-7 day')")
    leads_yest = conn.execute(
        "SELECT COUNT(DISTINCT c.id) n FROM contacts c "
        "JOIN campaign_contacts cc ON cc.contact_id=c.id AND cc.campaign_id=? "
        "WHERE c.lead_since >= date('now','-1 day') AND c.lead_since < date('now') "
        "AND COALESCE(c.is_test,0)=0",
        (cid,)).fetchone()["n"]

    refused = refused_since(None)
    refused_today = refused_since("date('now')")
    refused_week = refused_since("date('now','-7 day')")
    refused_yest = refused_since("date('now','-1 day') AND m.ts < date('now')")

    replied = replied_since(None)
    replied_today = replied_since("date('now')")
    replied_week = replied_since("date('now','-7 day')")
    replied_yest = conn.execute(
        "SELECT COUNT(*) c FROM ("
        "  SELECT m.contact_id, MIN(m.ts) first_in FROM messages m "
        "  JOIN campaign_contacts cc ON cc.contact_id=m.contact_id AND cc.campaign_id=? "
        "  WHERE m.direction='in' GROUP BY m.contact_id) f "
        "WHERE f.first_in >= date('now','-1 day') AND f.first_in < date('now')",
        (cid,)).fetchone()["c"]

    kev = kev_since(None)
    kev_today = kev_since("date('now')")
    kev_week = kev_since("date('now','-7 day')")
    kev_yest = conn.execute(
        "SELECT COUNT(DISTINCT d.contact_id) c FROM deals d "
        "JOIN campaign_contacts cc ON cc.contact_id=d.contact_id AND cc.campaign_id=? "
        "WHERE d.meeting_at IS NOT NULL AND d.created_at >= date('now','-1 day') "
        "AND d.created_at < date('now')", (cid,)).fetchone()["c"]

    # Дата старта — по ПЕРВОЙ фактической отправке, а не по campaigns.created_at:
    # кампанию заводят заранее, и «создана 17.07» при первой отправке 07.08 давало бы
    # неверный знаменатель в «сколько дней работаем». События campaign_start для этого
    # не годятся — лента чистится, а отправки в campaign_contacts лежат всегда.
    first_at = conn.execute(
        "SELECT MIN(sent_at) t FROM campaign_contacts WHERE campaign_id=?", (cid,)).fetchone()["t"]
    last_at = conn.execute(
        "SELECT MAX(sent_at) t FROM campaign_contacts WHERE campaign_id=?", (cid,)).fetchone()["t"]
    days = 0
    if first_at:
        d = conn.execute("SELECT CAST(julianday('now') - julianday(?) AS INT) d",
                         (first_at,)).fetchone()["d"]
        days = max(1, int(d or 0) + 1)          # день старта тоже считаем рабочим

    # Остаток базы — на сколько ещё хватит при текущем темпе.
    where_left, params_left = _audience_where_for_report(camp_tag, camp_channel, cid)
    left = conn.execute(f"SELECT COUNT(*) c FROM contacts WHERE {where_left}",
                        params_left).fetchone()["c"]
    initial_base = camp["initial_audience_count"]
    if initial_base is None:
        initial_base = total + left

    ignored = conn.execute(
        "SELECT COUNT(DISTINCT c.id) n FROM contacts c "
        "JOIN campaign_contacts cc ON cc.contact_id=c.id WHERE cc.campaign_id=? "
        "AND c.status='ignored'", (cid,)
    ).fetchone()["n"]
    try:
        start_ids = [int(x) for x in json.loads(camp["start_account_ids"] or "[]")]
    except (TypeError, ValueError, json.JSONDecodeError):
        start_ids = []
    started_accounts = camp["start_accounts_count"]
    if started_accounts is None:
        started_accounts = len(start_ids)
    dead_accounts = 0
    if start_ids:
        marks = ",".join("?" for _ in start_ids)
        dead_accounts = conn.execute(
            f"SELECT COUNT(*) c FROM accounts WHERE id IN ({marks}) "
            "AND (status='banned' OR session_state IN ('dead','revoked'))", start_ids,
        ).fetchone()["c"]

    # «Работала сегодня» — СТРОГО про отправку. Раньше сюда приплюсовывались ответы,
    # и отчёт писал «работала: да» при нуле отправленных: входящее письмо от
    # вчерашнего контакта — это не работа рассылки, а её последствие.
    worked_today = "да" if today else "нет"
    worked_yesterday = "да" if yesterday_only else "нет"

    def _d(ts):
        return (ts or "")[:10] or "—"

    # Отчёт СГРУППИРОВАН ПО ПЕРИОДАМ (всё время / неделя / вчера), а не по метрикам.
    # Раньше метрики шли вперемешку: отправки одной строкой за три периода сразу, а
    # ответы и КЭВ — только «всего». На вопрос «как сработали вчера» отчёт не отвечал:
    # приходилось держать периоды в голове и вычитать одно из другого. Внутри каждого
    # блока порядок один и тот же: отправлено → ответили → КЭВ, чтобы взгляд не искал.
    def _pct(part, whole):
        return f" ({part * 100 // whole}%)" if whole else ""

    # С КАКОГО МОМЕНТА пустой tg_msg_id вообще что-то значит. Сохранять id начали не
    # с первого дня: до этого КАЖДОЕ исходящее лежит без него, и «не дошло» по такому
    # признаку — ложь. Живой пример: Олег Дьяконов, 21.08 — три первых сообщения без
    # id, а человек на них ОТВЕТИЛ, то есть они дошли. Без этой отсечки отчёт по 9406
    # показывал «НЕ ДОШЛО: 68» при 31 отправленном, из которых 33 были такой ложью.
    # Порог берём по самой кампании: у разных кампаний история началась по-разному.
    id_since = conn.execute(
        "SELECT MIN(m.ts) t FROM messages m "
        "JOIN campaign_contacts cc ON cc.contact_id=m.contact_id AND cc.campaign_id=? "
        "WHERE m.direction='out' AND COALESCE(m.tg_msg_id,'')<>''", (cid,)).fetchone()["t"]

    def undelivered_since(period_sql: str | None) -> int:
        """Сколько исходящих ЗАПИСАНО, но Telegram их не принял.

        Признак — пустой tg_msg_id при том, что запись сделана ПОСЛЕ id_since: на
        подтверждённой отправке туда ложатся id, вернувшиеся от Telegram. 09.09.2026
        три дожима ушли с мёртвой сессии, легли в базу как отправленные и попали в
        «отправлено», хотя ни один собеседник их не получил — расхождение нашлось
        только ручной сверкой переписки. Причина закрыта (недоставленное больше не
        пишется), но СТАРЫЕ записи остаются, да и новая причина может появиться
        завтра: строка ниже показывает разрыв сразу, а не через сверку.

        Считаем только исходящие самой кампании — входящие сюда не относятся.
        """
        if not id_since:
            return 0          # в этой кампании id не сохранялись ни разу — судить не по чему
        where = f" AND m.ts >= {period_sql}" if period_sql else ""
        return conn.execute(
            "SELECT COUNT(*) c FROM messages m "
            "JOIN campaign_contacts cc ON cc.contact_id=m.contact_id AND cc.campaign_id=? "
            "WHERE m.direction='out' AND COALESCE(m.tg_msg_id,'')='' AND m.ts >= ?"
            f"{where}", (cid, id_since)).fetchone()["c"]

    undeliv_all = undelivered_since(None)
    undeliv_week = undelivered_since("date('now','-7 day')")
    undeliv_today = undelivered_since("date('now')")
    undeliv_yest = conn.execute(
        "SELECT COUNT(*) c FROM messages m "
        "JOIN campaign_contacts cc ON cc.contact_id=m.contact_id AND cc.campaign_id=? "
        "WHERE m.direction='out' AND COALESCE(m.tg_msg_id,'')='' AND m.ts >= ? "
        "AND m.ts >= date('now','-1 day') AND m.ts < date('now')",
        (cid, id_since or "9999")).fetchone()["c"]

    def _undeliv(n: int) -> str:
        return f"\n⚠️ НЕ ДОШЛО: {n} — записано, но Telegram не принял" if n else ""

    out = [f"📊 «{camp['name']}»"]
    out.append(f"запущена: {_d(first_at)} · в работе дней: {days}")
    work = f"работала сегодня: {worked_today} · вчера: {worked_yesterday}"
    if not today and last_at:
        work += f" · последняя отправка: {_d(last_at)}"
    out.append(work)
    out.append(f"база на старте: {initial_base} · отправителей на старте: {started_accounts} · умерло: {dead_accounts}")
    out.append(f"осталось в базе: {left} · 🔕 игнор: {ignored}")

    # ЛИДЫ: СЕГОДНЯ ОТДЕЛЬНО ОТ ВСЕГО. Лид здесь = согласился и ушёл владельцу в ЛС
    # (lead_since). Цвет — сколько он ждёт звонка (database.lead_heat).
    all_leads = conn.execute(
        "SELECT DISTINCT c.id, c.name, c.person_name, c.username, c.phone, c.lead_since, "
        "c.owner_contacted_at FROM contacts c JOIN campaign_contacts cc ON cc.contact_id=c.id "
        "WHERE cc.campaign_id=? AND c.lead_since IS NOT NULL AND c.deleted_at IS NULL "
        "AND COALESCE(c.is_test,0)=0 ORDER BY c.lead_since DESC", (cid,)).fetchall()
    heat = {}
    for r in all_leads:
        h = database.lead_heat(r["lead_since"], r["owner_contacted_at"])
        heat[h] = heat.get(h, 0) + 1
    out.append("")
    out.append(f"🔥 лиды (ушли тебе в ЛС): сегодня {leads_today} · всего {leads}")
    out.append(f"↩️ ответили: сегодня {replied_today} · всего {replied}")
    waiting = heat.get("green", 0) + heat.get("yellow", 0) + heat.get("red", 0)
    if all_leads:
        out.append(f"⏱ ждут твоего звонка: {waiting} (🟢 {heat.get('green', 0)} · "
                   f"🟡 {heat.get('yellow', 0)} · 🔴 {heat.get('red', 0)}) · "
                   f"✅ связался: {heat.get('done', 0)}")

    out.append("")
    out.append("📅 ЗА ВСЁ ВРЕМЯ")
    out.append(f"отправлено: {total}{_undeliv(undeliv_all)}")
    out.append(f"ответили: {replied}{_pct(replied, total)}")
    out.append(f"🔕 не ответили после 3 касаний: {ignored}{_pct(ignored, total)}")
    out.append(f"🚫 отказались: {refused}{_pct(refused, total)}")
    out.append(f"🔥 согласились (лиды): {leads}{_pct(leads, total)}")
    out.append(f"конверсия в лиды: {leads * 100 // total if total else 0}%")
    out.append(f"на КЭВ: {kev}{_pct(kev, replied)}")

    out.append("")
    out.append("🗓 ЗА НЕДЕЛЮ")
    out.append(f"отправлено: {week}{_undeliv(undeliv_week)}")
    out.append(f"ответили: {replied_week}{_pct(replied_week, week)}")
    out.append(f"🚫 отказались: {refused_week}{_pct(refused_week, week)}")
    out.append(f"🔥 согласились (лиды): {leads_week}{_pct(leads_week, week)}")
    out.append(f"на КЭВ: {kev_week}{_pct(kev_week, replied_week)}")

    out.append("")
    out.append("☀️ ЗА ВЧЕРА")
    out.append(f"отправлено: {yesterday_only}{_undeliv(undeliv_yest)}")
    out.append(f"ответили: {replied_yest}{_pct(replied_yest, yesterday_only)}")
    out.append(f"🚫 отказались: {refused_yest}{_pct(refused_yest, yesterday_only)}")
    out.append(f"🔥 согласились (лиды): {leads_yest}{_pct(leads_yest, yesterday_only)}")
    out.append(f"на КЭВ: {kev_yest}{_pct(kev_yest, replied_yest)}")

    # Сегодня — одной короткой строкой: утром она ещё пустая, разворачивать её в
    # полный блок с нулями незачем, но темп текущего дня видеть нужно.
    out.append("")
    today_line = (f"сегодня: отправлено {today} · ответили {replied_today} · "
                  f"отказались {refused_today} · лиды {leads_today} · КЭВ {kev_today}")
    if undeliv_today:
        today_line += f" · ⚠️ не дошло {undeliv_today}"
    out.append(today_line)

    # ПОИМЁННО, КТО ЛИД — двумя списками: сегодняшние отдельно от прошлых. Проценты
    # отвечают «сколько», но не «кому писать прямо сейчас», а ради этого отчёт и читают.
    # Внутри списка ждущие звонка идут первыми, самые остывшие (🔴) сверху.
    today_start = conn.execute("SELECT date('now') d").fetchone()["d"]
    order = {"red": 0, "yellow": 1, "green": 2, "done": 3}
    base = (config.PUBLIC_URL or "").rstrip("/")

    def _lead_lines(rows) -> list[str]:
        res = []
        for r in rows:
            h = database.lead_heat(r["lead_since"], r["owner_contacted_at"])
            who = (r["person_name"] or r["name"] or "без имени").strip()
            handle = f"@{r['username']}" if r["username"] else (r["phone"] or "")
            age = "" if h == "done" else database.lead_age(r["lead_since"])
            res.append(f"{database.HEAT_MARK.get(h, '💬')} {who}"
                       + (f" · {handle}" if handle else "") + (f" · {age}" if age else ""))
            # Отчёт читают с телефона, чтобы тут же написать человеку. Без ссылок
            # приходилось искать его в пульте руками по имени.
            if base and h != "done":
                res.append(f"   💬 диалог: {base}/#chats/{r['id']}")
        return res

    def _by_heat(rows):
        return sorted(rows, key=lambda r: order.get(
            database.lead_heat(r["lead_since"], r["owner_contacted_at"]), 9))

    fresh = [r for r in all_leads if (r["lead_since"] or "") >= today_start]
    older = [r for r in all_leads if (r["lead_since"] or "") < today_start]
    if fresh:
        out.append("")
        out.append(f"🆕 ЛИДЫ ЗА СЕГОДНЯ ({len(fresh)}):")
        out.extend(_lead_lines(_by_heat(fresh)))
    if older:
        shown = _by_heat(older)[:20]
        out.append("")
        out.append(f"📋 ЛИДЫ РАНЬШЕ ({len(older)}"
                   + (f", показаны {len(shown)}" if len(shown) < len(older) else "") + "):")
        out.extend(_lead_lines(shown))
    return "\n".join(out)


async def send_campaign_report(cid: int) -> dict:
    """Отчёт по ОДНОЙ кампании в личку — та же строка, что видна на экране кампании
    (кнопка «📤 Отчёт в ЛС»). Получатель — notify_target ЭТОЙ кампании (то же поле,
    что и уведомления о встречах, см. _owner_route): один смысл — «кому в личку
    падают события этой кампании», заводить второе поле-дубликат незачем.
    Возвращает {ok, error} — вызывающий (веб-ручка) сам решает, как показать статус."""
    with database.get_conn() as conn:
        text = campaign_report_text(conn, cid)
        if text is None:
            return {"ok": False, "error": "кампания не найдена"}
        sender_id, target = _owner_route(conn, cid)
    if not sender_id or not target:
        return {"ok": False, "error": "не настроен получатель — задай «уведомляет о встречах» "
                                      "и получателя в настройках этой кампании или в «Аккаунтах»"}
    await _send_to_owner(sender_id, target, text, "отчёт по кампании", 0)
    return {"ok": True}


def _audience_where_for_report(tag: str | None, channel: str | None, cid: int | None = None) -> tuple[str, list]:
    """Урезанная копия web/app.py:_audience_where — своя, чтобы не тянуть web.app сюда
    (channels/ не должен зависеть от web/, это отдельный слой)."""
    where = ("deleted_at IS NULL AND status='new' AND (username IS NOT NULL OR phone IS NOT NULL) "
             "AND (outreach_campaign_id IS NULL OR outreach_campaign_id=?)")
    params: list = [cid]
    if tag:
        where += " AND tags LIKE ?"
        params.append(f"%{tag}%")
    return where, params


async def notify_hot(contact_id: int, last_message: str | None, campaign_id: int | None = None) -> None:
    """Горячий лид: готов действовать ПРЯМО СЕЙЧАС, не в назначенное время (agent.Reply.hot).

    Отдельно от notify_meeting намеренно: встреча — плановое событие, горячий лид — это
    «звони, пока не остыл», и текст должен читаться иначе с первой секунды (эмодзи,
    формулировка), а не как обычное «договорились» с пустым временем."""
    try:
        with database.get_conn() as conn:
            sender_id, target = _owner_route(conn, campaign_id)
            if not sender_id or not target:
                return
            row = conn.execute(
                "SELECT id, name, person_name, username, phone, specialization, niche "
                "FROM contacts WHERE id=?", (contact_id,),
            ).fetchone()
            camp_line = _campaign_line(conn, campaign_id)
        if not row:
            return
        who = (row["person_name"] or row["name"] or "контакт").strip()
        spec = (row["specialization"] or row["niche"] or "").strip()
        uname = f"@{row['username']}" if row["username"] else "без ника в TG"
        lines = [f"🔥 Горячий лид — звони, пока не остыл: {who}"]
        if camp_line:
            lines.append(camp_line)
        if spec:
            lines.append(f"Чем занимается: {spec}")
        lines.append(f"TG: {uname}")
        phone_link = _phone_link(row["phone"])
        if phone_link:
            lines.append(f"Номер: {phone_link}")
        brief = await asyncio.to_thread(_dialog_brief, contact_id, campaign_id)
        if brief:
            lines.extend(brief)
        elif last_message and last_message.strip():
            lines.append(f"Последнее сообщение: {last_message.strip()[:300]}")
        lines.append(_chat_link(row["id"]))
        lines.append(f"Связался — нажми «✅ связался» в пульте. Без отметки через "
                     f"{database.LEAD_GREEN_HOURS} ч лид станет 🟡, через "
                     f"{database.LEAD_RED_HOURS} ч 🔴.")
        text = "\n".join(lines)
        # В КОЛОКОЛЬЧИК — ТОЖЕ. Личка владельцу уходит с боевого аккаунта и может не
        # дойти (сессия умерла, Telegram придержал номер) — тогда о лиде не узнавал
        # никто: в ленте пульта горячих лидов не было вовсе, только служебные события
        # вроде «упаковки» и «написал незнакомец». Событие в ленте — второй, независимый
        # канал: оно переживает смерть любого отправителя и остаётся историей по лиду.
        with database.get_conn() as conn:
            database.add_event(
                conn, "hot_lead", f"🔥 Горячий лид: {who}",
                "\n".join(lines[1:]) or "Готов действовать сейчас — звони, пока не остыл.",
                level="good", contact_id=contact_id, campaign_id=campaign_id)
        await _send_to_owner(sender_id, target, text, "горячий лид", contact_id)
    except Exception as e:  # noqa: BLE001
        print(f"[notify] сбой отправки о горячем лиде: {e}")


async def notify_hot_stale(contact_id: int, hours: int,
                           campaign_id: int | None = None) -> None:
    """Горячий лид ждёт уже `hours` часов, а владелец ему так и не написал.

    Отдельно от notify_hot: то уведомление приходит в момент согласия и легко тонет в
    ленте — человек согласился, сообщение прочитали мельком и забыли. Это — вторая,
    громкая попытка, и звучать она должна как тревога, а не как «ещё один лид».
    Зовётся из web/app._hot_lead_scheduler ОДИН раз на лида.
    """
    try:
        with database.get_conn() as conn:
            sender_id, target = _owner_route(conn, campaign_id)
            if not sender_id or not target:
                return
            row = conn.execute(
                "SELECT id, name, person_name, username, phone FROM contacts WHERE id=?",
                (contact_id,),
            ).fetchone()
            camp_line = _campaign_line(conn, campaign_id)
        if not row:
            return
        who = (row["person_name"] or row["name"] or "контакт").strip()
        uname = f"@{row['username']}" if row["username"] else "без ника в TG"
        lines = [
            f"⚠️ Лид ждёт {hours} ч, а ты ему не написал: {who}",
            "Он согласился, что с ним свяжется представитель — и до сих пор тишина.",
        ]
        if camp_line:
            lines.append(camp_line)
        lines.append(f"TG: {uname}")
        phone_link = _phone_link(row["phone"])
        if phone_link:
            lines.append(f"Номер: {phone_link}")
        lines.append("Бот только что напомнил ему проверить личку и продублировал "
                     "презентацию — напиши сам, пока лид не остыл.")
        lines.append(_chat_link(row["id"]))
        await _send_to_owner(sender_id, target, "\n".join(lines),
                             "лид ждёт ответа", contact_id)
    except Exception as e:  # noqa: BLE001
        print(f"[notify] сбой отправки о зависшем лиде: {e}")


if __name__ == "__main__":
    import argparse
    import asyncio

    p = argparse.ArgumentParser(description="Уведомления владельцу AXIOM")
    p.add_argument("--daily-report", action="store_true", help="утренняя сводка по кампаниям")
    p.add_argument("--campaign-report", type=int, metavar="CID",
                   help="отчёт по ОДНОЙ кампании в личку (кнопка «📤 Отчёт в ЛС»)")
    args = p.parse_args()
    if args.daily_report:
        asyncio.run(send_daily_report())
    elif args.campaign_report:
        result = asyncio.run(send_campaign_report(args.campaign_report))
        if not result.get("ok"):
            print(f"[campaign report] {result.get('error')}")


SENDING_RESUMED_FLAG = "sending_resumed_notified"


async def notify_sending_resumed(campaign_id: int) -> None:
    """Сообщить в личку, что по кампании РЕАЛЬНО пошли отправки.

    ЗАЧЕМ. «Кампания запущена» и «сообщения уходят» — разные вещи: 17-19.09 по 9407
    кампания стояла в статусе running трое суток, а писем не уходило (все номера
    были в автопаузах, часть — по ошибочному расчёту в сутках). Владелец узнавал об
    этом, только открыв пульт и пересчитав строки глазами.

    Шлём ОДИН раз на кампанию за сутки — по факту первой успешной отправки, с тем,
    что уже известно: сколько ушло, доставлено, прочитано, ответили. Флаг в
    app_settings держит обещание «один раз»: тик планировщика проходит часто, и без
    него сообщение дублировалось бы на каждой новой отправке.
    """
    try:
        with database.get_conn() as conn:
            today = _date_key()
            flag = f"{SENDING_RESUMED_FLAG}:{campaign_id}"
            if (database.get_setting(conn, flag, "") or "") == today:
                return                      # за сегодня уже отчитались
            sender_id = database.get_setting(conn, NOTIFY_SENDER_SETTING)
            target = database.get_setting(conn, NOTIFY_TARGET_SETTING, "@neiro_0001")
            if not sender_id or not target:
                return
            row = conn.execute("SELECT name FROM campaigns WHERE id=?", (campaign_id,)).fetchone()
            if not row:
                return
            # sent_at хранится в UTC, отчётные сутки — московские. Считаем
            # границы суток как UTC-моменты, чтобы уведомление совпадало с рабочим днём.
            day_bounds = conn.execute(
                "SELECT datetime(date('now','+3 hours'),'-3 hours') AS today_start, "
                "datetime(date('now','+3 hours','+1 day'),'-3 hours') AS tomorrow_start, "
                "datetime(date('now','+3 hours','-1 day'),'-3 hours') AS yesterday_start"
            ).fetchone()
            today_start = day_bounds["today_start"]
            tomorrow_start = day_bounds["tomorrow_start"]
            yesterday_start = day_bounds["yesterday_start"]
            sent = conn.execute(
                "SELECT COUNT(*) c FROM campaign_contacts cc "
                "JOIN contacts c ON c.id=cc.contact_id "
                "WHERE cc.campaign_id=? AND COALESCE(c.is_test,0)=0 "
                "AND cc.sent_at>=? AND cc.sent_at<?",
                (campaign_id, today_start, tomorrow_start)).fetchone()["c"]
            if not sent:
                return                      # отправок сегодня ещё нет — отчитываться не о чем
            yesterday_sent = conn.execute(
                "SELECT COUNT(*) c FROM campaign_contacts cc "
                "JOIN contacts c ON c.id=cc.contact_id "
                "WHERE cc.campaign_id=? AND COALESCE(c.is_test,0)=0 "
                "AND cc.sent_at>=? AND cc.sent_at<?",
                (campaign_id, yesterday_start, today_start)).fetchone()["c"]
            total = conn.execute(
                "SELECT COUNT(*) c FROM campaign_contacts cc "
                "JOIN contacts c ON c.id=cc.contact_id "
                "WHERE cc.campaign_id=? AND COALESCE(c.is_test,0)=0",
                (campaign_id,)).fetchone()["c"]
            read = conn.execute(
                "SELECT COUNT(DISTINCT m.contact_id) c FROM messages m "
                "JOIN campaign_contacts cc ON cc.contact_id=m.contact_id "
                "JOIN contacts c ON c.id=m.contact_id "
                "WHERE cc.campaign_id=? AND COALESCE(c.is_test,0)=0 "
                "AND m.direction='out' AND m.read_at IS NOT NULL",
                (campaign_id,)).fetchone()["c"]
            replied = conn.execute(
                "SELECT COUNT(DISTINCT m.contact_id) c FROM messages m "
                "JOIN campaign_contacts cc ON cc.contact_id=m.contact_id "
                "JOIN contacts c ON c.id=m.contact_id "
                "WHERE cc.campaign_id=? AND COALESCE(c.is_test,0)=0 "
                "AND m.direction='in'",
                (campaign_id,)).fetchone()["c"]
            who = conn.execute(
                "SELECT COALESCE(a.label, a.phone, '#'||a.id) AS who, COUNT(*) n "
                "FROM campaign_contacts cc JOIN accounts a ON a.id=cc.account_id "
                "JOIN contacts c ON c.id=cc.contact_id "
                "WHERE cc.campaign_id=? AND COALESCE(c.is_test,0)=0 "
                "AND cc.sent_at>=? AND cc.sent_at<? "
                "GROUP BY cc.account_id ORDER BY n DESC",
                (campaign_id, today_start, tomorrow_start)).fetchall()
        lines = [f"✅ Пошла рассылка: «{row['name']}»",
                 f"Сегодня отправлено: {sent}",
                 f"Вчера отправлено: {yesterday_sent}"]
        if who:
            lines.append("С аккаунтов: " + ", ".join(f"{r['who']} ({r['n']})" for r in who))
        lines.append(f"Всего по кампании: {total} · прочитали {read} · ответили {replied}")
        await _send_to_owner(sender_id, target, "\n".join(lines),
                             "старт отправок", 0)
        with database.get_conn() as conn:
            database.set_setting(conn, flag, today)
    except Exception as e:  # noqa: BLE001 — уведомление не должно ронять рассылку
        print(f"[notify sending] {e}")


CRITICAL_FLAG = "critical_notified"
# Куда слать тревоги сторожей (см. notify_critical). Пусто в настройке → 988.
CRITICAL_TARGET_SETTING = "notify_critical_target"
CRITICAL_TARGET_DEFAULT = "@neiro_0001"   # +79881678180, родной номер 988

# Сколько держать «тихо» после уведомления об одной и той же беде. Сторожа тикают
# каждые 15 минут, и без паузы «кампания встала» прилетало бы 96 раз в сутки —
# после третьего сообщения такие уведомления перестают читать вообще.
CRITICAL_MUTE_MIN = 180


async def notify_critical(key: str, title: str, body: str = "",
                          campaign_id: int | None = None,
                          contact_id: int = 0) -> bool:
    """Критическое событие — СРАЗУ в личку владельцу, а не только в колокольчик.

    ЗАЧЕМ. Сторожа (scheduler.check_stuck_replies, кампания встала, слушатель упал)
    умели писать только в ленту пульта. 12-25.10.2026 из-за этого две недели никто не
    знал, что агент молчит живым лидам: 24 диалога висели неотвеченными, среди них
    человек, прямо просивший прислать материалы, — тревоги исправно копились в
    колокольчике, куда владелец в эти дни не заходил. Личка долетает: именно там
    оператор и так весь день.

    `key` — идентификатор БЕДЫ, не события: по нему держится пауза CRITICAL_MUTE_MIN,
    поэтому он должен быть стабильным между тиками («stuck:18188», а не время).
    Возвращает True, если уведомление действительно ушло.
    """
    try:
        import time as _t
        with database.get_conn() as conn:
            sender_id, target = _owner_route(conn, campaign_id)
            # Тревоги сторожей — на ОДИН номер. 03.12.2026 Василий: «пишет на все
            # аккаунты — 70…, 913… и 988…, а нужно только на 988». Общий список
            # получателей (notify_owner_target) нарочно с запасом — для встреч и лидов,
            # где промах стоит живой встречи; а «агент не ответил» / «кампания встала»
            # втройне — просто шум. Своя настройка, по умолчанию 988 (@neiro_0001).
            target = (database.get_setting(conn, CRITICAL_TARGET_SETTING, "") or "").strip() \
                or CRITICAL_TARGET_DEFAULT
            if not sender_id or not target:
                return False
            flag = f"{CRITICAL_FLAG}:{key}"
            last = database.get_setting(conn, flag, "") or ""
            if last:
                try:
                    if (_t.time() - float(last)) < CRITICAL_MUTE_MIN * 60:
                        return False       # об этой же беде недавно сказали
                except ValueError:
                    pass                   # битое значение — считаем, что не говорили
        lines = [title]
        if body.strip():
            lines.append(body.strip())
        base = (config.PUBLIC_URL or "").rstrip("/")
        if contact_id:
            lines.append(_chat_link(contact_id))
        elif base:
            lines.append(base + "/")
        await _send_to_owner(sender_id, target, "\n".join(lines),
                             f"критическое: {key}", contact_id)
        with database.get_conn() as conn:
            database.set_setting(conn, flag, str(_t.time()))
        return True
    except Exception as e:  # noqa: BLE001 — уведомление не должно ронять сторожа
        print(f"[notify critical] {e}")
        return False


def notify_critical_sync(key: str, title: str, body: str = "",
                         campaign_id: int | None = None,
                         contact_id: int = 0) -> bool:
    """notify_critical из обычного (не async) кода: сторожа в scheduler.py — синхронные.

    Своя обёртка, потому что asyncio.run падает, если цикл в этом потоке уже крутится;
    у сторожей он не крутится, но полагаться на это в тревожном пути нельзя — молчащая
    тревога ровно то, что мы здесь и починили."""
    try:
        return asyncio.run(notify_critical(key, title, body, campaign_id, contact_id))
    except RuntimeError:
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(
                notify_critical(key, title, body, campaign_id, contact_id))
        finally:
            loop.close()
    except Exception as e:  # noqa: BLE001
        print(f"[notify critical] {e}")
        return False


def _date_key() -> str:
    """Сегодняшняя дата по Москве — один отчёт в сутки считаем по рабочему дню."""
    from channels.antiban import msk_now
    return msk_now().strftime("%Y-%m-%d")
