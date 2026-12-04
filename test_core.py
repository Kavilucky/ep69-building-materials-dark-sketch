"""Локальные проверки правил сметы. Запуск: python test_core.py (сторонние пакеты не нужны).

База, Ollama, faster-whisper и Telegram здесь не участвуют: ответы моделей подставные.
"""
import base64
from decimal import Decimal

import core
import load_catalog
import service

passed = failed = 0


def ok(name, cond, extra=""):
    global passed, failed
    passed, failed = passed + bool(cond), failed + (not cond)
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  {extra}"))


D = Decimal
ok("нормализация слова", core.norm("  Пеноплекс «ПЯТЁРКА»! ") == "пеноплекс пятерка")
ok("единицы приводятся к одной форме", core.norm_unit("мешков") == "меш" and core.norm_unit("Штук.") == "шт")
ok("неоднозначные числа не принимаются", core.to_decimal("1,234") is None and core.to_decimal("30-40") is None and core.to_decimal("1,2") == D("1.2"))
n = core.numbers_in("ротбанд тридцать мешков, клопы тысяча штук")
ok("числа словами", n == {D(30), D(1000)}, n)
n = core.numbers_in("две тысячи пятьсот саморезов и двадцать пять листов, профиль 40, еще 1 000")
ok("составные числа", {D(2500), D(25), D(40), D(1000)} <= n, n)
ok("два числа подряд не складываются", core.numbers_in("двадцать тридцать") == {D(20), D(30)})
ok("пятерка не число", core.numbers_in("пеноплекс пятерка") == set())

lines = core.parse_model_lines('Вот: {"lines":[{"raw":"ротбанд 30 меш","term":"ротбанд","qty":30,"unit":"меш"},'
                               '{"raw":"??? 4,? уп","term":"???","qty":null,"unit":"уп"}]}')
ok("разбор ответа модели", len(lines) == 2 and lines[0]["qty"] == "30" and lines[0]["key"] == "ротбанд" and lines[1]["unclear"], lines)
ok("мусор вместо JSON дает пусто", core.parse_model_lines("не знаю") == [] and core.parse_model_lines('{"lines":"x"}') == [])
many = core.parse_model_lines('{"lines":[' + ",".join('{"term":"a","qty":1}' for _ in range(70)) + "]}")
ok("лишние строки не теряются молча", len(many) == core.MAX_LINES and many[-1]["unclear"] and "11" in many[-1]["raw"], many[-1])

mix = {"sku": "10482", "name": "Штукатурка гипсовая 30 кг", "unit": "меш", "price": "450.00"}
screw = {"sku": "22017", "name": "Саморез 4,2х13", "unit": "шт", "price": "1.20"}
xps = {"sku": "31550", "name": "XPS 50 мм", "unit": "лист", "price": "520.00"}
base = {"no": 1, "raw": "ротбанд 30 меш", "term": "ротбанд", "qty": "30", "unit": "мешков", "unclear": False}
a = core.assess_line(base, {"synonym": [mix], "vector": []})
ok("словарь и количество дают ok", a["status"] == "ok" and a["sku"] == "10482", a)
a = core.assess_line(base, {"synonym": [mix, {**mix, "sku": "10483"}], "vector": []})
ok("два артикула у слова: янтарь", a["status"] == "amber" and a["alternatives"][0]["sku"] == "10483", a)
vec = {"synonym": [], "vector": [{**screw, "distance": 0.1}, {**mix, "distance": 0.5}]}
a = core.assess_line({**base, "unit": "шт"}, vec)
ok("совпадение по смыслу по умолчанию ждет кнопку", a["status"] == "amber" and a["method"] == "vector", a)
ok("авто-режим пропускает уверенный вектор", core.assess_line({**base, "unit": "шт"}, vec, cfg={"auto_vector": True})["status"] == "ok")
close = {"synonym": [], "vector": [{**screw, "distance": 0.10}, {**mix, "distance": 0.11}]}
ok("авто-режим не берет два похожих", core.assess_line({**base, "unit": "шт"}, close, cfg={"auto_vector": True})["status"] == "amber")
ok("нет в каталоге", core.assess_line(base, {})["reasons"] == ["в каталоге не найдено"])
ok("нет количества", "нет количества" in core.assess_line({**base, "qty": None}, {"synonym": [mix]})["reasons"])
ok("другая единица", core.assess_line({**base, "unit": "кг"}, {"synonym": [mix]})["status"] == "amber")
ok("выдуманное моделью количество", core.assess_line(base, {"synonym": [mix]}, "ротбанд двадцать мешков")["status"] == "amber")
ok("количество подтверждено текстом", core.assess_line(base, {"synonym": [mix]}, "ротбанд тридцать мешков")["status"] == "ok")
ok("неразборчивая строка", core.assess_line({**base, "unclear": True}, {"synonym": [mix]})["status"] == "amber")
ok("нет цены в прайсе", core.assess_line(base, {"synonym": [{**mix, "price": None}]})["status"] == "amber")

rows = core.assess(
    [base, {"raw": "клопы 1000 шт", "term": "клопы", "qty": "1000", "unit": "шт"},
     {"raw": "пеноплекс 5ка", "term": "пеноплекс пятерка", "qty": None, "unit": ""}],
    [{"no": 1, "synonym": [mix]}, {"no": 2, "synonym": [screw]}, {"no": 3, "synonym": [xps]}])
ok("сквозной пример: две строки ok, одна янтарная", [r["status"] for r in rows] == ["ok", "ok", "amber"], rows)
ok("итог без янтарной строки", core.total(rows) == D("14700.00"), core.total(rows))
state = {"event": "card", "request_id": 5, "client_chat": 2, "managers": [1], "lines": rows}
msgs = core.card(state)
kb = msgs[-1]["reply_markup"]["inline_keyboard"]
flat = [b["callback_data"] for row in kb for b in row]
ok("пока есть янтарь, кнопки отправки нет", "m:send:5:0" not in flat and "m:drop:5:3" in flat and "m:ok:5:3" not in flat, flat)
ok("смета клиенту не уходит до решения", all(m["chat_id"] == 1 for m in msgs))
ok("подсказка /fix для строки без количества", "/fix 5 3" in msgs[0]["text"], msgs[0]["text"])
rows[2] = {**rows[2], "status": "accepted", "qty": "20", "reasons": []}
flat = [b["callback_data"] for row in core.card(state)[-1]["reply_markup"]["inline_keyboard"] for b in row]
ok("после решения появляется отправка", "m:send:5:0" in flat, flat)
sent = core.card({**state, "event": "sent", "status": "sent"})
ok("отправленная смета уходит клиенту с итогом", sent[0]["chat_id"] == 2 and "25 100 ₽" in sent[0]["text"], sent[0]["text"])
dropped = core.client_text({**state, "lines": rows[:2] + [{**rows[2], "status": "dropped"}]})
ok("убранная строка названа и не посчитана", "Не вошли в смету: пеноплекс 5ка" in dropped and "14 700 ₽" in dropped, dropped)
bad = core.card({"event": "unreadable", "request_id": 9, "client_chat": 2, "managers": [1], "lines": [], "note": "нет строк"})
ok("неразобранная заявка видна менеджеру и клиенту", {m["chat_id"] for m in bad} == {1, 2})
ok("чужому и пустому ничего не уходит", core.card({"event": "none"}) == [] and core.card(None) == [])
long_state = {**state, "lines": [{**rows[0], "no": i} for i in range(1, 61)]}
ok("длинная заявка режется на сообщения", all(len(m["text"]) <= 4096 for m in core.card(long_state)) and len(core.card(long_state)) > 1)
ok("callback_data до 64 байт", all(len(b["callback_data"].encode()) <= 64 for row in core.manager_keyboard({**state, "request_id": 10**14})["inline_keyboard"] for b in row))

reply = '{"lines":[{"raw":"клопы тысяча штук","term":"клопы","qty":1000,"unit":"шт"}]}'
voice = base64.b64encode(b"x").decode()
res = service.intake({"kind": "voice", "b64": voice}, ask=lambda **k: reply, vectorize=lambda t: [[0.1]] * len(t), listen=lambda d: "клопы тысяча штук")
ok("голосовое: расшифровка, строки, векторы", res["ok"] and res["source_text"] == "клопы тысяча штук" and res["lines"][0]["embedding"] == [0.1], res)


def boom(*a, **k):
    raise TimeoutError


res = service.intake({"kind": "photo", "b64": voice}, ask=boom)
ok("сбой модели не роняет сценарий", res["ok"] is False and "TimeoutError" in res["error"], res)
res = service.intake({"kind": "text", "text": "клопы 1000"}, ask=lambda **k: reply, vectorize=boom)
ok("без эмбеддингов остается словарь", res["ok"] and res["lines"][0]["embedding"] is None, res)

cat = load_catalog.read_rows("catalog_sample.csv", ("sku", "name", "unit", "price"))
items, errors = load_catalog.parse_catalog(cat)
syn, more = load_catalog.parse_synonyms(load_catalog.read_rows("synonyms_sample.csv", ("slang", "sku")), {i[0] for i in items})
ok("образцы каталога и словаря читаются", len(items) == 10 and len(syn) == 12 and not errors and not more, (errors, more))
_, errors = load_catalog.parse_catalog([{"sku": "1", "name": "a", "unit": "", "price": "1 200,5"}, {"sku": "1", "name": "b", "unit": "", "price": "5"}, {"sku": "2", "name": "c", "unit": "", "price": "дог."}])
ok("повтор артикула и нечитаемая цена отклоняются", len(errors) == 2, errors)

print(f"\n{passed}/{passed + failed}")
raise SystemExit(1 if failed else 0)
