"""Правила сметы (эпизод 69, пример). Без сети и базы: всё, что здесь, проверяется test_core.py.

Модель только читает заявку и предлагает варианты. Статус строки, цены, количество и итог считает этот код.
Строка получает статус ok только при точном совпадении по словарю синонимов (или по вектору, если это
явно включено) и проверенном количестве. Всё остальное «янтарное» и ждёт кнопку менеджера.
"""
import json
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

MAX_LINES = 60
MAX_QTY = Decimal(1_000_000)
MAX_TEXT = 3900          # запас до лимита сообщения Telegram
MAX_BUTTON_ROWS = 20

DEFAULTS = {"auto_vector": False, "max_distance": 0.35, "min_gap": 0.05}

_UNITS = {
    "ноль": 0, "один": 1, "одна": 1, "одну": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5,
    "шесть": 6, "семь": 7, "восемь": 8, "девять": 9,
}
_TEENS = {
    "десять": 10, "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14,
    "пятнадцать": 15, "шестнадцать": 16, "семнадцать": 17, "восемнадцать": 18, "девятнадцать": 19,
}
_TENS = {
    "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50, "шестьдесят": 60, "семьдесят": 70,
    "восемьдесят": 80, "девяносто": 90,
}
_HUNDREDS = {
    "сто": 100, "двести": 200, "триста": 300, "четыреста": 400, "пятьсот": 500, "шестьсот": 600,
    "семьсот": 700, "восемьсот": 800, "девятьсот": 900,
}
_THOUSAND = {"тысяча", "тысячи", "тысяч", "тысячу"}

_UNIT_NAMES = {
    "меш": ("меш", "мешок", "мешка", "мешков", "мешки"),
    "шт": ("шт", "штук", "штука", "штуки", "штуку"),
    "лист": ("лист", "листа", "листов", "листы"),
    "уп": ("уп", "упак", "упаковка", "упаковки", "упаковок", "пачка", "пачки", "пачек"),
    "кг": ("кг", "килограмм", "килограмма", "килограммов"),
    "м": ("м", "метр", "метра", "метров"),
}


def norm(text):
    """Ключ для словаря синонимов: регистр, ё, знаки препинания и лишние пробелы не важны."""
    s = str(text or "").lower().replace("ё", "е")
    s = re.sub(r"[^0-9a-zа-я]+", " ", s)
    return " ".join(s.split())


def norm_unit(unit):
    u = norm(unit)
    if not u:
        return ""
    for base, forms in _UNIT_NAMES.items():
        if u in forms:
            return base
    return u


def to_decimal(value):
    if value is None or isinstance(value, bool):
        return None
    s = str(value).strip().replace(" ", "").replace(" ", "")
    if re.fullmatch(r"\d+,\d{1,2}", s):
        s = s.replace(",", ".")
    if not re.fullmatch(r"\d+(\.\d+)?", s):
        return None                       # «1,234», «около 30», «30-40» неоднозначны
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def numbers_in(text):
    """Числа, дословно присутствующие в тексте: цифрами или русскими словами."""
    s = str(text or "").lower().replace("ё", "е")
    found = set()
    for m in re.finditer(r"\d+(?:[.,]\d+)?", s):
        d = to_decimal(m.group(0))
        if d is not None:
            found.add(d)
    for m in re.finditer(r"(?<![\d.,])(\d{1,3}) (\d{3})(?![\d.,])", s):
        found.add(Decimal(m.group(1) + m.group(2)))

    total, current, rank, active = 0, 0, 9, False

    def flush():
        nonlocal total, current, rank, active
        if active:
            found.add(Decimal(total + current))
        total, current, rank, active = 0, 0, 9, False

    for w in re.findall(r"[а-я]+", s):
        if w in _THOUSAND:
            if total:
                flush()
            total, current, rank, active = max(current, 1) * 1000, 0, 9, True
            continue
        for table, value_rank, next_rank in ((_HUNDREDS, 3, 3), (_TENS, 2, 2), (_TEENS, 2, 1), (_UNITS, 1, 1)):
            if w in table:
                if active and value_rank >= rank:
                    flush()
                current += table[w]
                rank, active = next_rank, True
                break
        else:
            flush()
    flush()
    return found


def parse_model_lines(response):
    """Ответ модели (строка с JSON) превращается в строки заявки. Мусор даёт пустой список."""
    text = str(response or "")
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return []
    items = data.get("lines") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    lines = []
    for it in items:
        if not isinstance(it, dict):
            continue
        raw = " ".join(str(it.get("raw") or it.get("term") or "").split())[:120]
        term = " ".join(str(it.get("term") or "").split())[:80]
        unclear = bool(it.get("unclear")) or "?" in raw or "?" in term
        if not raw and not term:
            continue
        qty = to_decimal(it.get("qty"))
        lines.append({
            "raw": raw or term, "term": term or raw, "key": norm(term or raw),
            "qty": None if qty is None else str(qty), "unit": str(it.get("unit") or "")[:20], "unclear": unclear,
        })
    # лишние строки не выбрасываем молча: последняя строка предупреждает
    if len(lines) > MAX_LINES:
        rest = len(lines) - MAX_LINES + 1
        lines = lines[:MAX_LINES - 1]
        lines.append({"raw": f"не разобрано еще строк: {rest}", "term": "остаток заявки", "key": "",
                      "qty": None, "unit": "", "unclear": True})
    return lines


def assess_line(line, cand, source_text="", cfg=None):
    cfg = {**DEFAULTS, **(cfg or {})}
    reasons = []
    synonym = list((cand or {}).get("synonym") or [])
    vector = list((cand or {}).get("vector") or [])
    if line.get("unclear"):
        reasons.append("в заявке неразборчиво")
    chosen, method = None, "none"
    if synonym:
        chosen, method = synonym[0], "synonym"
        if len(synonym) > 1:
            reasons.append("у этого слова несколько артикулов")
    elif vector:
        chosen, method = vector[0], "vector"
        dist = float(chosen.get("distance", 9))
        gap = float(vector[1].get("distance", 9)) - dist if len(vector) > 1 else 9.0
        if not cfg["auto_vector"]:
            reasons.append("совпадение только по смыслу, не из словаря")
        elif dist > cfg["max_distance"]:
            reasons.append("слабое совпадение по смыслу")
        elif gap < cfg["min_gap"]:
            reasons.append("два похожих артикула")
    else:
        reasons.append("в каталоге не найдено")

    qty = to_decimal(line.get("qty"))
    if qty is None or qty <= 0:
        qty = None
        reasons.append("нет количества")
    elif qty > MAX_QTY:
        reasons.append("подозрительно большое количество")
    elif source_text and qty not in numbers_in(source_text):
        reasons.append("количество не найдено в тексте дословно")

    price = None
    if chosen:
        price = to_decimal(chosen.get("price"))
        if price is None or price <= 0:
            price = None
            reasons.append("в прайсе нет цены")
        asked, listed = norm_unit(line.get("unit")), norm_unit(chosen.get("unit"))
        if asked and listed and asked != listed:
            reasons.append(f"единица в заявке «{asked}», в прайсе «{listed}»")

    others = [c for c in synonym + vector if chosen and c.get("sku") != chosen.get("sku")]
    seen, alternatives = set(), []
    for c in others:
        if c.get("sku") not in seen:
            seen.add(c.get("sku"))
            alternatives.append({"sku": c.get("sku"), "name": c.get("name")})
    return {
        "no": line.get("no"), "raw": line.get("raw", ""), "term": line.get("term", ""),
        "qty": None if qty is None else str(qty), "unit": line.get("unit", ""),
        "sku": chosen.get("sku") if chosen else None, "name": chosen.get("name") if chosen else None,
        "list_unit": chosen.get("unit") if chosen else None,
        "price": None if price is None else str(price), "method": method,
        "status": "amber" if reasons else "ok", "reasons": reasons, "alternatives": alternatives[:3],
    }


def assess(lines, candidates, source_text="", cfg=None):
    by_no = {c.get("no"): c for c in candidates or []}
    out = []
    for i, line in enumerate(lines or [], 1):
        line = {**line, "no": line.get("no") or i}
        out.append(assess_line(line, by_no.get(line["no"]), source_text, cfg))
    return out


def can_accept(line):
    q, p = to_decimal(line.get("qty")), to_decimal(line.get("price"))
    return bool(line.get("sku") and q and q > 0 and p and p > 0)


def money(value):
    v = Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    s = f"{v:,.2f}".replace(",", " ").replace(".", ",")
    return s[:-3] if s.endswith(",00") else s


def line_sum(line):
    if not can_accept(line):
        raise ValueError(f"строка {line.get('no')} без артикула, количества или цены")
    return (to_decimal(line["qty"]) * to_decimal(line["price"])).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def total(lines):
    """Итог только по строкам ok и accepted. Янтарные и удалённые в сумму не входят."""
    return sum((line_sum(x) for x in lines if x.get("status") in ("ok", "accepted")), Decimal("0"))


def _qty(line):
    q = to_decimal(line.get("qty"))
    return "?" if q is None else format(q.normalize(), "f")


def _row(line):
    unit = line.get("list_unit") or line.get("unit") or ""
    return f"{line['sku']} {line['name']}: {_qty(line)} {unit} × {money(line['price'])} = {money(line_sum(line))} ₽"


def manager_text(state):
    lines = state.get("lines") or []
    out = [f"Заявка №{state['request_id']}: проверьте до выставления"]
    for x in lines:
        no, status = x["no"], x["status"]
        if status in ("ok", "accepted"):
            mark = "✅" if status == "ok" else "☑️ проверено"
            out.append(f"{mark} {no}. «{x['raw']}»\n    {_row(x)}")
        elif status == "dropped":
            out.append(f"✖ {no}. «{x['raw']}»: убрана из сметы")
        else:
            guess = f"{x.get('sku') or '—'} {x.get('name') or 'не найдено'}, кол-во {_qty(x)}"
            alt = "".join(f"\n    вариант: {a['sku']} {a['name']}" for a in x.get("alternatives") or [])
            hint = "" if can_accept(x) else f"\n    принять кнопкой нельзя: /fix {state['request_id']} {no} АРТИКУЛ КОЛИЧЕСТВО"
            out.append(f"🟠 {no}. «{x['raw']}»\n    предложение: {guess}\n    почему: {'; '.join(x.get('reasons') or [])}{alt}{hint}")
    amber = sum(1 for x in lines if x["status"] == "amber")
    dropped = sum(1 for x in lines if x["status"] == "dropped")
    out.append(f"Сумма проверенных строк: {money(total(lines))} ₽. Ждут решения: {amber}. Убрано: {dropped}.")
    if state.get("source_text"):
        out.append("Исходный текст: " + state["source_text"][:600])
    else:
        out.append("Фото сверьте глазами: модель может тихо ошибиться в цифре.")
    return "\n".join(out)


def manager_keyboard(state):
    rid, lines = state["request_id"], state.get("lines") or []
    rows = []
    for x in [x for x in lines if x["status"] == "amber"][:MAX_BUTTON_ROWS]:
        row = []
        if can_accept(x):
            row.append({"text": f"✓ строка {x['no']}", "callback_data": f"m:ok:{rid}:{x['no']}"})
        row.append({"text": f"✕ убрать {x['no']}", "callback_data": f"m:drop:{rid}:{x['no']}"})
        rows.append(row)
    ready = not any(x["status"] == "amber" for x in lines) and any(x["status"] in ("ok", "accepted") for x in lines)
    last = [{"text": "Отменить", "callback_data": f"m:cancel:{rid}:0"}]
    if ready:
        last.insert(0, {"text": "Выставить смету", "callback_data": f"m:send:{rid}:0"})
    rows.append(last)
    return {"inline_keyboard": rows}


def client_text(state):
    rows = [x for x in state.get("lines") or [] if x["status"] in ("ok", "accepted")]
    out = [f"Смета по заявке №{state['request_id']} (проверена менеджером)"]
    out += [f"{i}. {_row(x)}" for i, x in enumerate(rows, 1)]
    out.append(f"Итого: {money(total(rows))} ₽")
    gone = [x["raw"] for x in state.get("lines") or [] if x["status"] == "dropped"]
    if gone:
        out.append("Не вошли в смету: " + "; ".join(gone))
    return "\n".join(out)


def split_text(text, limit=MAX_TEXT):
    parts, cur = [], ""
    for row in text.split("\n"):
        while len(row) > limit:
            row, tail = row[:limit], row[limit:]
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(row)
            row = tail
        if cur and len(cur) + 1 + len(row) > limit:
            parts.append(cur)
            cur = row
        else:
            cur = f"{cur}\n{row}" if cur else row
    if cur:
        parts.append(cur)
    return parts


def _messages(chat_id, text, keyboard=None):
    parts = split_text(text)
    out = [{"chat_id": chat_id, "text": p} for p in parts]
    if keyboard and out:
        out[-1]["reply_markup"] = keyboard
    return out


def card(state):
    """Все исходящие сообщения по состоянию из базы."""
    state = state or {}
    out = []
    for r in state.get("replies") or []:
        out += _messages(r["chat_id"], r["text"])
    event, rid = state.get("event"), state.get("request_id")
    managers = state.get("managers") or []
    if event == "card":
        for m in managers:
            out += _messages(m, manager_text(state), manager_keyboard(state))
    elif event == "unreadable":
        for m in managers:
            out += _messages(m, f"Заявка №{rid} не разобрана ({state.get('note') or 'нет строк'}). "
                                f"Посчитайте вручную: клиент {state.get('client_name') or state.get('client_chat')}.",
                             {"inline_keyboard": [[{"text": "Отменить", "callback_data": f"m:cancel:{rid}:0"}]]})
        out += _messages(state["client_chat"], f"Заявку №{rid} передали менеджеру: автоматически разобрать не удалось.")
    elif event == "sent":
        out += _messages(state["client_chat"], client_text(state))
        for m in managers:
            out += _messages(m, f"Смета по заявке №{rid} отправлена клиенту: {money(total(state['lines']))} ₽.")
    elif event == "cancelled":
        out += _messages(state["client_chat"], f"Заявка №{rid} отменена менеджером.")
        for m in managers:
            out += _messages(m, f"Заявка №{rid} отменена.")
    return out
