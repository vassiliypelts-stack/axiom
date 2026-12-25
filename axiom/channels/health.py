"""Проверка здоровья аккаунтов AXIOM через @SpamBot (ограничения/бан).

Каждый аккаунт сам спрашивает у официального @SpamBot, нет ли на нём ограничений,
и пишет вердикт в карточку (accounts.spam_status). Так видно, какой номер «подсел»,
до того как он сожжёт кампанию.

Проверяет основной аккаунт (TG_STRING_SESSION из .env) + все аккаунты, залогиненные
через `python -m channels.account_login` (у кого есть tg_session в БД).

    python -m channels.health            # проверить все
    python -m channels.health --id 4     # один аккаунт
"""
from __future__ import annotations

import argparse
import asyncio

from telethon import TelegramClient
from telethon.sessions import StringSession

import config
from channels.telegram import _build_client, build_client
from db import database

# Маркеры «всё чисто» в ответе @SpamBot (он отвечает на языке аккаунта).
# Узбекский: «Sizga xushxabarimiz bor! Hozirda hisobingizda hech qanday cheklov yoʻq» —
# 20.10.2026 два чистых аккаунта ушли в «limited», потому что маркеров не было.
_OK_MARKERS = ("no limits", "good news", "свободен", "нет ограничен", "ваш аккаунт свободен",
               "xushxabar", "hech qanday cheklov",
               # испанский и индонезийский: 25.12.2026 три чистых номера (+56, +62) ушли в «limited»
               "buenas noticias", "no existen limitaciones", "kabar baik", "akun anda tidak dibatasi")
# Маркеры настоящего ограничения. Незнакомый текст ограничением НЕ считаем: это «unknown»
# с событием в колокольчик, где виден сам ответ, — по нему дописывают маркеры языка.
_LIMIT_MARKERS = ("limited", "limitations", "afraid", "unfortunately", "ограничен", "сожалени",
                  "limitad", "limitaciones", "lamentablemente", "dibatasi", "sayangnya",
                  "cheklan", "cheklov", "afsuski")
_BAN_MARKERS = ("banned", "deleted", "заблокирован", "удал")


def classify(text: str) -> tuple[str, str]:
    """Вердикт по тексту ответа @SpamBot: (status, текст)."""
    low = text.lower()
    if any(m in low for m in _OK_MARKERS):
        return "ok", text[:300]
    if any(m in low for m in _BAN_MARKERS):
        return "banned", text[:300]
    if not text:
        return "unknown", "пустой ответ"
    if any(m in low for m in _LIMIT_MARKERS):
        # Ограничение отдаём целиком: срок («limited until …») стоит в середине ответа,
        # и по обрезку не понять, снимется блок сам или он бессрочный.
        return "limited", text[:1500]
    return "unknown", f"ответ не распознан: {text[:1500]}"


async def _check(client) -> tuple[str, str]:
    """Возвращает (status, текст ответа). status: ok|limited|banned|unknown."""
    try:
        await client.send_message("SpamBot", "/start")
        await asyncio.sleep(4)
        msgs = await client.get_messages("SpamBot", limit=1)
        text = (msgs[0].message if msgs else "") or ""
    except Exception as e:  # noqa: BLE001
        return "banned", f"ошибка обращения к @SpamBot: {e}"
    return classify(text)


def _save(acc_id: int, status: str, text: str = "") -> None:
    with database.get_conn() as conn:
        prev = conn.execute("SELECT spam_status, label, phone FROM accounts WHERE id=?", (acc_id,)).fetchone()
        conn.execute(
            "UPDATE accounts SET spam_status=?, spam_checked_at=datetime('now') WHERE id=?",
            (status, acc_id),
        )
        if status == "banned":
            conn.execute("UPDATE accounts SET status='banned' WHERE id=?", (acc_id,))
        # Событие в колокольчик при ухудшении (новый бан/ограничение)
        if status in ("banned", "limited") and (not prev or prev["spam_status"] != status):
            who = (prev["label"] or prev["phone"] or f"#{acc_id}") if prev else f"#{acc_id}"
            ttl = "⛔ Аккаунт забанен" if status == "banned" else "⚠️ Аккаунт ограничен"
            database.add_event(conn, "ban", f"{ttl}: {who}",
                               "проверь @SpamBot и выведи из рассылки", level="warn", account_id=acc_id)
        elif status == "unknown" and text.startswith("ответ не распознан"):
            who = (prev["label"] or prev["phone"] or f"#{acc_id}") if prev else f"#{acc_id}"
            database.add_event(conn, "ban", f"❔ Ответ @SpamBot не распознан: {who}",
                               text[:500], level="warn", account_id=acc_id)


async def _check_account(acc: dict) -> None:
    client = build_client(StringSession(acc["tg_session"]), acc.get("proxy"),
                          acc.get("api_id"), acc.get("api_hash"))
    await client.connect()
    if not await client.is_user_authorized():
        _save(acc["id"], "unknown")
        print(f"[#{acc['id']}] сессия не авторизована")
        await client.disconnect()
        return
    status, text = await _check(client)
    _save(acc["id"], status, text)
    shown = " ".join(text.split()) if status in ("limited", "unknown") else text[:80]
    print(f"[#{acc['id']} {acc.get('label') or acc.get('phone')}] {status} — {shown}")
    await client.disconnect()


async def _check_main() -> None:
    """Основной аккаунт из .env (TG_STRING_SESSION) — обновляем его строку в БД по username."""
    if not config.TG_STRING_SESSION:
        return
    try:
        client = _build_client()
        await client.connect()
        if not await client.is_user_authorized():
            await client.disconnect()
            return
        me = await client.get_me()
        status, text = await _check(client)
        await client.disconnect()
    except Exception as e:  # noqa: BLE001
        print(f"[main] ошибка: {e}")
        return
    with database.get_conn() as conn:
        row = conn.execute(
            "SELECT id FROM accounts WHERE username=? OR phone=?",
            (me.username, f"+{me.phone}" if me.phone else None),
        ).fetchone()
    if row:
        _save(row["id"], status, text)
        print(f"[main #{row['id']} @{me.username}] {status} — {text[:80]}")
    else:
        print(f"[main @{me.username}] {status} (нет в «Команде»)")


async def run(only_id: int | None) -> None:
    database.init_db()
    with database.get_conn() as conn:
        if only_id:
            accs = [dict(a) for a in conn.execute(
                "SELECT * FROM accounts WHERE id=? AND tg_session IS NOT NULL AND tg_session<>''", (only_id,))]
        else:
            accs = [dict(a) for a in conn.execute(
                "SELECT * FROM accounts WHERE tg_session IS NOT NULL AND tg_session<>''")]
    if not only_id:
        await _check_main()
    for acc in accs:
        try:
            await _check_account(acc)
        except Exception as e:  # noqa: BLE001
            print(f"[fail #{acc['id']}] {e}")
        await asyncio.sleep(2)
    print("проверка @SpamBot завершена")


def main() -> None:
    p = argparse.ArgumentParser(description="Проверка аккаунтов через @SpamBot")
    p.add_argument("--id", type=int, default=None, help="проверить один аккаунт по id")
    args = p.parse_args()
    asyncio.run(run(args.id))


if __name__ == "__main__":
    main()
