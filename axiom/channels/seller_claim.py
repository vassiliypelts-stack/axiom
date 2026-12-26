"""Где куплен аккаунт и у кого — и готовый текст продавцу о замене.

Маркет в уведомлениях даёт только ссылку на лот, ника продавца там нет, поэтому
лот и профиль записываем при заведении (или потом в карточке) сами.
"""
from __future__ import annotations

import datetime as dt
from urllib.parse import urlsplit, urlunsplit

HOSTS = ("lolz.team", "lolz.live", "lzt.market")


def clean_url(raw: str | None) -> str:
    """Ссылка на лот/профиль: только https и только сайты маркета. Пусто → ''.
    Ссылка потом открывается из пульта, поэтому чужие адреса и javascript: не берём."""
    s = (raw or "").strip()
    if not s:
        return ""
    if "://" not in s:
        s = "https://" + s
    try:
        u = urlsplit(s)
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        raise ValueError(f"не похоже на ссылку: {raw}") from None
    if (u.scheme not in ("http", "https") or u.username or port
            or not any(host == h or host.endswith("." + h) for h in HOSTS)):
        raise ValueError("нужна ссылка с lolz.live, lolz.team или lzt.market")
    return urlunsplit(("https", host, u.path or "/", u.query, ""))


def set_source(conn, ids, lot_url=None, seller_url=None, seller_name=None) -> int:
    """Записать источник покупки. None — поле не трогаем, '' — очищаем."""
    f = {}
    if lot_url is not None:
        f["lot_url"] = clean_url(lot_url) or None
    if seller_url is not None:
        f["seller_url"] = clean_url(seller_url) or None
    if seller_name is not None:
        f["seller_name"] = str(seller_name).strip()[:80] or None
    ids = sorted({int(i) for i in ids})
    if not f or not ids:
        return 0
    sets = ", ".join(f"{k}=?" for k in f)
    return conn.execute(f"UPDATE accounts SET {sets} WHERE id IN ({','.join('?' * len(ids))})",
                        (*f.values(), *ids)).rowcount


def _msk(ts: str | None) -> str:
    """UTC из базы → «25.12 в 23:13 МСК»; если только дата — «25.12»."""
    try:
        d = dt.datetime.fromisoformat(str(ts)[:19])
    except ValueError:
        return ""
    if len(str(ts)) <= 10:
        return d.strftime("%d.%m")
    return (d + dt.timedelta(hours=3)).strftime("%d.%m в %H:%M МСК")


def claim(conn, acc_id: int) -> dict:
    """Текст о замене и ссылки. Пишем только то, что видно по базе."""
    from channels.appeal import frozen_since
    a = conn.execute("SELECT * FROM accounts WHERE id=?", (acc_id,)).fetchone()
    if not a:
        return {"ok": False, "error": "аккаунт не найден"}
    if "banned" in (a["status"], a["session_state"]):
        what = "Telegram его заблокировал"
    elif a["frozen_at"]:
        when = _msk(frozen_since(conn, acc_id))
        what = "Telegram его заморозил" + (f" {when}" if when else "")
    elif a["session_state"] == "revoked":
        what = "сессия слетела, войти в него больше нельзя"
    else:
        what = ""
    bought = _msk(a["bought_at"] or a["created_at"])
    text = f"Здравствуйте! Купил у вас аккаунт Telegram {a['phone'] or ''}".rstrip()
    text += (f" ({bought})" if bought else "") + "."
    if a["lot_url"]:
        text += f"\nЛот: {a['lot_url']}"
    if what:
        text += f"\nСейчас с ним проблема: {what}."
        if not conn.execute("SELECT 1 FROM messages WHERE account_id=? AND direction='out' LIMIT 1",
                            (acc_id,)).fetchone():
            text += " Рассылок с него не было."
        text += "\nПрошу заменить его на рабочий. Спасибо!"
    return {"ok": True, "text": text, "problem": what, "lot_url": a["lot_url"],
            "seller_url": a["seller_url"], "seller_name": a["seller_name"]}
