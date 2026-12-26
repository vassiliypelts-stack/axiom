"""Апелляция замороженного Telegram-номера через @SpamBot — с серверной сессии.

Зачем с сервера: открыть номер на телефоне или в Desktop ради апелляции — второе
устройство на той же сессии, ровно так горели ключи (волна 18–20.10). Поэтому диалог
с @SpamBot ведёт тот же клиент, что держит слушатель (или арендованный build_client).

Как подаём, чтобы не выглядеть роботом (решение владельца 07.12.2026):
  • сначала даём подать вручную кнопкой в карточке; автоподача — только если за
    AUTO_AFTER_HOURS после заморозки апелляцию никто не отправил;
  • текст на языке, на котором номер вёл переписку (русская переписка → русский
    текст; модератор видит её же), без переписки — на языке страны номера;
  • каждый текст свой (LLM), без выдумок «меня взломали»; паузы и «печатает…»;
  • не чаще раза в REPEAT_DAYS на номер и не больше DAILY_CAP автоапелляций в сутки
    на весь парк: 30 апелляций разом — тот самый почерк фермы.

Если бот уводит в веб-форму/капчу или шаг непонятен — стоп, статус needs_human,
переписка и ссылка остаются в карточке (accounts.appeal_log).
"""
from __future__ import annotations

import asyncio
import random
import re
from datetime import datetime, timedelta

from db import database

BOT = "SpamBot"
AUTO_AFTER_HOURS = 72
REPEAT_DAYS = 7
DAILY_CAP = 5
MAX_STEPS = 12

# Кнопки, которые ведут к апелляции. Сначала «это ошибка/апелляция», потом «да».
_GO_LONG = ("mistake", "ошибк", "appeal", "апелляц", "submit", "подать", "complaint",
            "error", "equivoc", "erro", "xato", "unfair", "not spam", "не спам", "дальше",
            "continue", "next", "продолж", "confirm", "подтверд", "confirmar", "agree",
            "соглас", "acept")
_GO_SHORT = ("yes", "да", "sí", "si", "sim", "ha", "ok", "ок", "конечно")
_NO = ("no", "нет", "не надо", "cancel", "отмен", "não", "yo'q", "never mind", "back", "назад",
       "thanks", "спасибо", "cool", "great")
# Бот просит описать ситуацию своими словами.
_ASK_TEXT = ("describe", "explain", "tell us", "write", "details", "опиш", "напиш", "расскаж",
             "объясн", "describ", "escrib", "expliq", "escreva", "explique", "yozing")
# Бот принял апелляцию.
_DONE = ("thank", "спасибо", "received", "получ", "принят", "gracias", "recib", "obrigad",
         "rahmat", "moderator", "модератор", "review", "рассмотр", "submitted", "отправлен")
# Ограничений нет — подавать нечего.
_FREE = ("no limits", "good news", "свободен", "нет ограничен", "xushxabar", "hech qanday cheklov",
         "buenas noticias", "boas notícias")
_URL = re.compile(r"https?://\S+|t\.me/\S+", re.I)

# ISO2 страны → язык апелляции, если у номера нет переписки.
_COUNTRY_LANG = {
    "ru": "ru", "kz": "ru", "by": "ru", "kg": "ru", "ua": "ru", "uz": "uz",
    "co": "es", "mx": "es", "ar": "es", "es": "es", "pe": "es", "cl": "es", "ve": "es",
    "ec": "es", "bo": "es", "py": "es", "uy": "es", "gt": "es", "do": "es",
    "br": "pt", "pt": "pt",
}
_LANG_NAME = {"ru": "русском", "en": "английском", "es": "испанском", "pt": "португальском",
              "uz": "узбекском"}

# По 10 «живых» вариантов: как пишут с телефона — где-то без заглавной, пропущенная
# запятая, опечатка, скобочка или эмодзи. Это и запасной пул без LLM, и образец манеры
# для LLM (решение владельца 07.12.2026: «похоже на человека, с ошибками и эмодзи»).
_FALLBACK = {
    # Без оправданий (решение владельца 09.12.2026): не извиняемся, не обещаем исправиться,
    # нарушений не признаём. Спокойно: пользуюсь как обычно, считаю ошибкой, прошу проверить.
    "ru": [
        "здравствуйте, у меня заморозили аккаунт, не понимаю за что. пользуюсь телеграмом каждый день по работе и с близкими. проверьте пожалуйста 🙏",
        "Добрый день. Аккаунт заморожен, уверен что это ошибка. Пользуюсь им как обычно, для работы и общения. Прошу проверить и снять ограничение",
        "Здравствуйте! Мне очень нужен этот аккаунт, тут вся работа и общение( Думаю заморозили по ошибке. Посмотрите пожалуйста еще раз",
        "привет, поддержка) номер заморозили, а я им пользуюсь каждый день, ничего такого не делаю. разморозьте плиз",
        "Здравствуйте. не знаю почему аккаунт ограничили. общаюсь с клиентами и знакомыми, всё как обычно. прошу разобраться и снять ограничение",
        "Добрый вечер. Заморозили акк, это наверное ошибка. Пользуюсь для рабочих переписок и чатов. Очень прошу проверить 🙏",
        "здравствуйте. пишу по поводу заморозки. телеграм нужен для работы, без него как без рук(( уверен что это ошибка, проверьте пожалуйста. спасибо",
        "Здраствуйте, аккаунт заморожен. Я обычный пользователь, переписываюсь по работе. Не понимаю в чем причина. Проверьте пожалуйста",
        "Добрый день! Вижу что аккаунт заморожен. Причину не понимаю, может по ошибке? Буду благодарен если посмотрите)",
        "здравствуйте, разблокируйте пожалуйста аккаунт. он мне нужен для работы и связи с людьми, считаю что ограничение ошибочное",
    ],
    "en": [
        "hi, my account got frozen and i think its a mistake. i use telegram every day for work and family. please check 🙏",
        "Hello. Not sure why my account was frozen, I use it as usual for work and chats. Could you please lift the restriction",
        "Hi there! My account is frozen and I really need it for work :( I believe its an error. please take another look",
        "hello support, my number was frozen. i use telegram every day, nothing unusual. please unfreeze it",
        "Hi. I think my account was frozen by mistake? I message clients and friends, same as always. Please review it",
        "hey, can you please check my account, it says frozen. telegram is how i keep in touch with clients and friends. thanks",
        "Hello, my acount is frozen and I dont understand why. I use it for work and with friends. Please check it 🙏",
        "Hi! Please help, my account got restricted. I use it for work daily. I'm sure its an error. Thank you",
        "hello. account frozen, probably an error. i use it normally for work. please review and remove the restriction",
        "Hi, writing about my frozen account. I really need it for work and I dont see any reason for this. Thanks for checking",
    ],
    "es": [
        "hola, me congelaron la cuenta y creo que es un error. uso telegram todos los dias para trabajar y con mi familia. por favor revisen 🙏",
        "Buenas. No entiendo porque congelaron mi cuenta, la uso normal para el trabajo. Me ayudan a desbloquearla?",
        "Hola! mi cuenta esta congelada y la necesito para trabajar :( creo que es un error. gracias",
        "hola soporte, congelaron mi numero. lo uso todos los dias, nada raro. por favor quiten el bloqueo",
        "Buenas tardes. Creo que mi cuenta fue congelada por error. Escribo a clientes y amigos como siempre. Por favor revisen",
        "hola, pueden revisar mi cuenta porfa? dice congelada. telegram es como hablo con clientes y amigos",
        "Hola, mi cuenta esta congelada y no se por que. La uso para trabajo y con amigos. Revisen por favor 🙏",
        "Hola! Ayuda por favor, me restringieron la cuenta. La uso para trabajar todos los dias, seguro es un error. Gracias",
        "hola. cuenta congelada, seguro es un error. la uso normal para el trabajo. revisen porfavor",
        "Buenas, escribo por mi cuenta congelada. De verdad la necesito para trabajar y no veo ningun motivo. Gracias por revisar",
    ],
    "pt": ["oi, minha conta foi congelada e acho que foi um erro. uso o telegram todo dia pra trabalhar. por favor revisem 🙏",
           "Olá. Não entendo por que congelaram minha conta, uso normal pro trabalho. Podem desbloquear?"],
    "uz": ["Assalomu alaykum, akkauntim muzlatildi, menimcha xato. Telegramdan har kuni ish uchun foydalanaman. Iltimos tekshirib ko'ring 🙏"],
}

# Манера письма для LLM — каждый раз одна случайная, чтобы тексты не были «из одной руки».
_MANNERS = [
    "всё строчными буквами, почти без знаков препинания",
    "коротко и сухо, 2 предложения",
    "немного эмоционально, с грустной скобочкой ( или ((",
    "вежливо, но просто, в конце эмодзи 🙏",
    "разговорно, со скобочкой ) в конце одной фразы",
    "сбивчиво, одна мысль чуть повторяется",
    "по-деловому, но с одной опечаткой в слове",
    "без приветствия, сразу к делу",
    "с пропущенной запятой и без точки в конце",
    "дружелюбно, как будто пишешь живому человеку в поддержке",
]


# соседние клавиши: промах пальцем по клавиатуре (йцукен / qwerty)
_NEAR = {}
for _row in ("йцукенгшщзхъ", "фывапролджэ", "ячсмитьбю", "qwertyuiop", "asdfghjkl", "zxcvbnm"):
    for _i, _c in enumerate(_row):
        _NEAR[_c] = (_row[_i - 1] if _i else "") + (_row[_i + 1] if _i + 1 < len(_row) else "")


def _humanize(text: str, rnd: random.Random | None = None) -> str:
    """Делает текст похожим на набранный с телефона второпях: 1–4 огреха из набора —
    строчные буквы, пропавшие запятые/точки, опечатки (перестановка, пропуск, удвоение,
    соседняя клавиша), слипшиеся/двойные пробелы, хвост «))» или 🙏. Опечаток не больше
    двух и только в длинных словах, чтобы смысл читался."""
    r = rnd or random
    t = text.strip()
    pool = ["lower", "alllower", "comma", "allcomma", "typo", "typo2", "nodot",
            "tail", "space", "dots", "nocap"]
    tweaks = set(r.sample(pool, k=r.choice([1, 2, 2, 3, 3, 4])))

    def typo(t: str) -> str:
        words = [m for m in re.finditer(r"[^\W\d_]{6,}", t) if "@" not in t[max(0, m.start() - 1):m.end() + 1]]
        if not words:
            return t
        w = r.choice(words)
        i = r.randrange(w.start() + 1, w.end() - 2)
        kind = r.choice(["swap", "drop", "double", "near"])
        if kind == "swap":
            return t[:i] + t[i + 1] + t[i] + t[i + 2:]
        if kind == "drop":
            return t[:i] + t[i + 1:]
        if kind == "double":
            return t[:i] + t[i] + t[i:]
        near = _NEAR.get(t[i].lower(), "")
        return t[:i] + r.choice(near) + t[i + 1:] if near else t[:i] + t[i + 1] + t[i] + t[i + 2:]

    if "alllower" in tweaks:
        t = t.lower()
    elif "lower" in tweaks and t[:1].isupper():
        t = t[0].lower() + t[1:]
    if "nocap" in tweaks:  # после точки продолжает со строчной
        t = re.sub(r"([.!?] )([A-ZА-ЯЁ])", lambda m: m.group(1) + m.group(2).lower(), t)
    if "allcomma" in tweaks:
        t = t.replace(", ", " ")
    elif "comma" in tweaks:
        commas = [m.start() for m in re.finditer(r", ", t)]
        if commas:
            k = r.choice(commas)
            t = t[:k] + t[k + 1:]
    if "dots" in tweaks:  # точки внутри → ничего или многоточие
        t = re.sub(r"\. (?=\S)", lambda m: r.choice([" ", ".. ", "... ", ". "]), t)
    if "typo" in tweaks:
        t = typo(t)
    if "typo2" in tweaks:
        t = typo(t)
    if "space" in tweaks:
        gaps = [m.start() for m in re.finditer(r"[,.] ", t)]
        if gaps:
            k = r.choice(gaps)
            t = t[:k + 1] + r.choice(["", "  "]) + t[k + 2:]
    if "nodot" in tweaks:
        t = t.rstrip(".")
    if "tail" in tweaks and not re.search(r"[)(🙏]$|:\($", t):
        t = t.rstrip(".") + r.choice([" 🙏", ")", " (", " 🙏🙏", "))", " ((", "!!"])
    return t


_MALE_A = {"илья", "никита", "кузьма", "фома", "лука", "саша", "миша", "женя"}
_FEM_FORMS = [("уверен ", "уверена "), ("не хотел ", "не хотела "), ("благодарен", "благодарна"), ("перегнул", "перегнула"),
              ("написал ", "написала "), ("писал ", "писала "), ("побеспокоил", "побеспокоила"),
              ("задел ", "задела "), ("контактировал", "контактировала")]


def _is_female(acc: dict | None) -> bool:
    """По имени из ярлыка/имени в TG: «Полина633» → да, «Никита634» → нет."""
    raw = ((acc or {}).get("tg_name") or (acc or {}).get("label") or "").strip()
    first = re.sub(r"[^а-яё]", "", (raw.split() or [""])[0].lower())
    return bool(first) and first[-1] in "ая" and first not in _MALE_A


def _gender_ru(text: str, acc: dict | None) -> str:
    if not _is_female(acc):
        return text
    for m, f in _FEM_FORMS:
        text = text.replace(m, f)
    return text


def _log(msg: str) -> None:
    print(f"[appeal] {msg}", flush=True)


# ---------- язык и текст ----------

def detect_lang(texts: list[str], country: str | None) -> str:
    """Язык переписки номера; без переписки — язык страны, иначе английский."""
    joined = " ".join(t for t in texts if t)
    letters = [ch for ch in joined if ch.isalpha()]
    if len(letters) >= 20:
        cyr = sum(1 for ch in letters if "а" <= ch.lower() <= "я" or ch.lower() == "ё")
        if cyr / len(letters) > 0.5:
            return "ru"
        low = f" {joined.lower()} "
        if re.search(r"[ñ¿¡]| hola | gracias | usted | por favor ", low):
            return "es"
        if re.search(r"[ãõ]| obrigad| você ", low):
            return "pt"
        return "en"
    return _COUNTRY_LANG.get((country or "").lower(), "en")


def account_lang(conn, acc: dict) -> str:
    rows = conn.execute("SELECT text FROM messages WHERE account_id=? AND direction='out' "
                        "AND COALESCE(text,'')<>'' ORDER BY id DESC LIMIT 15", (acc["id"],)).fetchall()
    country = acc.get("country")
    if not country:
        import phone_geo
        country = phone_geo.detect(acc.get("phone"))
    return detect_lang([r["text"] for r in rows], country)


def appeal_text(lang: str, acc: dict | None = None) -> str:
    """Короткий человеческий текст апелляции. Каждый раз новый; никогда не бросает."""
    pool = _FALLBACK.get(lang) or _FALLBACK["en"]
    try:
        import config
        from agent import llm
        spec = config.MODEL
        if not llm.available(spec):
            return _humanize(_gender_ru(random.choice(pool), acc))
        name = ((acc or {}).get("first_name") or (acc or {}).get("label") or "").strip()
        out = llm.text(
            spec,
            system=(
                f"Ты обычный человек, чей Telegram-аккаунт заморозили. Напиши обращение в поддержку "
                f"Telegram на {_LANG_NAME.get(lang, 'английском')} языке, 2–4 коротких предложения, "
                "как живой человек пишет с телефона: без канцелярита, без списков, без кавычек; "
                "допустимы мелкие огрехи — строчная буква в начале, пропущенная запятая, одна опечатка, "
                "скобочка ) или ( , максимум один эмодзи. Манера на этот раз: {manner}. Смысл: считаешь заморозку ошибкой, пользуешься Telegram как обычно — для работы и "
                "общения; спокойно просишь проверить и снять ограничение. НЕ извиняйся, НЕ оправдывайся, "
                "НЕ обещай исправиться и не признавай нарушений. "
                "НЕ выдумывай фактов (что взломали, что никому не писал, что кто-то другой пользовался). "
                "Формулировки каждый раз свои, образец ниже не копируй — только почувствуй тон. "
                "Верни только текст обращения."
            ).replace("{manner}", random.choice(_MANNERS)),
            messages=[{"role": "user", "content": f"Образец тона: {random.choice(pool)}\n"
                                                   f"Пиши от лица {'женщины' if _is_female(acc) else 'мужчины'}.\n"
                                                   f"Имя (можно не упоминать): {name or '—'}. "
                                                   f"Вариант №{random.randint(1, 999)}."}],
            max_tokens=250, timeout=20.0,
        )
        out = " ".join((out or "").split()).strip('"«» ')
        return _humanize(out if 40 <= len(out) <= 700 else _gender_ru(random.choice(pool), acc))
    except Exception as e:  # noqa: BLE001
        _log(f"текст через LLM не вышел: {e}")
        return _humanize(_gender_ru(random.choice(pool), acc))


# ---------- разбор ответов бота ----------

def _norm(s: str) -> str:
    return re.sub(r"[^\w\s']", " ", (s or "").lower()).strip()


def pick_button(labels: list[str]) -> int | None:
    """Индекс кнопки, ведущей к апелляции, или None."""
    best, best_score = None, 0
    for i, lab in enumerate(labels):
        n = _norm(lab)
        if not n:
            continue
        words = n.split()
        if any(n == x or n.startswith(x + " ") for x in _NO) and not any(m in n for m in _GO_LONG):
            continue
        score = 0
        if any(m in n for m in _GO_LONG):
            score = 2
        elif n in _GO_SHORT or (words and words[0] in _GO_SHORT):
            score = 1
        if score > best_score:
            best, best_score = i, score
    return best


def asks_text(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low for m in _ASK_TEXT)


def is_done(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low for m in _DONE)


def is_free(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low for m in _FREE)


_CAPTCHA = ("verify you are a human", "captcha", "подтвердите, что вы человек", "не робот",
            "eres humano", "você é humano")


def captcha_link(m) -> str | None:
    """Бот просит пройти проверку «я человек» (telegram.org/captcha, Cloudflare). Её проходит
    только живой оператор в своём браузере — ссылку отдаём в пульт."""
    body = (getattr(m, "message", None) or "")
    urls = [getattr(e, "url", None) for e in (getattr(m, "entities", None) or [])]
    urls += [getattr(b, "url", None) for row in (getattr(m, "buttons", None) or []) for b in row]
    urls += _URL.findall(body)
    urls = [u for u in urls if u]
    for u in urls:
        if "captcha" in u.lower():
            return u
    if any(k in body.lower() for k in _CAPTCHA):
        return urls[0] if urls else ""
    return None


def find_link(text: str, buttons: list) -> str | None:
    for b in buttons:
        url = getattr(b, "url", None)
        if url and "spambot" not in url.lower():
            return url
    for m in _URL.findall(text or ""):
        if "spambot" not in m.lower():
            return m
    return None


def _web_button(buttons: list) -> bool:
    """Кнопка-мини-приложение (WebView) или ссылка: в ней капча/форма — руками."""
    for b in buttons:
        raw = getattr(b, "button", None)
        if type(raw).__name__ in ("KeyboardButtonWebView", "KeyboardButtonSimpleWebView",
                                  "KeyboardButtonUrl", "KeyboardButtonUrlAuth"):
            return True
    return False


# ---------- диалог ----------

async def _pause(lo: float = 4, hi: float = 14) -> None:
    await asyncio.sleep(random.uniform(lo, hi))


async def _typing(client, seconds: float) -> None:
    try:
        async with client.action(BOT, "typing"):
            await asyncio.sleep(seconds)
    except Exception:  # noqa: BLE001 — статус «печатает» не обязателен
        await asyncio.sleep(seconds)


async def _wait_bot(client, seen: set, timeout: float = 25.0):
    """Ждём новое/изменённое сообщение бота. Возвращает Message или None."""
    loop = asyncio.get_event_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        await asyncio.sleep(2.5)
        msgs = await client.get_messages(BOT, limit=4)
        for m in msgs:                      # от новых к старым
            if m.out:
                continue
            sig = (m.id, m.message or "", len(m.buttons or []))
            if sig not in seen:
                seen.add(sig)
                return m
    return None


# Вопросы бота ПОСЛЕ текста апелляции (живой диалог 07.12.2026: «Please enter your full
# legal name.»). Ключ — что отвечать из answers; неизвестный вопрос — стоп, нужны руки.
_FIELDS = {
    "name": ("legal name", "full name", "your name", "полное имя", "фио", "имя и фамил",
             "nombre completo", "nome completo"),
    "email": ("e-mail", "email", "почт", "correo"),
    "year": ("what year", "which year", "valid year", "sign up for telegram", "signed up", "registered",
             "в каком году", "год регистрац"),
    # Живой диалог 09.12.2026: «Please provide a brief general description outlining how you
    # discovered Telegram and, if applicable, who invited you to join».
    "discover": ("discovered telegram", "who invited", "how did you find", "how you found",
                 "как вы узнали", "кто пригласил", "como conociste", "quien te invito"),
}

# «Как узнали о Telegram»: смысл один — для работы, клиенты и коллеги там. Без выдуманных
# людей и имён (решение 09.12.2026: не врать в анкете), формулировка у каждого номера своя.
_DISCOVER = {
    "en": ["I started using Telegram for work, most of my clients and colleagues are there, so I installed it to stay in touch with them.",
           "colleagues at work used it for chats and calls, so I joined too. nobody special invited me, it was just needed for work",
           "Mostly for work. People I work with kept sending me Telegram links, so I eventually signed up",
           "Clients and coworkers communicate there, it was easier to install it than to keep using other apps",
           "I found it because a lot of work groups and channels are on Telegram, so I made an account"],
    "ru": ["начал пользоваться для работы, почти все клиенты и коллеги в телеграме, поэтому и установил",
           "коллеги по работе общались в телеграме, вот и я зарегистрировался. специально никто не приглашал",
           "В основном для работы: люди, с которыми работаю, постоянно присылали ссылки на телеграм, пришлось завести",
           "Клиенты и коллеги переписываются там, проще было поставить телеграм, чем сидеть в других мессенджерах",
           "узнал потому что много рабочих чатов и каналов в телеграме, так и завел аккаунт"],
    "es": ["empece a usar telegram por trabajo, casi todos mis clientes y colegas estan ahi",
           "mis compañeros de trabajo lo usaban para los chats, asi que me uni tambien. nadie en especial me invito",
           "Mas que nada por trabajo, la gente con la que trabajo me mandaba links de telegram y al final me registre"],
}


def discover_text(lang: str) -> str:
    return _humanize(random.choice(_DISCOVER.get(lang) or _DISCOVER["en"]))


# ---------- открытые вопросы анкеты ----------
# Бот задаёт и открытые вопросы («опишите, как вы обычно пользуетесь Telegram» и т. п.,
# живой диалог 09.12.2026). Отвечаем по НАСТОЯЩИМ данным номера из базы: в каких чатах
# состоит, читает ли ленту, пишет ли людям. Ничего не выдумываем (людей, имён, событий).
# Просьбы о документах, фото, коде, ссылке на форму — не ответ текстом: стоп, нужны руки.
_HUMAN_ONLY = ("document", "passport", "id card", "photo", "selfie", "upload", "attach",
               "screenshot", "code", "captcha", "документ", "паспорт", "фото", "скриншот",
               "код ", "капч")
MAX_OPEN_ANSWERS = 5


def account_facts(conn, acc: dict) -> str:
    """Короткая сводка о том, как номер реально используется — опора для ответов."""
    aid = acc["id"]
    n_chats = conn.execute("SELECT COUNT(*) n FROM chats WHERE joined_by=?", (aid,)).fetchone()["n"]
    topics = [r["topic"] for r in conn.execute(
        "SELECT topic, COUNT(*) c FROM chats WHERE joined_by=? AND COALESCE(topic,'')<>'' "
        "GROUP BY topic ORDER BY c DESC LIMIT 4", (aid,))]
    n_out = conn.execute("SELECT COUNT(*) n FROM messages WHERE account_id=? AND direction='out'",
                         (aid,)).fetchone()["n"]
    n_in = conn.execute("SELECT COUNT(*) n FROM messages WHERE account_id=? AND direction='in'",
                        (aid,)).fetchone()["n"]
    warm = conn.execute("SELECT COUNT(*) n FROM events WHERE account_id=? AND type='warm_run'",
                        (aid,)).fetchone()["n"]
    voice = conn.execute("SELECT COUNT(*) n FROM messages WHERE account_id=? AND "
                         "COALESCE(media_mime,'') LIKE 'audio%'", (aid,)).fetchone()["n"]
    many = "в паре десятков" if n_chats < 30 else "в нескольких десятках" if n_chats < 80 else "во многих"
    # рекламные/«заработковые» темы в анкету не тащим — только нейтральные
    bad = ("арбитраж", "крипт", "пиар", "спам", "реклам", "заработ", "ставк", "казино")
    topics = [t for t in topics if not any(b in (t or "").lower() for b in bad)][:3]
    parts = [f"состоит {many} групповых чатах" + (f" (темы: {', '.join(topics)})" if topics else
                                                     " (в основном бизнес и работа)")]
    if warm:
        parts.append("регулярно листает ленту каналов, читает посты, ставит реакции")
    if n_out or n_in:
        parts.append(f"переписывается по работе в личке (отправлено ~{n_out}, получено ~{n_in} сообщений)")
    if voice:
        parts.append("иногда голосовые")
    return "; ".join(parts)


def open_answer(question: str, facts: str, lang: str) -> str | None:
    """Ответ на открытый вопрос анкеты по фактам номера. None — отвечать нельзя/нечем."""
    low = (question or "").lower()
    if any(m in low for m in _HUMAN_ONLY):
        return None
    try:
        import config
        from agent import llm
        if not llm.available(config.MODEL):
            return None
        out = llm.text(
            config.MODEL,
            system=(
                "Ты владелец Telegram-аккаунта и отвечаешь на вопрос анкеты апелляции Telegram. "
                f"Пиши на {_LANG_NAME.get(lang, 'английском')} языке, 1–3 коротких предложения, "
                "разговорно, как с телефона, без списков и кавычек. Опирайся ТОЛЬКО на факты об "
                "аккаунте ниже. Не выдумывай людей, имён, компаний, событий, дат и цифр; не называй "
                "конкретные чаты и точные количества. Не извиняйся и не оправдывайся. Если вопрос нельзя честно "
                "ответить по фактам — верни ровно слово SKIP."),
            messages=[{"role": "user", "content": f"Факты об аккаунте: {facts}\n\nВопрос: {question}"}],
            max_tokens=200, timeout=20.0,
        )
        out = " ".join((out or "").split()).strip('"«» ')
        if not out or out.upper().startswith("SKIP") or len(out) > 600:
            return None
        return _humanize(out)
    except Exception as e:  # noqa: BLE001
        _log(f"открытый ответ не вышел: {e}")
        return None

# Telegram выдаёт id по возрастанию — по нему год регистрации оценивается грубо.
# Купленный номер регистрировал продавец, точной даты мы не знаем, поэтому отвечаем
# «примерно» — так же, как спрашивает сам бот.
_ID_YEARS = [(1_000_000_000, 2019), (2_000_000_000, 2021), (5_000_000_000, 2021),
             (6_000_000_000, 2022), (6_600_000_000, 2023), (7_400_000_000, 2024),
             (8_000_000_000, 2025)]


def year_from_id(uid: int) -> int:
    for bound, year in _ID_YEARS:
        if uid < bound:
            return year
    return 2026


# Бот принимает только число: на «примерно 2026» ответил «Please send me a valid year.» (09.12.2026)
_YEAR_PHRASES = {"en": "{y}"}


def field_asked(text: str) -> str | None:
    low = (text or "").lower()
    for key, marks in _FIELDS.items():
        if any(m in low for m in marks):
            return key
    return None


async def run_appeal(client, text_fn, answers: dict | None = None, open_fn=None) -> dict:
    """Пройти диалог с @SpamBot до конца. text_fn() -> str даёт текст апелляции (зовётся
    один раз, когда бот просит описать). answers — ответы на анкету бота после текста
    ({"name": ..., "email": ...}); нет ответа на вопрос — стоп needs_human с вопросом.
    «sent» — только когда бот явно подтвердил приём. Возвращает {status, transcript, link,
    text, question}."""
    answers = answers or {}
    n_open = 0
    tr: list[str] = []
    seen: set = set()
    for m in await client.get_messages(BOT, limit=4):
        seen.add((m.id, m.message or "", len(m.buttons or [])))
    sent_text = None

    async def say(msg: str) -> None:
        await _typing(client, random.uniform(1.5, 3.5) if len(msg) < 10
                      else min(40.0, 3 + len(msg) / random.uniform(9, 14)))
        await client.send_message(BOT, msg)
        tr.append(f"› {msg}")

    def result(status: str, link: str | None = None, question: str | None = None) -> dict:
        return {"status": status, "transcript": "\n".join(tr), "link": link, "text": sent_text,
                "question": question}

    await _pause(2, 6)
    await say("/start")
    for _ in range(MAX_STEPS):
        m = await _wait_bot(client, seen)
        if m is None:
            # Бот замолчал после нашего ответа — подтверждения нет, «подана» не пишем.
            return result("needs_human" if sent_text else "failed")
        body = m.message or ""
        buttons = [b for row in (getattr(m, "buttons", None) or []) for b in row]
        labels = [b.text for b in buttons]
        tr.append(f"‹ {body}" + (f"\n  [{' | '.join(labels)}]" if labels else ""))

        cap = captcha_link(m)
        if cap is not None:
            if cap:
                tr.append(f"  ссылка: {cap}")
            return result("captcha", cap or None, question=body[:300])
        if sent_text:
            # После текста бот или подтверждает приём, или задаёт вопросы анкеты.
            key = field_asked(body)
            if is_done(body) and not key and not buttons:
                return result("sent")
            if key == "year" and not answers.get("year"):
                try:
                    y = year_from_id((await client.get_me()).id)
                    answers["year"] = _YEAR_PHRASES.get(answers.get("_lang", "en"),
                                                        _YEAR_PHRASES["en"]).format(y=y)
                except Exception:  # noqa: BLE001
                    pass
            if key == "discover" and not answers.get("discover"):
                answers["discover"] = discover_text(answers.get("_lang", "en"))
            if key and answers.get(key):
                await _pause(6, 18)
                await say(answers[key])
                continue
            idx = pick_button(labels)
            if idx is not None and not _web_button([buttons[idx]]):
                await _pause(3, 9)
                await buttons[idx].click()
                tr.append(f"› [нажал: {labels[idx]}]")
                continue
            # Открытый вопрос (опишите, расскажите…) — ответ по фактам номера.
            if open_fn and not buttons and not key and n_open < MAX_OPEN_ANSWERS \
                    and not find_link(body, buttons):
                ans = await asyncio.get_event_loop().run_in_executor(None, open_fn, body)
                if ans:
                    n_open += 1
                    await _pause(10, 25)
                    await say(ans)
                    continue
            return result("needs_human", find_link(body, buttons), question=body[:300])
        if is_free(body) and not buttons:
            return result("already_ok")
        idx = pick_button(labels)
        if idx is not None and not _web_button([buttons[idx]]):
            await _pause(3, 9)
            await buttons[idx].click()
            tr.append(f"› [нажал: {labels[idx]}]")
            continue
        if asks_text(body):
            await _pause(5, 15)
            sent_text = text_fn()
            await say(sent_text)
            continue
        link = find_link(body, buttons)
        if link or _web_button(buttons):
            return result("needs_human", link)
        if is_done(body):
            return result("sent")
        return result("needs_human")
    return result("needs_human")


# ---------- учёт ----------

def frozen_since(conn, acc_id: int) -> str | None:
    """Когда номер заморожен (первое «❄️ Заморожен» после последней разморозки).
    accounts.frozen_at не годится: его переписывают при каждой проверке."""
    r = conn.execute(
        "SELECT MIN(ts) t FROM events WHERE account_id=? AND title LIKE '❄️ Заморожен%' "
        "AND ts > COALESCE((SELECT MAX(ts) FROM events WHERE account_id=? "
        "AND title LIKE '✅ Разморожен%'), '')", (acc_id, acc_id)).fetchone()
    return r["t"] if r and r["t"] else None


def _save(acc: dict, res: dict, how: str) -> None:
    with database.get_conn() as conn:
        conn.execute("UPDATE accounts SET appeal_at=datetime('now'), appeal_status=?, appeal_log=?, "
                     "appeal_link=? WHERE id=?", (res["status"], (res["transcript"] or "")[:8000],
                                                  res.get("link"), acc["id"]))
        if res["status"] == "sent":
            conn.execute("UPDATE accounts SET appeal_sent_at=datetime('now') WHERE id=?", (acc["id"],))
        who = acc.get("label") or acc.get("phone") or f"#{acc['id']}"
        title, level = {
            "sent": (f"📨 Апелляция подана ({how}): «{who}»", "info"),
            "already_ok": (f"✅ @SpamBot: ограничений нет — «{who}»", "good"),
            "needs_human": (f"✋ Апелляция требует рук: «{who}»", "warn"),
            "captcha": (f"🧩 Апелляция ждёт галочку «я человек»: «{who}»", "warn"),
        }.get(res["status"], (f"⚠️ Апелляция не прошла: «{who}»", "warn"))
        if res["status"] == "captcha":
            text = (f"Анкета пройдена, осталась проверка «я человек»: {res.get('link') or 'ссылка в переписке'} — "
                    "открой карточку номера → «🧩 Пройти проверку», поставь галочку, дальше пульт сам.")
        elif res.get("link"):
            text = f"Бот отправил на форму: {res['link']}"
        elif res.get("question"):
            text = f"Бот спрашивает: «{res['question']}» — ответ не задан, апелляция не дошла до конца."
        else:
            text = res.get("text") or (res["transcript"] or "")[-400:]
        database.add_event(conn, "ban", title, text, level=level, account_id=acc["id"])


def draft(acc_id: int) -> dict:
    """Черновик текста для кнопки в карточке: владелец правит его и отправляет сам."""
    with database.get_conn() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (acc_id,)).fetchone()
        if not row:
            return {"ok": False, "error": "аккаунт не найден"}
        acc = dict(row)
        lang = account_lang(conn, acc)
        since = frozen_since(conn, acc_id) or acc.get("frozen_at")
    return {"ok": True, "lang": lang, "text": appeal_text(lang, acc), "frozen_since": since,
            "appeal_at": acc.get("appeal_at"), "appeal_status": acc.get("appeal_status"),
            "appeal_log": acc.get("appeal_log")}


_TRANSLIT = dict(zip(
    "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
    ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r",
     "s", "t", "u", "f", "kh", "ts", "ch", "sh", "shch", "", "y", "", "e", "yu", "ya"]))


def translit(text: str) -> str:
    """Кириллица → латиница («Василий» → «Vasiliy»), остальное как есть."""
    out = []
    for ch in text:
        lat = _TRANSLIT.get(ch.lower())
        if lat is None:
            out.append(ch)
        else:
            out.append(lat.capitalize() if ch.isupper() and lat else lat)
    return "".join(out)


def account_name(acc: dict, lang: str) -> str:
    """Имя как в профиле аккаунта (без цифр ярлыка). Апелляция не на русском —
    кириллицу переводим в латиницу: испанский текст с подписью «Василий» выглядит чужим."""
    raw = (acc.get("tg_name") or acc.get("label") or "").strip()
    nm = " ".join(re.sub(r"\d+", " ", raw).split())
    if nm and lang != "ru" and re.search(r"[а-яё]", nm.lower()):
        nm = translit(nm)
    return nm


# Решение владельца 09.12.2026: на «full legal name» отвечаем именем из профиля аккаунта.
APPEAL_NAME_DEFAULT = "@account"


def answers_for(conn, acc: dict, lang: str = "ru") -> dict:
    """Ответы на анкету @SpamBot после текста. Имя — настройка appeal_legal_name:
    «@account» (по умолчанию) = имя из профиля аккаунта с учётом языка; «-» = не
    отвечаем (стоп «нужны руки»); иначе — этот текст как есть.
    Почта — appeal_email (пусто = не отвечаем)."""
    out = {}
    mode = (database.get_setting(conn, "appeal_legal_name", APPEAL_NAME_DEFAULT) or "").strip()
    if mode == "@account":
        nm = account_name(acc, lang)
        if nm:
            out["name"] = nm
    elif mode and mode != "-":
        out["name"] = mode
    email = (database.get_setting(conn, "appeal_email", "") or "").strip()
    domain = (database.get_setting(conn, "appeal_email_domain", "") or "").strip().lstrip("@")
    if email:
        out["email"] = email
    elif acc.get("email"):
        out["email"] = acc["email"]
    elif domain:
        out["email"] = account_email(acc, domain)
    out["_lang"] = lang
    return out


def ensure_emails() -> int:
    """Выдать адрес на домене каждому аккаунту без него (новые после заливки, старые —
    разом при первом запуске). Домен — настройка appeal_email_domain. Сколько выдано."""
    with database.get_conn() as conn:
        domain = (database.get_setting(conn, "appeal_email_domain", "") or "").strip()
        if not domain:
            return 0
        rows = conn.execute("SELECT * FROM accounts WHERE COALESCE(email,'')='' "
                            "AND status<>'archived'").fetchall()
        taken = {r["email"] for r in conn.execute(
            "SELECT email FROM accounts WHERE COALESCE(email,'')<>''")}
        n = 0
        for r in rows:
            e = account_email(dict(r), domain)
            if e in taken:                         # тот же номер-хвост у двух — добавим id
                e = e.replace("@", f".{r['id']}@", 1)
            conn.execute("UPDATE accounts SET email=? WHERE id=?", (e, r["id"]))
            taken.add(e)
            n += 1
        return n


def account_email(acc: dict, domain: str) -> str:
    """Свой адрес каждому номеру на домене владельца с catch-all пересылкой: создавать
    ящики не нужно, все письма Telegram приходят в один ящик. vasiliy.5493@домен —
    имя из профиля латиницей + 4 последние цифры номера (у 30 «Василиев» адреса разные)."""
    nm = translit(account_name(acc, "en")).lower()
    nm = re.sub(r"[^a-z]+", ".", nm).strip(".") or "user"
    tail = re.sub(r"\D", "", acc.get("phone") or "")[-4:] or str(acc.get("id") or "")
    return f"{nm}.{tail}@{domain.strip().lstrip('@').lower()}"


def appeal_account(acc_id: int, how: str = "вручную", force: bool = False,
                   text: str | None = None) -> dict:
    """Подать апелляцию одного номера (блокирующе, до ~4 мин). Зовётся из потока.
    text — готовый текст владельца; без него сгенерируем на языке переписки."""
    with database.get_conn() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (acc_id,)).fetchone()
        if not row:
            return {"ok": False, "error": "аккаунт не найден"}
        acc = dict(row)
        if not acc.get("tg_session"):
            return {"ok": False, "error": "у аккаунта нет сессии"}
        # Повтор блокируем только после настоящей подачи; застрявшую на вопросе бота
        # (needs_human) или неудачную (failed) можно пройти снова сразу.
        if acc.get("appeal_at") and acc.get("appeal_status") in ("sent", "already_ok") and not force:
            last = datetime.strptime(acc["appeal_at"][:19], "%Y-%m-%d %H:%M:%S")
            if datetime.utcnow() - last < timedelta(days=REPEAT_DAYS):
                days = (datetime.utcnow() - last).days
                return {"ok": False, "error": f"апелляцию уже подавали {acc['appeal_at'][:16]} UTC "
                                              f"({days} дн. назад, статус: {acc.get('appeal_status')}). "
                                              f"Повторно — не раньше чем через {REPEAT_DAYS} дн.",
                        "transcript": acc.get("appeal_log")}
        lang = account_lang(conn, acc)
        answers = answers_for(conn, acc, lang)
        facts = account_facts(conn, acc)
        # «идёт сейчас» — пульт мигает ▶ на плашке, пока бот отвечает
        conn.execute("UPDATE accounts SET appeal_status='running' WHERE id=?", (acc_id,))

    def text_fn() -> str:
        return (text or "").strip() or appeal_text(lang, acc)

    try:
        res = _run_with_client(acc, lambda c: run_appeal(
            c, text_fn, answers, lambda q: open_answer(q, facts, lang)))
    except Exception as e:  # noqa: BLE001
        _log(f"#{acc_id}: {type(e).__name__}: {e}")
        with database.get_conn() as conn:
            conn.execute("UPDATE accounts SET appeal_at=datetime('now'), appeal_status='failed' "
                         "WHERE id=?", (acc_id,))
        return {"ok": False, "error": f"не удалось связаться с @SpamBot: {e}"}
    _save(acc, res, how)
    _log(f"#{acc_id} [{lang}] {how}: {res['status']}")
    return {"ok": True, "lang": lang, **res}


_DONE_BTN = ("done", "готово", "listo", "pronto", "tayyor")


def _judge(m) -> dict:
    body = m.message or ""
    cap = captcha_link(m)
    if cap is not None:
        return {"status": "captcha", "body": body, "link": cap or None, "fresh": True}
    if m.buttons:
        return {"status": "needs_human", "body": body}
    if is_done(body) or is_free(body):
        return {"status": "sent" if is_done(body) else "already_ok", "body": body}
    return {"status": "needs_human", "body": body}


async def read_result(client, press_done: bool = False) -> dict:
    """После галочки оператора. press_done — нажать под проверкой кнопку [Done]: без неё
    бот не отвечает (живой диалог 09.12.2026). Без press_done только читаем."""
    seen: set = set()
    last = None
    for m in await client.get_messages(BOT, limit=3):
        seen.add((m.id, m.message or "", len(m.buttons or [])))
        if not m.out and last is None:
            last = m
    if last is None:
        return {"status": "captcha", "body": ""}
    verdict = _judge(last)
    if verdict["status"] != "captcha" or not press_done:
        return verdict
    btns = [b for row in (last.buttons or []) for b in row]
    done = next((b for b in btns if _norm(b.text) in _DONE_BTN), None)
    if done is None:
        verdict["fresh"] = False
        return verdict
    await _pause(1, 3)
    await done.click()
    m = await _wait_bot(client, seen, timeout=30)
    # бот промолчал на [Done] — свежей ссылки нет, старая (из анкеты) скорее всего протухла
    return _judge(m) if m is not None else {"status": "captcha", "body": "", "fresh": False}


def check_after_captcha(acc_id: int, press_done: bool = True) -> dict:
    """Проверить, принял ли бот апелляцию после того, как оператор прошёл проверку."""
    with database.get_conn() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (acc_id,)).fetchone()
    if not row:
        return {"ok": False, "error": "аккаунт не найден"}
    acc = dict(row)
    try:
        r = _run_with_client(acc, lambda c: read_result(c, press_done))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"не удалось прочитать @SpamBot: {e}"}
    with database.get_conn() as conn:
        conn.execute("UPDATE accounts SET appeal_check_at=datetime('now') WHERE id=?", (acc_id,))
        if r["status"] == "captcha" and r.get("link") and r.get("fresh"):
            # ссылка на проверку живёт недолго (через ~час ведёт на главную telegram.org) —
            # держим в карточке последнюю, выданную ботом в ответ на [Done]
            conn.execute("UPDATE accounts SET appeal_link=? WHERE id=?", (r["link"], acc_id))
        if r["status"] != "captcha":
            log = ((acc.get("appeal_log") or "") + f"\n‹ {r['body']}")[:8000]
            conn.execute("UPDATE accounts SET appeal_status=?, appeal_log=?, appeal_at=datetime('now') "
                         "WHERE id=?", (r["status"], log, acc_id))
            who = acc.get("label") or acc.get("phone") or f"#{acc_id}"
            if r["status"] == "sent":
                conn.execute("UPDATE accounts SET appeal_sent_at=datetime('now') WHERE id=?", (acc_id,))
                database.add_event(conn, "ban", f"📨 Апелляция подана: «{who}»", r["body"][:400],
                                   level="info", account_id=acc_id)
            else:
                database.add_event(conn, "ban", f"✋ После проверки бот ответил: «{who}»",
                                   r["body"][:400], level="warn", account_id=acc_id)
    _log(f"#{acc_id} после проверки: {r['status']}")
    return {"ok": True, **r}


def _run_with_client(acc: dict, make_coro):
    """Через клиента слушателя (второго подключения не создаём); если номер не в
    слушателе — арендованный build_client (session_lease забирает номер у слушателя)."""
    from channels import listener
    loop, client = listener._LOOP, listener.CLIENTS.get(acc["id"])
    if loop is not None and client is not None:
        return asyncio.run_coroutine_threadsafe(make_coro(client), loop).result(timeout=300)

    async def _own():
        from telethon.sessions import StringSession
        from channels.telegram import build_client
        c = build_client(StringSession(acc["tg_session"]), acc.get("proxy"),
                         acc.get("api_id"), acc.get("api_hash"), account_id=acc["id"])
        await c.connect()
        try:
            if not await c.is_user_authorized():
                raise RuntimeError("сессия не авторизована")
            return await make_coro(c)
        finally:
            await c.disconnect()
    return asyncio.run(_own())


# ---------- автоподача ----------

# Грубый UTC-сдвиг страны: подаём только днём по времени номера.
_TZ = {"us": -6, "co": -5, "mx": -6, "br": -3, "ar": -3, "pe": -5, "cl": -4, "ve": -4,
       "ru": 3, "by": 3, "ua": 2, "kz": 5, "uz": 5, "kg": 6, "gb": 0, "de": 1, "pl": 1,
       "tr": 3, "in": 5, "id": 7, "vn": 7, "th": 7, "ph": 8}


def _local_hour(country: str | None) -> int:
    return (datetime.utcnow().hour + _TZ.get((country or "").lower(), 3)) % 24


def due_accounts(conn, rush: bool = False) -> list[dict]:
    """Замороженные дольше AUTO_AFTER_HOURS (в «рывке» — все), без апелляции за
    REPEAT_DAYS, живые, не родные."""
    rows = conn.execute(
        "SELECT * FROM accounts WHERE frozen_at IS NOT NULL AND status<>'archived' "
        "AND COALESCE(protected,0)=0 AND COALESCE(session_alive,1)<>0 "
        "AND COALESCE(tg_session,'')<>'' "
        "AND (appeal_at IS NULL "
        f" OR (appeal_status IN ('sent','already_ok') AND appeal_at < datetime('now','-{REPEAT_DAYS} day'))"
        " OR (appeal_status='failed' AND appeal_at < datetime('now','-1 day'))"
        # застрявшие на вопросе бота — снова, только когда задан ответ (имя)
        + (" OR (appeal_status='needs_human' AND appeal_at < datetime('now','-2 hour'))"
           if (database.get_setting(conn, "appeal_legal_name", APPEAL_NAME_DEFAULT) or "-").strip()
           not in ("", "-") else "")
        + ")").fetchall()
    out = []
    for r in rows:
        since = frozen_since(conn, r["id"]) or r["frozen_at"]
        if rush or since and since[:19] <= (datetime.utcnow() - timedelta(hours=AUTO_AFTER_HOURS)
                                    ).strftime("%Y-%m-%d %H:%M:%S"):
            out.append(dict(r))
    out.sort(key=lambda a: frozen_since(conn, a["id"]) or "")
    return out


def reset_stale() -> None:
    """При старте пульта: «идёт» без живого диалога (пульт перезапустили посреди) —
    вернуть в очередь, иначе мигающий ▶ висел бы вечно, а номер выпал бы из автоподачи."""
    with database.get_conn() as conn:
        conn.execute("UPDATE accounts SET appeal_status=CASE WHEN appeal_at IS NULL THEN NULL "
                     "ELSE 'failed' END WHERE appeal_status='running'")
        # Поданные до появления appeal_sent_at: дату берём из журнала (после последней разморозки).
        conn.execute(
            "UPDATE accounts SET appeal_sent_at=(SELECT MAX(e.ts) FROM events e "
            "WHERE e.account_id=accounts.id AND e.title LIKE '📨 Апелляция подана%' "
            "AND e.ts > COALESCE((SELECT MAX(u.ts) FROM events u WHERE u.account_id=accounts.id "
            "AND u.title LIKE '✅ Разморожен%'), '')) "
            "WHERE frozen_at IS NOT NULL AND appeal_sent_at IS NULL")


def tick() -> str | None:
    """Один проход автоподачи (раз в минуту): максимум ОДНА апелляция.

    Обычный режим: заморожен 72+ ч, днём по времени номера, 50–150 мин между номерами,
    не больше DAILY_CAP в сутки. «Рывок» (настройка appeal_rush=1, решение владельца
    09.12.2026 «по всем замороженным»): все замороженные сразу, без 72 ч, без суточного
    лимита и окна дня, но всё равно по одному с паузой 4–10 мин. Кончились — рывок гаснет."""
    with database.get_conn() as conn:
        if (database.get_setting(conn, "appeal_auto", "1") or "1") == "0":
            return None
        rush = (database.get_setting(conn, "appeal_rush", "0") or "0") == "1"
        if not rush:
            n24 = conn.execute("SELECT COUNT(*) n FROM accounts WHERE appeal_at >= "
                               "datetime('now','-1 day')").fetchone()["n"]
            if n24 >= DAILY_CAP:
                return None
        gap_key = "appeal_rush_gap_min" if rush else "appeal_next_gap_min"
        last = conn.execute("SELECT MAX(appeal_at) t FROM accounts").fetchone()["t"]
        gap = int(database.get_setting(conn, gap_key, "5" if rush else "60") or 5)
        if last and last[:19] > (datetime.utcnow() - timedelta(minutes=gap)).strftime("%Y-%m-%d %H:%M:%S"):
            return None
        cands = [a for a in due_accounts(conn, rush)
                 if rush or 10 <= _local_hour(a.get("country")) < 21]
        if not cands:
            if rush:
                database.set_setting(conn, "appeal_rush", "0")
                database.add_event(conn, "ban", "📨 Апелляции по всем замороженным пройдены",
                                   "Рывок закончен, дальше — обычная автоподача.", level="info")
            return None
        # следующий зазор между номерами — случайный, чтобы не было ровного шага
        database.set_setting(conn, gap_key, str(random.randint(4, 10) if rush else random.randint(50, 150)))
    acc = cands[0]
    res = appeal_account(acc["id"], how="авто")
    return f"#{acc['id']}: {res.get('status') or res.get('error')}"


def poll_captcha() -> str | None:
    """Номера в статусе captcha: раз в 10 мин на номер смотрим, ответил ли бот после галочки
    (оператор мог пройти проверку по ссылке из события, не нажимая «проверить» в пульте)."""
    with database.get_conn() as conn:
        r = conn.execute("SELECT id FROM accounts WHERE appeal_status='captcha' AND "
                         "COALESCE(appeal_check_at,'') < datetime('now','-10 minute') "
                         "ORDER BY appeal_check_at LIMIT 1").fetchone()
    if not r:
        return None
    acc = {"id": r["id"]}
    res = check_after_captcha(acc["id"], press_done=False)   # [Done] жмёт только оператор
    return f"#{acc['id']}: {res.get('status') or res.get('error')}"
