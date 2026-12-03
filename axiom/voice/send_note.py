"""Поставить голосовое в очередь WhatsApp (тест-строка: уходит сразу, вне часов и лимитов).

    python -m voice.send_note --account 5 --phone 77001234567 --text "Привет! В субботу баня…"

--account — id WhatsApp-номера в «Аккаунтах» пульта (с него уйдёт голосовое).
Голос — ELEVENLABS_NOTE_VOICE_ID из .env (или --voice). Озвучка происходит, когда
Node заберёт строку из очереди (/wa/outbox), — обычно в течение минуты.
"""
from __future__ import annotations

import argparse
import json

from db import database
from voice import notes


def queue_voice_note(account_id: int, phone: str, text: str, name: str | None = None) -> int:
    """Кладёт голосовое в wa_outbox как тест-строку. Возвращает id строки."""
    digits = "".join(ch for ch in phone if ch.isdigit())
    if len(digits) < 10:
        raise ValueError("телефон: нужно минимум 10 цифр")
    with database.get_conn() as conn:
        acc = conn.execute("SELECT id, label FROM accounts WHERE id=?", (account_id,)).fetchone()
        if not acc:
            raise ValueError(f"нет аккаунта #{account_id}")
        row = database.find_contact_by_wa(conn, phone=digits)
        contact_id = row["id"] if row else database.upsert_contact(
            conn, phone="+" + digits, name=name or "Тест голосового", source="voice_test")
        cur = conn.execute(
            "INSERT INTO wa_outbox (campaign_id, contact_id, account_id, phone, parts, is_test) "
            "VALUES (NULL,?,?,?,?,1)",
            (contact_id, account_id, digits,
             json.dumps([f"{notes.TAG} {text.strip()}"], ensure_ascii=False)))
        return cur.lastrowid


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--account", type=int, required=True)
    ap.add_argument("--phone", required=True)
    ap.add_argument("--text", required=True)
    ap.add_argument("--name")
    a = ap.parse_args()
    oid = queue_voice_note(a.account, a.phone, a.text, a.name)
    print(f"В очереди WhatsApp: строка #{oid}. Уйдёт, когда номер заберёт очередь (до минуты).")


if __name__ == "__main__":
    main()
