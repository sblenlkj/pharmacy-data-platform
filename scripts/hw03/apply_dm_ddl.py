#!/usr/bin/env python3
"""Применить DDL служебного слоя витрин (dwh/ddl/01_dm_ctl.sql) + пустой
bootstrap стейта витрин.

Идемпотентно. Создаёт только отсутствующие ctl-таблицы и пустой стейт;
существующий checkpoint сохраняется. Флаг dm_bootstrap_empty исключает
данные при создании стейта, публикация выполняется только Airflow. Пустые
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
STATES = ("dm_state_delivery", "dm_state_sale_line", "dm_state_pharmacy")
# Явный пустой bootstrap, независимый от дат фактов.
EMPTY_STATE_VARS = '{"dm_bootstrap_empty": true}'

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
    cur.execute("SELECT table_name FROM iceberg.information_schema.tables "
                "WHERE table_schema = 'dm_staging'")
    present = {row[0] for row in cur.fetchall()}
    missing = [name for name in STATES if name not in present]
    conn.close()
    if not missing:
        log("DM STRUCTURES DONE (существующий checkpoint сохранён)")
        return 0

    from dbt.cli.main import dbtRunner

    log(f"пустой bootstrap отсутствующих таблиц: {missing}")
    result = dbtRunner().invoke([
        "run", *DBT_ARGS,
        "--select", " ".join("+" + name for name in missing),
        "--vars", EMPTY_STATE_VARS,
    ])
    if not result.success:
        return 1
    log("DM STRUCTURES DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
