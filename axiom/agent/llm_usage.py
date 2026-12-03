"""Журнал расходов на модели: кто, какой моделью, сколько токенов и долларов.

ЗАЧЕМ. 03.12.2026 консоль Anthropic показала $0.46 за день на Claude Haiku 4.5 по
ключу Аксиома — при том, что агент за день не отправил ни одного сообщения. По логам
выяснить, какая функция жжёт модель, было невозможно: ни один вызов нигде не
записывался. Теперь каждый вызов через agent/llm.py оставляет строку: функция-заказчик,
модель, токены (с кэшем) и цена.

ГДЕ. Отдельный файл data/llm_usage.db, НЕ основная axiom.db: модель часто зовут
изнутри открытой транзакции основной базы, и вторая запись в тот же файл ловила бы
«database is locked» (см. историю notify.py). Запись журнала никогда не роняет вызов —
любая ошибка тут глотается.

Посмотреть:  python -m agent.llm_usage          — сводка за сегодня (UTC)
             python -m agent.llm_usage 7        — за 7 дней
             GET /api/llm_usage?days=7          — то же из пульта
"""
from __future__ import annotations

import os
import sqlite3
import sys
import time

import config

DB_PATH = config.DB_PATH.parent / "llm_usage.db"
KEEP_DAYS = 90

# $ за 1 млн токенов: (input, output, запись в кэш, чтение из кэша).
# Claude — по прайсу Anthropic на 03.12.2026 (запись в кэш = 1,25 × input, 5-мин кэш).
# Остальные — ориентир: они на порядок дешевле, точность тут не важна.
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-haiku-4-5": (1.00, 5.00, 1.25, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.125, 0.01),
    "claude-sonnet-4-6": (3.00, 15.00, 3.75, 0.30),
    "claude-sonnet-5": (2.00, 10.00, 2.50, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 2.50, 0.10),
    "claude-opus-4-8": (5.00, 25.00, 6.25, 0.50),
    "claude-opus-5": (5.00, 25.00, 6.25, 0.50),
    "claude-opus-5-5": (4.00, 20.00, 5.00, 0.20),
    "deepseek-chat": (0.27, 1.10, 0.27, 0.07),
    "gemini-2.5-flash": (0.30, 2.50, 0.30, 0.08),
    "gpt-4.1-mini": (0.40, 1.60, 0.40, 0.10),
    "gpt-4.1": (2.00, 8.00, 2.00, 0.50),
}
_FALLBACK_PRICE = (5.00, 25.00, 6.25, 0.50)   # незнакомая модель — считаем дорого, чтобы бросилась в глаза

_SKIP_FILES = ("llm.py", "llm_usage.py")
_SKIP_DIRS = ("site-packages", f"{os.sep}anthropic{os.sep}", f"{os.sep}httpx{os.sep}",
              f"{os.sep}concurrent{os.sep}", f"{os.sep}asyncio{os.sep}", f"{os.sep}threading")


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.execute("PRAGMA journal_mode = WAL")
    c.execute("""CREATE TABLE IF NOT EXISTS calls (
        id INTEGER PRIMARY KEY,
        ts TEXT NOT NULL DEFAULT (datetime('now')),
        caller TEXT, provider TEXT, model TEXT,
        in_tok INTEGER, out_tok INTEGER, cache_w INTEGER, cache_r INTEGER,
        cost_usd REAL)""")
    c.execute("CREATE INDEX IF NOT EXISTS calls_ts ON calls(ts)")
    return c


def _caller() -> str:
    """Кто заказал вызов: первая функция вне llm.py и чужих библиотек — «модуль.функция»."""
    f = sys._getframe(2)
    while f:
        fn = f.f_code.co_filename
        if not fn.endswith(_SKIP_FILES) and not any(d in fn for d in _SKIP_DIRS):
            mod = os.path.splitext(os.path.basename(fn))[0]
            return f"{mod}.{f.f_code.co_name}"
        f = f.f_back
    return "?"


def price_of(model: str) -> tuple[float, float, float, float]:
    m = (model or "").split(":")[-1]
    if m in PRICES:
        return PRICES[m]
    # «claude-haiku-4-5-20251001» и подобные — по самому длинному известному префиксу
    best = max((k for k in PRICES if m.startswith(k)), key=len, default=None)
    return PRICES[best] if best else _FALLBACK_PRICE


def cost(model: str, in_tok: int, out_tok: int, cache_w: int = 0, cache_r: int = 0) -> float:
    p_in, p_out, p_w, p_r = price_of(model)
    return (in_tok * p_in + out_tok * p_out + cache_w * p_w + cache_r * p_r) / 1_000_000


def _get(u, name: str) -> int:
    v = u.get(name) if isinstance(u, dict) else getattr(u, name, None)
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def record(provider: str, model: str, usage) -> None:
    """Записать один вызов. usage — объект Anthropic (resp.usage) или dict OpenAI-формата."""
    if usage is None:
        return
    try:
        if provider == "anthropic":
            in_tok = _get(usage, "input_tokens")
            out_tok = _get(usage, "output_tokens")
            cache_w = _get(usage, "cache_creation_input_tokens")
            cache_r = _get(usage, "cache_read_input_tokens")
        else:
            # OpenAI-совместимые: prompt_tokens включает кэш-попадания (у DeepSeek —
            # prompt_cache_hit_tokens), вычитаем их, чтобы не посчитать дважды
            cache_r = _get(usage, "prompt_cache_hit_tokens")
            details = usage.get("prompt_tokens_details") if isinstance(usage, dict) else None
            if not cache_r and isinstance(details, dict):
                cache_r = _get(details, "cached_tokens")
            in_tok = max(_get(usage, "prompt_tokens") - cache_r, 0)
            out_tok = _get(usage, "completion_tokens")
            cache_w = 0
        usd = cost(model, in_tok, out_tok, cache_w, cache_r)
        caller = _caller()
        with _conn() as c:
            c.execute("INSERT INTO calls (caller, provider, model, in_tok, out_tok, cache_w, "
                      "cache_r, cost_usd) VALUES (?,?,?,?,?,?,?,?)",
                      (caller, provider, model, in_tok, out_tok, cache_w, cache_r, usd))
            # раз в ~1000 записей подчищаем старьё, чтобы файл не рос бесконечно
            if int(time.time()) % 1000 == 0:
                c.execute("DELETE FROM calls WHERE ts < datetime('now', ?)", (f"-{KEEP_DAYS} days",))
    except Exception as e:  # noqa: BLE001 — журнал никогда не роняет сам вызов модели
        print(f"[llm_usage] не записал: {e}")


def summary(days: int = 1) -> dict:
    """Сводка за последние `days` суток (UTC, считая сегодняшние): по функциям и по дням."""
    since = f"-{max(days, 1) - 1} days"
    try:
        with _conn() as c:
            c.row_factory = sqlite3.Row
            by_caller = [dict(r) for r in c.execute(
                "SELECT caller, model, COUNT(*) AS calls, SUM(in_tok) AS in_tok, "
                "SUM(out_tok) AS out_tok, SUM(cache_w) AS cache_w, SUM(cache_r) AS cache_r, "
                "ROUND(SUM(cost_usd), 4) AS usd FROM calls WHERE ts >= date('now', ?) "
                "GROUP BY caller, model ORDER BY usd DESC", (since,))]
            by_day = [dict(r) for r in c.execute(
                "SELECT date(ts) AS day, COUNT(*) AS calls, ROUND(SUM(cost_usd), 4) AS usd "
                "FROM calls WHERE ts >= date('now', ?) GROUP BY 1 ORDER BY 1", (since,))]
    except Exception as e:  # noqa: BLE001
        return {"error": str(e), "by_caller": [], "by_day": [], "total_usd": 0}
    return {"days": days, "by_caller": by_caller, "by_day": by_day,
            "total_usd": round(sum(r["usd"] or 0 for r in by_day), 4)}


if __name__ == "__main__":
    d = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 1
    s = summary(d)
    print(f"Расход на модели за {d} сут. (UTC): ${s['total_usd']}")
    for r in s["by_day"]:
        print(f"  {r['day']}: {r['calls']} вызовов, ${r['usd']}")
    print("По функциям:")
    for r in s["by_caller"]:
        print(f"  ${r['usd']:<8} {r['calls']:>5} выз.  {r['model']:<22} {r['caller']}  "
              f"(in {r['in_tok']}, out {r['out_tok']}, кэш w/r {r['cache_w']}/{r['cache_r']})")
