"""Пул русских имён для массового оформления купленных аккаунтов.

Пары «Имя Фамилия» подобраны с согласованным родом (мужское имя — мужская
фамилия, женское — женская), чтобы не было нелепых сочетаний вроде «Иван
Иванова». Обычные, не редкие имена — не должны выделяться в переписке.
"""
from __future__ import annotations

import random

NAMES: list[str] = [
    # мужские
    "Александр Смирнов", "Дмитрий Кузнецов", "Максим Попов", "Сергей Волков",
    "Андрей Соколов", "Алексей Морозов", "Иван Новиков", "Никита Фёдоров",
    "Артём Егоров", "Илья Павлов", "Кирилл Семёнов", "Михаил Голубев",
    "Даниил Виноградов", "Егор Богданов", "Роман Воробьёв", "Владимир Орлов",
    "Павел Никитин", "Антон Захаров", "Игорь Борисов", "Олег Медведев",
    # женские
    "Анна Смирнова", "Мария Кузнецова", "Елена Попова", "Ольга Волкова",
    "Наталья Соколова", "Татьяна Морозова", "Ирина Новикова", "Светлана Фёдорова",
    "Юлия Егорова", "Екатерина Павлова", "Дарья Семёнова", "Виктория Голубева",
    "Полина Виноградова", "Ксения Богданова", "Алина Воробьёва", "Кристина Орлова",
    "Валентина Никитина", "Марина Захарова", "Людмила Борисова", "Софья Медведева",
    # --- второй набор пар (больше имён → меньше повторов по парку) ---
    # мужские
    "Константин Лебедев", "Григорий Соловьёв", "Фёдор Васильев", "Денис Зайцев",
    "Степан Павленко", "Тимофей Беляев", "Виктор Комаров", "Ярослав Гусев",
    "Леонид Киселёв", "Валентин Макаров", "Арсений Крылов", "Глеб Мельников",
    "Вадим Поляков", "Семён Громов", "Матвей Абрамов", "Георгий Виноградов",
    "Станислав Белов", "Евгений Тарасов", "Захар Орехов", "Руслан Герасимов",
    # женские
    "Вера Лебедева", "Галина Соловьёва", "Любовь Васильева", "Нина Зайцева",
    "Оксана Павленко", "Лидия Беляева", "Тамара Комарова", "Яна Гусева",
    "Евгения Киселёва", "Инна Макарова", "Алёна Крылова", "Регина Мельникова",
    "Диана Полякова", "Жанна Громова", "Элина Абрамова", "Вероника Белова",
    "Маргарита Тарасова", "Анастасия Орехова", "Алиса Герасимова", "Карина Романова",
]


# Пул собран парами по 20: [0:20] муж., [20:40] жен., [40:60] муж., [60:80] жен.
# Поэтому мужские/женские — не один срез, а чередующиеся блоки по 20.
_MALE_FIRST = {n.split()[0] for n in NAMES[0:20] + NAMES[40:60]}
_FEMALE_FIRST = {n.split()[0] for n in NAMES[20:40] + NAMES[60:80]}


# Мужские русские имена, оканчивающиеся на «а»/«я» (иначе суффиксная эвристика
# ниже ошибочно примет их за женские) — «Никита» и т.п.
_MALE_A_ENDING = {"никита", "илья", "фома", "кузьма", "лука", "савва", "данила", "гаврила"}

# Женские имена НА СОГЛАСНУЮ/«ь» — суффиксная эвристика (женское = -а/-я) их не ловит,
# и они молча падали в мужское по умолчанию. Самое частое — «Любовь».
_FEMALE_CONSONANT = {"любовь", "нинель", "адель", "эсфирь", "юдифь", "рахиль", "суламифь"}

_CYRILLIC = set("абвгдеёжзийклмнопрстуфхцчшщъыьэюя")


def _gender_by_surname(surname: str | None) -> str | None:
    """Пол по русской фамилии — надёжный сигнал для формата «Имя Фамилия» (купленные
    аккаунты): -ова/-ева/-ина/-ская → жен., -ов/-ев/-ин/-ский → муж. Женские окончания
    проверяем ПЕРВЫМИ: «Машков-а» содержит «Машков», иначе бы сматчился мужской суффикс."""
    s = "".join(ch for ch in (surname or "") if ch.isalpha()).lower()
    if len(s) < 3 or s[0] not in _CYRILLIC:
        return None
    if s.endswith(("ова", "ева", "ёва", "ина", "ына", "ская", "цкая")):
        return "female"
    if s.endswith(("ов", "ев", "ёв", "ин", "ын", "ский", "цкий")):
        return "male"
    return None


def gender_of(full_name: str | None) -> str | None:
    """«Дмитрий Кузнецов» -> 'male' по первому имени из пула NAMES (для персон аккаунтов).
    Для имён вне пула (реальные лиды) — суффиксная эвристика: женские русские имена почти
    всегда оканчиваются на «а»/«я» (кроме исключений выше). Не распознано (не кириллица/
    непонятно) -> None."""
    tokens = (full_name or "").strip().split()
    if not tokens:
        return None
    # срезаем цифры/пунктуацию: «Дарья268» → «Дарья», иначе не матчится с пулом
    # и пол (а значит и фото) выбирается случайно — «Дарья» получала мужское лицо
    first = "".join(ch for ch in tokens[0] if ch.isalpha())
    if not first:
        return None
    if first in _MALE_FIRST:
        return "male"
    if first in _FEMALE_FIRST:
        return "female"
    low = first.lower()
    if low in _MALE_A_ENDING:
        return "male"
    if low in _FEMALE_CONSONANT:
        return "female"
    # фамилия надёжнее суффикса имени: «Любовь Машкова» (Машкова → жен.), «Пётр Ильиных»
    if len(tokens) > 1:
        by_sur = _gender_by_surname(tokens[-1])
        if by_sur:
            return by_sur
    if low[-1] in ("а", "я") and low[0] in _CYRILLIC:
        return "female"
    if low[0] in _CYRILLIC:
        return "male"
    return None  # не кириллица (латиница/иное) — не гадаем


def sample_unique(n: int, exclude: set[str] | None = None) -> list[str]:
    """n уникальных имён из пула, по возможности НЕ совпадающих с уже занятыми по
    парку (exclude — множество полных «Имя Фамилия», обычно used_names_in_park()).

    Свободные имена отдаём первыми. Если свободных не хватает (пул кончился) —
    добираем из занятых, но всё равно без повторов внутри этого вызова. Так батчи
    перестают всем клеить одни и те же имена — именно похожесть ловит антиспам."""
    taken = {s.strip().lower() for s in (exclude or set())}
    pool = NAMES.copy()
    random.shuffle(pool)
    free = [nm for nm in pool if nm.lower() not in taken]
    rest = [nm for nm in pool if nm.lower() in taken]
    ordered = free + rest           # сначала свободные, потом — если не хватило
    out: list[str] = []
    i = 0
    while len(out) < n:
        if i >= len(ordered):       # пул исчерпан — перемешиваем и идём на второй круг
            random.shuffle(ordered)
            i = 0
        out.append(ordered[i])
        i += 1
    return out[:n]


def used_names_in_park(conn) -> set[str]:
    """Все «Имя Фамилия», уже занятые в парке (tg_name + label), в нижнем регистре —
    чтобы новое оформление не повторяло существующее имя. conn — открытое соединение."""
    taken: set[str] = set()
    try:
        rows = conn.execute("SELECT tg_name, label FROM accounts").fetchall()
    except Exception:  # noqa: BLE001 — нет таблицы/колонок → пустой набор, не роняем сборку
        return taken
    for r in rows:
        for v in (r["tg_name"] if "tg_name" in r.keys() else None,
                  r["label"] if "label" in r.keys() else None):
            s = (v or "").strip()
            if s and not s.startswith(("+", "#")):
                taken.add(s.lower())
    return taken


def used_usernames_in_park(conn) -> set[str]:
    """Все @username, уже занятые в парке, в нижнем регистре без «@»."""
    taken: set[str] = set()
    try:
        rows = conn.execute("SELECT username FROM accounts WHERE username IS NOT NULL").fetchall()
    except Exception:  # noqa: BLE001
        return taken
    for r in rows:
        s = (r["username"] or "").strip().lstrip("@").lower()
        if s:
            taken.add(s)
    return taken


# ГОСТ-подобная транслитерация для генерации Telegram @username из русского имени.
_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya",
}


def translit(text: str) -> str:
    """«Василий» → «vasiliy». Всё, что не кириллица/латиница/цифра — отбрасывается."""
    out = []
    for ch in text.lower():
        if ch in _TRANSLIT:
            out.append(_TRANSLIT[ch])
        elif ch.isascii() and (ch.isalnum()):
            out.append(ch)
    return "".join(out)


def phone_digits(phone: str | None, n: int = 3) -> str:
    """Последние n цифр номера («+7 928…» → «928»). Пусто, если номера нет."""
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    return digits[-n:] if len(digits) >= n else digits


def _name_only(full_name: str, default: str) -> str:
    """Первое слово имени БЕЗ хвостовых цифр: «Василий5328» → «Василий».

    Имя аккаунта уже может нести цифры номера (ярлык «Имя+цифры» — наш штатный
    формат, и он же попадает в tg_name). Клеить к такому имени цифры повторно
    значит получить «Василий53285328» в ярлыке и @vasiliy5328328 в нике — вид
    заведомо ботский. Срезаем то, что допишем сами."""
    first = (full_name or "").split()[0] if full_name else ""
    first = first.rstrip("0123456789")
    return first or default


def make_label(full_name: str, phone: str | None) -> str:
    """Внутренний ярлык для НАШЕЙ таблицы: «Имя» + последние цифры номера,
    например «Василий5328» — быстро узнать аккаунт по номеру, не путая с профилем
    в самом Telegram (там имя чистое, без цифр — см. accounts.tg_name)."""
    first = _name_only(full_name, "Акк")
    digits = phone_digits(phone, 4)
    return f"{first}{digits}" if digits else first


def make_username_base(full_name: str, phone: str | None) -> str:
    """База для Telegram @username: транслит имени + цифры номера, напр. «vasiliy85328».
    Обычный, не «спамный» вид ника — с именем и цифрами, как у живых людей.

    ВНИМАНИЕ: даёт ник, жёстко привязанный к ИМЕНИ. Если имена по парку совпадают
    (13 «Василиев» → 13 @vasiliy…), ники выходят однотипными — именно по этому
    Telegram и вычислил ферму 31.12. Для НОВОГО оформления используй
    make_varied_username(): там основа не всегда равна имени, и проверяется парк."""
    first = _name_only(full_name, "user")
    base = translit(first) or "user"
    digits = phone_digits(phone, 5)
    return f"{base}{digits}" if digits else base


# Нейтральные «человеческие» хвосты/основы для ника — так, как живые люди мешают
# имя с увлечением/городом/инициалами, а не «имя+номер» под копирку. Не бренды,
# не «спамные» слова — обычный фон.
_USERNAME_WORDS = (
    "pro", "live", "real", "online", "work", "time", "space", "world", "point",
    "daily", "note", "plus", "way", "zone", "life", "move", "day", "mind", "flow",
    "city", "home", "go", "me", "hub", "lab", "post", "wave", "trip", "club",
)

# Распространённые разделители в живых никах.
_USERNAME_SEP = ("", "", "", "_", ".", "_", "")  # чаще без разделителя


def _translit_initial(full_name: str) -> str:
    """Первая буква фамилии транслитом: «Василий Орлов» → «o». Пусто, если нет."""
    parts = (full_name or "").split()
    if len(parts) < 2:
        return ""
    t = translit(parts[-1])
    return t[0] if t else ""


def make_varied_username(full_name: str, phone: str | None, acc_id, taken: set[str]) -> str:
    """@username, РАЗНЫЙ у каждого аккаунта и НЕ всегда равный translit(имени).

    Зерно рандома = acc_id → у одного аккаунта ник стабилен между прогонами, но по
    парку основы, разделители и хвосты расходятся. Кандидаты берём из нескольких
    непохожих шаблонов (имя+цифры, имя+слово, слово+имя, инициал+фамилия, имя+инициал+
    цифры) и возвращаем ПЕРВЫЙ, которого ещё нет в taken (ники парка + локально занятые).

    taken — множество уже занятых ников парка (used_usernames_in_park), в нижнем
    регистре без «@»; мутируется (выбранный ник туда добавляется), чтобы в одном
    батче два аккаунта не взяли один ник. Проверку на стороне Telegram
    (CheckUsernameRequest) это не заменяет — только убирает совпадения ВНУТРИ парка."""
    taken = {t.lower().lstrip("@") for t in (taken or set())}
    rnd = random.Random(f"uname:{acc_id}:{full_name}")
    name = translit(_name_only(full_name, "user")) or "user"
    surn = translit((full_name or "").split()[-1]) if len((full_name or "").split()) > 1 else ""
    ini = _translit_initial(full_name)
    d5 = phone_digits(phone, 5)
    d4 = phone_digits(phone, 4)
    d3 = phone_digits(phone, 3)

    # Набор непохожих шаблонов. Порядок перемешиваем зерном аккаунта, так что у
    # соседних номеров «любимый» шаблон разный.
    patterns: list[str] = []

    def sep() -> str:
        return rnd.choice(_USERNAME_SEP)

    def add(s: str) -> None:
        s = "".join(ch for ch in s if ch.isascii() and (ch.isalnum() or ch in "_."))
        if 5 <= len(s) <= 32 and not s[0].isdigit():
            patterns.append(s)

    word = rnd.choice(_USERNAME_WORDS)
    word2 = rnd.choice(_USERNAME_WORDS)
    if name:
        add(name + sep() + (d4 or str(rnd.randint(10, 99))))
        add(name + sep() + word)
        add(word + sep() + name)
        add(name + sep() + word2 + str(rnd.randint(1, 9)))
    if ini and surn:
        add(ini + sep() + surn + (d3 or ""))
        add(surn + sep() + ini + str(rnd.randint(10, 99)))
    if surn:
        add(surn + sep() + word)
        add(word + sep() + surn + str(rnd.randint(1, 99)))
    rnd.shuffle(patterns)

    for cand in patterns:
        if cand.lower() not in taken:
            taken.add(cand.lower())
            return cand
    # всё занято локально — добираем случайным хвостом к имени/слову
    for _ in range(40):
        stem = rnd.choice([name, word, (surn or name)])
        cand = f"{stem}{rnd.randint(100, 99999)}"[:32]
        if cand.lower() not in taken:
            taken.add(cand.lower())
            return cand
    return (name + d5 + str(rnd.randint(10, 99)))[:32]
