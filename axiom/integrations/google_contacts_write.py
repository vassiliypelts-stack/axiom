"""Запись людей в Google Контакты (People API) — для режима «Нетворкинг».

Чтение контактов живёт в google_contacts.py (scope contacts.readonly, отдельный токен).
Здесь — отдельное согласие со scope `contacts` и отдельный токен, чтобы не ломать
чтение и календарь. Тот же OAuth-клиент (GOOGLE_CREDENTIALS_FILE) и тот же redirect
`/api/gcal/callback`: вход отличается параметром state=gcontacts.

Дубль не создаём: перед записью ищем человека по последним 10 цифрам номера.
Результат create_contact: created | exists | skipped | error | needs_auth.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from pathlib import Path

import config
from integrations.google_contacts import phone_key

SCOPES = ["https://www.googleapis.com/auth/contacts"]
STATE = "gcontacts"
TOKEN_FILE = Path(config.BASE_DIR) / "google_contacts_write_token.json"
_API = "https://people.googleapis.com/v1"


def enabled() -> bool:
    return Path(config.GOOGLE_CREDENTIALS_FILE).exists()


def authorized() -> bool:
    return enabled() and TOKEN_FILE.exists()


def _registered_redirect() -> str:
    """Адрес возврата, прописанный в google_credentials.json (единственный, который
    Google примет). Пульт открывают и по голому IP, и по nip.io — без этого Google
    отвечал redirect_uri_mismatch, если вход шёл не с того адреса."""
    try:
        import json
        data = json.loads(open(config.GOOGLE_CREDENTIALS_FILE, encoding="utf-8").read())
        for key in ("web", "installed"):
            for uri in (data.get(key) or {}).get("redirect_uris") or []:
                if uri.rstrip("/").endswith("/api/gcal/callback"):
                    return uri
    except Exception:  # noqa: BLE001
        pass
    return ""


def _redirect(origin: str = "") -> str:
    return _registered_redirect() or (origin or config.PUBLIC_URL).rstrip("/") + "/api/gcal/callback"


_SECRET = secrets.token_bytes(32)


def make_state() -> str:
    """Подписанный state: вход на нужный адрес пульта не требуется — callback
    пропускается, только если state выдан нами в последние 15 минут."""
    ts = str(int(time.time()))
    sig = hmac.new(_SECRET, f"{STATE}.{ts}".encode(), hashlib.sha256).hexdigest()[:24]
    return f"{STATE}.{ts}.{sig}"


def state_ok(state: str) -> bool:
    try:
        name, ts, sig = (state or "").split(".")
        if name != STATE or time.time() - int(ts) > 900:
            return False
        want = hmac.new(_SECRET, f"{name}.{ts}".encode(), hashlib.sha256).hexdigest()[:24]
        return hmac.compare_digest(sig, want)
    except Exception:  # noqa: BLE001
        return False


def _flow(origin: str = "", state: str = ""):
    from google_auth_oauthlib.flow import Flow

    return Flow.from_client_secrets_file(
        config.GOOGLE_CREDENTIALS_FILE, scopes=SCOPES, redirect_uri=_redirect(origin),
        state=state or STATE,
        # Код меняется в ДРУГОМ запросе (новый Flow) — проверочная строка PKCE
        # там не сохранилась бы, и Google отклонил бы обмен.
        autogenerate_code_verifier=False,
    )


def auth_url(origin: str = "") -> str:
    # Без include_granted_scopes: токен должен содержать ровно один scope, иначе
    # Google вернёт «Scope has changed» при обновлении.
    url, _ = _flow(origin, make_state()).authorization_url(access_type="offline", prompt="consent")
    return url


def finish_auth(code: str, origin: str = "") -> None:
    flow = _flow(origin)
    flow.fetch_token(code=code)
    TOKEN_FILE.write_text(flow.credentials.to_json(), encoding="utf-8")


def _session():
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.credentials import Credentials

    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
    return AuthorizedSession(creds)


def _tail(raw: str) -> str:
    """Последние 10 цифр номера — ключ сравнения (+7… / 8… / без кода — одно и то же)."""
    return re.sub(r"\D", "", raw or "")[-10:]


def find_by_phone(session, phone: str) -> str:
    """resourceName найденного контакта или ''. Поиск Google — по префиксу, поэтому
    ищем по 10 цифрам и сверяем хвосты сами."""
    want = _tail(phone)
    if len(want) < 10:
        return ""
    # Первый запрос search нужен «прогреть» кэш поиска (требование People API).
    session.get(f"{_API}/people:searchContacts", params={"query": "", "readMask": "phoneNumbers"}, timeout=20)
    r = session.get(f"{_API}/people:searchContacts",
                    params={"query": want, "readMask": "names,phoneNumbers", "pageSize": 10}, timeout=20)
    if r.status_code != 200:
        return ""
    for hit in r.json().get("results", []):
        person = hit.get("person") or {}
        for ph in person.get("phoneNumbers", []):
            if _tail(ph.get("value", "")) == want:
                return person.get("resourceName", "")
    return ""


def build_person(name: str, phone: str, note: str = "") -> dict:
    parts = (name or "").strip().split(None, 1)
    person: dict = {"names": [{"givenName": parts[0] if parts else "",
                               **({"familyName": parts[1]} if len(parts) > 1 else {})}],
                    "phoneNumbers": [{"value": phone, "type": "mobile"}]}
    if note:
        person["biographies"] = [{"value": note[:3000], "contentType": "TEXT_PLAIN"}]
    return person


def create_contact(name: str, phone: str, note: str = "") -> dict:
    """{status, resource?, error?}. Никогда не бросает: запись в Google — приятное
    дополнение, оно не должно ронять заведение человека в CRM и отправку."""
    key = phone_key(phone)
    if not key:
        return {"status": "skipped", "error": "нет корректного номера"}
    if not (name or "").strip():
        return {"status": "skipped", "error": "нет имени"}
    if not authorized():
        return {"status": "needs_auth"}
    try:
        s = _session()
        found = find_by_phone(s, key)
        if found:
            return {"status": "exists", "resource": found}
        r = s.post(f"{_API}/people:createContact", json=build_person(name, key, note), timeout=20)
        if r.status_code in (200, 201):
            return {"status": "created", "resource": r.json().get("resourceName", "")}
        return {"status": "error", "error": f"HTTP {r.status_code}: {r.text[:200]}"}
    except Exception as e:  # noqa: BLE001
        return {"status": "error", "error": f"{type(e).__name__}: {str(e)[:200]}"}
