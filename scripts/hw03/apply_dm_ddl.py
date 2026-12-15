#!/usr/bin/env python3
"""Применить DDL служебного слоя витрин (dwh/ddl/01_dm_ctl.sql) + пустой
bootstrap стейта витрин.

Идемпотентно (IF NOT EXISTS). Создаёт только пустые структуры — никакого
наполнения витрин вне Airflow: ctl-таблицы останутся пустыми, стейт-таблицы
dm_staging.dm_state_* создаются пустыми (бизнес-дата 1970-01-01 отсекает все
факты), чтобы первый запуск DAG-а опубликовал полную историю. Пустые
таблицы витрин datamart.* создаёт сам dbt при первой публикации DAG-ом.
"""
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DDL_PATH = REPO / "dwh" / "ddl" / "01_dm_ctl.sql"
DBT_ARGS = [
    "--project-dir", str(REPO / "dwh"),
    "--profiles-dir", str(REPO / "dwh"),
    "--target-path", "/tmp/dwh-dbt-target",
    "--log-path", "/tmp/dwh-dbt-logs",
    "--no-use-colors",
]
STATE_TAG_SELECT = "+tag:dm_state_delivery +tag:dm_state_sales"
# Дата до любых фактов: текущие снимки DDS пусты → стейт пуст → первый
# запуск DAG считает весь DDS «новым» и опубликует полную историю.
EMPTY_STATE_VARS = '{"dm_business_date": "1970-01-01"}'

TRINO = {
    "host": os.environ.get("TRINO_HOST", "trino"),
    "port": int(os.environ.get("TRINO_PORT", "8080")),
    "user": os.environ.get("TRINO_USER", "admin"),
    "catalog": os.environ.get("TRINO_CATALOG", "iceberg"),
}


def log(message):
    print(f"dm-init: {message}", flush=True)


def main():
    import trino.dbapi

    for attempt in range(6):
        try:
            conn = trino.dbapi.connect(
                host=TRINO["host"], port=TRINO["port"], user=TRINO["user"],
                catalog=TRINO["catalog"], timezone="UTC")
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.fetchall()
            break
        except Exception as exc:  # noqa: BLE001 — произвольный сбой клиента/координатора
            last = exc
            time.sleep(5)
    else:
        raise SystemExit(f"dm-init: trino недоступен ({TRINO['host']}): {last}")

    import re

    statements = []
    for line in DDL_PATH.read_text(encoding="utf-8").splitlines():
        code = re.sub(r"--.*$", "", line).strip()
        if not code:
            continue
        statements.append(code)
    script = "\n".join(statements)
    parts = [s.strip() for s in script.split(";") if s.strip()]
    for statement in parts:
        cur.execute(statement)
        cur.fetchall()
    log(f"применён {DDL_PATH.name} ({len(parts)} DDL)")
    conn.close()

    from dbt.cli.main import dbtRunner

    log("пустой bootstrap стейта витрин (dbt, бизнес-дата 1970-01-01)")
    result = dbtRunner().invoke([
        "run", *DBT_ARGS,
        "--select", STATE_TAG_SELECT,
        "--vars", EMPTY_STATE_VARS,
    ])
    if not result.success:
        return 1
    log("DM STRUCTURES DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
