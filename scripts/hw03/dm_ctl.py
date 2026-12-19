#!/usr/bin/env python3
"""Служебный слой витрин ДЗ-3: общий модуль журнала готовности DDS.

ctl.dds_readiness (dwh/ddl/01_dm_ctl.sql) — журнал загрузчика DDS для
сенсоров DAG: строка на (dataset, business_date), status loading|ready,
row_count — число фактов этого дня в физическом DDS (успешно загруженный
пустой день тоже ready). Модуль — единственное место соответствия
dataset → таблица факта и колонка времени (календарный день в
Europe/Moscow, полуоткрытые интервалы): его используют и загрузчик DDS
(scripts/load_dds — писатель), и сенсоры DAG (dags/dm_lib.py — читатель),
поэтому счётчики журнала и физического DDS всегда считаются одинаково.

Ничего не знает о подключении: функции принимают cursor trino.dbapi
(репозиторий смонтирован read-only и в tools, и в airflow — ADR-012).
"""
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DM_DDL_PATH = REPO / "dwh" / "ddl" / "01_dm_ctl.sql"

# dataset → (схема, таблица факта, колонка времени факта) в каталоге iceberg.
# Значения dataset совпадают с ctl.dds_readiness.dataset и ключами манифеста ДЗ-3.
DATASETS = {
    "purchases": ("dwh_detailed", "fact_purchase_line", "ordered_at"),
    "deliveries": ("dwh_detailed", "fact_movement", "moved_at"),
    "sales": ("dwh_detailed", "fact_sale_line", "receipt_dt"),
}


def day_expr(column):
    """Календарный день timestamp with time zone в Europe/Moscow."""
    return f"cast(at_timezone({column}, 'Europe/Moscow') as date)"


def fact_day_count_sql(dataset):
    """Число фактов датасета за календарный день (параметр — ISO-дата)."""
    schema, table, column = DATASETS[dataset]
    return (f"SELECT count(*) FROM iceberg.{schema}.{table} "
            f"WHERE {day_expr(column)} = CAST(? AS date)")


def ensure_ctl_tables(cursor):
    """Идемпотентно применить DDL служебного слоя витрин (01_dm_ctl.sql)."""
    lines = []
    for raw in DM_DDL_PATH.read_text(encoding="utf-8").splitlines():
        code = re.sub(r"--.*$", "", raw).strip()
        if code:
            lines.append(code)
    statements = [s.strip() for s in "\n".join(lines).split(";") if s.strip()]
    for statement in statements:
        cursor.execute(statement)
        cursor.fetchall()
    return len(statements)


def refresh_readiness_sql(dataset):
    """MERGE журнала готовности по фактическому DDS (реконсиляция).

    Для каждого дня — с фактами или пустого — в диапазоне наблюдения
    [первый факт, confirmed_through], а также каждого дня, уже отмеченного в журнале
    этого dataset (исчезнувшие дни пересчитываются в 0), пишется
    status='ready' с фактическим row_count. Пустые дни подтверждаются
    потому, что завершившаяся порция загрузчика их не заполнила
    («успешно загруженный пустой день тоже готов»): благодаря этому и
    суточный scheduled run дня без данных проходит сенсор, не занимая
    надолго слот max_active_runs. Дни до первого факта не подтверждаются —
    наблюдение тогда ещё не велось. Идемпотентно; вызывается загрузчиком
    DDS после успешной порции (и скриптом backfill_readiness для стендов,
    загруженных до появления журнала).
    """
    schema, table, column = DATASETS[dataset]
    day = day_expr(column)
    return f"""
MERGE INTO iceberg.ctl.dds_readiness t
USING (
    SELECT ? AS dataset, days.business_date, coalesce(cnt.n, 0) AS row_count
    FROM (
        SELECT business_date FROM iceberg.ctl.dds_readiness WHERE dataset = ?
        UNION
        SELECT CAST(? AS date)
        UNION
        SELECT cast(date_add('day', u.n, b.first_fact_day) AS date) AS business_date
        FROM (
            SELECT (SELECT min({day}) FROM iceberg.{schema}.{table}) AS first_fact_day
        ) b
        CROSS JOIN UNNEST(sequence(
            0, greatest(coalesce(date_diff('day', b.first_fact_day, CAST(? AS date)), -1), -1)
        )) AS u(n)
        WHERE b.first_fact_day IS NOT NULL
          AND date_add('day', u.n, b.first_fact_day) <= CAST(? AS date)
    ) days
    LEFT JOIN (
        SELECT {day} AS business_date, count(*) AS n
        FROM iceberg.{schema}.{table} GROUP BY 1
    ) cnt ON cnt.business_date = days.business_date
) s
ON t.dataset = s.dataset AND t.business_date = s.business_date
WHEN MATCHED THEN UPDATE
    SET status = 'ready', row_count = s.row_count,
        updated_at = current_timestamp(6)
WHEN NOT MATCHED THEN INSERT
    (dataset, business_date, status, row_count, updated_at)
    VALUES (s.dataset, s.business_date, 'ready', s.row_count,
            current_timestamp(6))
""".strip()


def observation_day():
    return datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat()


def mark_loading(cursor):
    cursor.execute("UPDATE iceberg.ctl.dds_readiness SET status='loading', "
                   "updated_at=current_timestamp(6)")
    cursor.fetchall()


def refresh_readiness(cursor, dataset, confirmed_through):
    """Called only after a known successful load/fixture, with its coverage date."""
    through = date.fromisoformat(str(confirmed_through)).isoformat()
    cursor.execute(refresh_readiness_sql(dataset),
                   [dataset, dataset, through, through, through])
    cursor.fetchall()
