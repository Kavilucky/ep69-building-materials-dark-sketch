"""Загрузка каталога и словаря синонимов в PostgreSQL с векторами bge-m3 (эпизод 69, пример).

Запуск внутри compose (из папки с набором):
  docker compose run --rm -v "$PWD:/data:ro" estimator python load_catalog.py /data/catalog.csv /data/synonyms.csv

Файлы CSV: UTF-8, разделитель «;». catalog: sku;name;unit;price. synonyms: slang;sku.
"""
import csv
import os
import sys

import core

BATCH = 64


def read_rows(path, columns):
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter=";")
        missing = [c for c in columns if c not in (reader.fieldnames or [])]
        if missing:
            raise SystemExit(f"{path}: нет колонок {', '.join(missing)}")
        return [{c: (row.get(c) or "").strip() for c in columns} for row in reader]


def parse_catalog(rows):
    good, errors, seen = [], [], set()
    for n, r in enumerate(rows, 2):
        price = core.to_decimal(r["price"])
        if not r["sku"] or not r["name"]:
            errors.append(f"строка {n}: пустой артикул или название")
        elif r["sku"] in seen:
            errors.append(f"строка {n}: артикул {r['sku']} повторяется")
        elif price is None or price <= 0:
            errors.append(f"строка {n}: цена «{r['price']}» не читается")
        else:
            seen.add(r["sku"])
            good.append((r["sku"], r["name"], r["unit"], str(price)))
    return good, errors


def parse_synonyms(rows, skus):
    good, errors = set(), []
    for n, r in enumerate(rows, 2):
        key = core.norm(r["slang"])
        if not key:
            errors.append(f"синонимы, строка {n}: пустое слово")
        elif r["sku"] not in skus:
            errors.append(f"синонимы, строка {n}: артикула {r['sku']} нет в каталоге")
        else:
            good.add((key, r["sku"]))
    return sorted(good), errors


def main(catalog_path, synonyms_path):
    import psycopg

    from service import embed

    items, errors = parse_catalog(read_rows(catalog_path, ("sku", "name", "unit", "price")))
    synonyms, more = parse_synonyms(read_rows(synonyms_path, ("slang", "sku")), {i[0] for i in items})
    errors += more
    if errors:
        raise SystemExit("Загрузка отменена:\n" + "\n".join(errors[:30]))
    with psycopg.connect(host=os.environ.get("POSTGRES_HOST", "postgres"), dbname=os.environ["POSTGRES_DB"],
                         user=os.environ["POSTGRES_USER"], password=os.environ["POSTGRES_PASSWORD"]) as db:
        with db.cursor() as cur:
            # товары, которых нет в новом файле, снимаются с продажи, но остаются в старых сметах
            cur.execute("UPDATE catalog SET active = false")
            for i in range(0, len(items), BATCH):
                part = items[i:i + BATCH]
                for item, vec in zip(part, embed([p[1] for p in part])):
                    cur.execute(
                        "INSERT INTO catalog (sku, name, unit, price, embedding, active) VALUES (%s, %s, %s, %s, %s::vector, true) "
                        "ON CONFLICT (sku) DO UPDATE SET name = excluded.name, unit = excluded.unit, price = excluded.price, "
                        "embedding = excluded.embedding, active = true",
                        (*item, str(vec)))
                print(f"каталог: {min(i + BATCH, len(items))}/{len(items)}", flush=True)
            cur.execute("DELETE FROM synonyms")
            cur.executemany("INSERT INTO synonyms (slang, sku) VALUES (%s, %s)", synonyms)
    print(f"Готово: товаров {len(items)}, синонимов {len(synonyms)}.")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
