"""Общая библиотека DAG витрин ДЗ-3 (ADR-012).

Последовательность задач DAG (task_id из hw03_submission.yaml):
сенсор `wait_dds` → подготовка staging `prep` (dbt run тега dm_prep_*) →
DQ кандидата `dq_checks` → публикация `publish` (dbt run тегов dm_publish_*
+ dm_contract_*: витрина и представления contract_dm — подъём стенда из
репозитория с нуля не требует отдельной команды создания представлений)
→ checkpoint (стейт dm_state_* + журнал ctl.dm_refresh_log).

Бизнес-дата: ручной запуск — dag_run.conf.business_date, штатный — день
завершившегося data interval (Europe/Moscow); now() не используется.
Модели читают только физический DDS и собственный staging; dbt вызывается
по read-only монтированию dwh (target/log — в /tmp, на DAG).
"""

import json
import logging
import os
import subprocess
import sys
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pendulum

from airflow import DAG
from airflow.exceptions import AirflowException
from airflow.operators.python import PythonOperator
from airflow.sensors.python import PythonSensor

log = logging.getLogger(__name__)

MSK = "Europe/Moscow"

# Репозиторий смонтирован и в tools, и в airflow одинаково: dags/, dwh/,
# scripts/ лежат рядом — пути вычисляем от файла, без хардкода контейнера.
REPO = Path(__file__).resolve().parent.parent
DWH_DIR = REPO / "dwh"
sys.path.insert(0, str(REPO / "scripts" / "hw03"))
import dm_ctl  # noqa: E402 — общий модуль журнала готовности (loader+DAG)

TRINO = {
    "host": os.environ.get("TRINO_HOST", "trino"),
    "port": int(os.environ.get("TRINO_PORT", "8080")),
    "user": os.environ.get("TRINO_USER", "admin"),
    "catalog": os.environ.get("TRINO_CATALOG", "iceberg"),
}

# Одна витрина — один DAG; имена продублированы в hw03_submission.yaml.
MARTS = {
    "purchases": {
        "dag_id": "dm_purchase_full",
        "dataset": "purchases",
        "prep_select": "tag:dm_prep_purchases",
        "dq_select": "tag:dm_dq_purchases",
        "dq_tag": "dm_dq_purchases",
        # + dm_contract_*: publish перестраивает и VIEW contract_dm
        # (CREATE OR REPLACE VIEW идемпотентен, базовая таблица уже создана).
        "publish_select": "tag:dm_publish_purchases tag:dm_contract_purchases",
        "state_select": None,  # полный пересчёт — стейт не нужен
        "strategy": "full",
        "mart_table": "iceberg.datamart.purchase_daily",
        "scope_table": None,
        "candidate_table": None,
    },
    "deliveries": {
        "dag_id": "dm_delivery_partition",
        "dataset": "deliveries",
        "prep_select": "tag:dm_prep_delivery",
        "dq_select": "tag:dm_dq_delivery",
        "dq_tag": "dm_dq_delivery",  # тег singular-тестов (ед. число, не dm_dq_<dataset>)
        "publish_select": "tag:dm_publish_delivery tag:dm_contract_delivery",
        "state_select": "tag:dm_state_delivery",
        "strategy": "partition",
        "mart_table": "iceberg.datamart.delivery_daily",
        "scope_table": "iceberg.dm_staging.dm_delivery_scope",
        "candidate_table": "iceberg.dm_staging.dm_delivery_candidate",
    },
    "sales": {
        "dag_id": "dm_pharmacy_sales_incremental",
        "dataset": "sales",
        "prep_select": "tag:dm_prep_sales",
        "dq_select": "tag:dm_dq_sales",
        "dq_tag": "dm_dq_sales",
        "publish_select": "tag:dm_publish_sales tag:dm_contract_sales",
        "state_select": "tag:dm_state_sales",
        "strategy": "delete_insert",
        "mart_table": "iceberg.datamart.pharmacy_sales_daily",
        "scope_table": "iceberg.dm_staging.dm_sales_scope",
        "candidate_table": "iceberg.dm_staging.dm_sales_candidate",
    },
}


# ---------------------------------------------------------------- контекст

def conf_of(context):
    dag_run = context.get("dag_run")
    return dict(dag_run.conf or {}) if dag_run else {}


def _moscow_day(value):
    return pendulum.instance(value).in_timezone(MSK).date().isoformat()


def resolve_business_date(context):
    """Бизнес-дата повторного расчёта (README ДЗ-3, п. 3).

    Ручной запуск — conf.business_date; штатный — день завершившегося
    data interval; now() не используется нигде.
    """
    bd = str(conf_of(context).get("business_date") or "").strip()
    if bd:
        try:
            from datetime import date
            date.fromisoformat(bd)
        except ValueError as exc:
            raise AirflowException(f"conf.business_date неверна: {bd!r} ({exc})")
        return bd
    interval = context.get("data_interval_start")
    if interval is not None:
        return _moscow_day(interval)
    return _moscow_day(context["logical_date"])


def _dbt_dirs(context):
    dag_id = context["dag"].dag_id
    return f"/tmp/dbt-{dag_id}", f"/tmp/dbt-logs-{dag_id}"


def run_dbt(context, *dbt_args, extra_vars=None):
    """Подпроцесс dbt (образ airflow содержит dbt-trino версии tools).

    Вывод наследуется задачей — попадает в лог task instance. --vars всегда
    несёт dm_business_date (срез входных данных, macros/dm.sql).
    """
    bd = resolve_business_date(context)
    target, logs = _dbt_dirs(context)
    cmd = [
        "dbt", *dbt_args,
        "--project-dir", str(DWH_DIR),
        "--profiles-dir", str(DWH_DIR),
        "--target-path", target,
        "--log-path", logs,
        "--no-use-colors",
        "--vars", json.dumps({"dm_business_date": bd, **(extra_vars or {})},
                             ensure_ascii=False),
    ]
    log.info("dbt: %s", " ".join(cmd))
    proc = subprocess.run(cmd, check=False)
    if proc.returncode:
        raise AirflowException(f"dbt {' '.join(dbt_args)} завершился с кодом {proc.returncode}")


# ------------------------------------------------------------------ trino

def trino_connect():
    import trino.dbapi
    return trino.dbapi.connect(
        host=TRINO["host"], port=TRINO["port"], user=TRINO["user"],
        catalog=TRINO["catalog"], timezone="UTC")


def query(conn, sql, params=None):
    cur = conn.cursor()
    cur.execute(sql, params)
    names = [c[0].lower() for c in cur.description] if cur.description else []
    return [dict(zip(names, row)) for row in cur.fetchall()]


def scalar(conn, sql, params=None):
    cur = conn.cursor()
    cur.execute(sql, params)
    row = cur.fetchone()
    return row[0] if row else None


def execute(conn, sql, params=None):
    cur = conn.cursor()
    cur.execute(sql, params)
    cur.fetchall()


# ------------------------------------------------------------------ сенсор

def poke_dds_readiness(dataset, **context):
    """Готовность дня в физическом DDS И журнале загрузчика (не contract_dm).

    Готовность = подтверждённая порция: ctl.dds_readiness (dataset, дата)
    в статусе ready, и фактическое число фактов этого дня в DDS совпадает
    с row_count журнала (одинаковый подсчёт — scripts/hw03/dm_ctl.py).
    Отсутствие записи/loading/расхождение — ожидание; успешно загруженный
    пустой день (ready, 0 = 0) готов.
    """
    bd = resolve_business_date(context)
    with closing(trino_connect()) as conn:
        pending = scalar(conn, "SELECT count(*) FROM iceberg.ctl.load_batches WHERE status <> 'success'")
        if pending:
            log.info("Есть незавершённая загрузка DDS — ждём")
            return False
        rows = query(conn, "SELECT status, row_count FROM iceberg.ctl.dds_readiness "
                           "WHERE dataset = ? AND business_date = CAST(? AS date)",
                     [dataset, bd])
        if not rows:
            log.info("сенсор %s/%s: нет записи в журнале загрузчика — ждём", dataset, bd)
            return False
        row = rows[0]
        if row["status"] != "ready":
            log.info("сенсор %s/%s: журнал %s — ждём завершения порции", dataset, bd, row["status"])
            return False
        physical = scalar(conn, dm_ctl.fact_day_count_sql(dataset), [bd])
        if physical != row["row_count"]:
            log.info("сенсор %s/%s: журнал ready (%s фактов) расходится с DDS (%s) — ждём",
                     dataset, bd, row["row_count"], physical)
            return False
    log.info("сенсор %s/%s: день готов, фактов в DDS — %s", dataset, bd, physical)
    return True


# ------------------------------------------------------------- подготовка

def saved_scope(conn, dataset, context):
    """Pending work survives a failed DagRun; replay reuses its batch scope."""
    dag_id = MARTS[dataset]["dag_id"]
    rows = query(conn, "SELECT scope_json FROM iceberg.ctl.dm_publish_pending "
                       "WHERE dag_id = ?", [dag_id])
    if conf_of(context).get("mode") == "replay":
        batch_id = conf_of(context).get("batch_id")
        previous = query(conn, "SELECT scope_json FROM iceberg.ctl.dm_refresh_log "
                               "WHERE dag_id = ? AND batch_id = ? AND status = 'success'",
                         [dag_id, batch_id])
        if not previous:
            raise AirflowException(f"Не найдена успешная порция для replay: {batch_id}")
        rows += previous
    return [list(key) for key in sorted({
        tuple(key) for row in rows for key in json.loads(row["scope_json"])
    })]


def prep_staging(dataset, **context):
    """Пересобрать staging витрины (снимки/скоуп/кандидат) — сохраняется
    для retry публикации после сбоя; стейт публикации здесь не трогается."""
    with closing(trino_connect()) as conn:
        scope = saved_scope(conn, dataset, context)
    run_dbt(context, "run", "--select", MARTS[dataset]["prep_select"],
            extra_vars={"dm_saved_scope": scope})


# ---------------------------------------------------------------------- DQ

def run_dq_checks(dataset, **context):
    """DQ кандидата ДО публикации (бонус +2): скомпилировать singular-тесты
    dbt (tests/dm_*.sql, тег dm_dq_<dataset>) и исполнить их SQL напрямую.

    Результат каждой проверки — строка ctl.dm_dq_results (check_id, статус,
    violation_count, sample_keys с ключами-примерами); любой fail блокирует
    публикацию исключением. Отдельного DQ-DAG/скрипта нет — только задача
    внутри DAG, до publish.
    """
    cfg = MARTS[dataset]
    bd = resolve_business_date(context)
    dag_id, run_id = context["dag"].dag_id, context["run_id"]

    run_dbt(context, "compile", "--select", cfg["dq_select"])
    target, _ = _dbt_dirs(context)
    manifest = json.loads((Path(target) / "manifest.json").read_text(encoding="utf-8"))
    checks = sorted(
        (node["name"], node["compiled_code"])
        for node in manifest["nodes"].values()
        if node["resource_type"] == "test" and cfg["dq_tag"] in node.get("tags", []))
    if not checks:
        raise AirflowException(f"DQ {dataset}: не найдено проверок по тегу {cfg['dq_tag']}")

    results = []
    with closing(trino_connect()) as conn:
        for check_id, sql in checks:
            violations = scalar(conn, f"SELECT count(*) FROM ({sql}) q")
            samples = query(conn, f"SELECT * FROM ({sql}) q LIMIT 5") if violations else []
            sample_keys = ["; ".join(f"{k}={v}" for k, v in row.items()) for row in samples]
            status = "fail" if violations else "pass"
            results.append({"check_id": check_id, "status": status,
                            "violations": violations, "sample_keys": sample_keys})
            log.info("DQ %s/%s: %s — %s (нарушений %s)", dataset, check_id, status,
                     bd, violations)
        execute(conn, "DELETE FROM iceberg.ctl.dm_dq_results WHERE dag_id = ? AND run_id = ?",
                [dag_id, run_id])
        values = ",".join(["(?, ?, ?, CAST(? AS date), ?, ?, ?, current_timestamp(6))"] * len(results))
        params = [v for r in results for v in (
            dag_id, run_id, r["check_id"], bd, r["status"], r["violations"],
            json.dumps(r["sample_keys"], ensure_ascii=False))]
        execute(conn, f"INSERT INTO iceberg.ctl.dm_dq_results VALUES {values}", params)

    failed = [r for r in results if r["status"] == "fail"]
    if failed:
        summary = ", ".join(f"{r['check_id']} ({r['violations']})" for r in failed)
        raise AirflowException(f"DQ {dataset} не пройден: {summary}; публикация заблокирована")
    log.info("DQ %s: пройдено проверок — %s", dataset, len(results))


# --------------------------------------------------------------- публикация

def publish_mart(dataset, **context):
    """Опубликовать витрину и перестроить представления contract_dm
    (dbt run тегов dm_publish_<mart> + dm_contract_<mart>; общие VIEW
    журналов ctl несут все три тега и создаются первым же запуском DAG-а).

    Повторный запуск реально выполняет запись (overwrite партиций,
    delete/insert по ключам или полный пересчёт) — пропуска по batch_id нет. Контролируемый
    сбой test_fail_once=after_publish: исключение на ПЕРВОЙ попытке после
    записи витрины, до checkpoint (проверка восстановления чекером).
    """
    cfg = MARTS[dataset]
    run_id = context["run_id"]
    if cfg["scope_table"]:
        # Persist the union scope BEFORE the first physical write. Even if
        # all task retries fail, a new run repairs pending keys/partitions.
        with closing(trino_connect()) as conn:
            scope_json, _ = _checkpoint_scope(conn, dataset)
            execute(conn, """
                MERGE INTO iceberg.ctl.dm_publish_pending t
                USING (VALUES (?, ?, ?)) s(dag_id, run_id, scope_json)
                ON t.dag_id = s.dag_id
                WHEN MATCHED THEN UPDATE SET run_id = s.run_id, scope_json = s.scope_json
                WHEN NOT MATCHED THEN INSERT VALUES (s.dag_id, s.run_id, s.scope_json)
            """, [cfg["dag_id"], run_id, scope_json])

    if dataset == "deliveries":
        from dm_iceberg import overwrite_delivery_partitions
        with closing(trino_connect()) as conn:
            exists = scalar(conn, "SELECT count(*) FROM iceberg.information_schema.tables "
                                  "WHERE table_schema='datamart' AND table_name='delivery_daily'")
        if not exists:
            run_dbt(context, "run", "--select", "tag:dm_publish_delivery")
        with closing(trino_connect()) as conn:
            dates = [r["delivery_date"] for r in query(
                conn, "SELECT delivery_date FROM iceberg.dm_staging.dm_delivery_scope")]
            written = overwrite_delivery_partitions(conn, dates, run_id)
            log.info("Iceberg partition overwrite: dates=%s, rows=%s", dates, written)
        run_dbt(context, "run", "--select", "tag:dm_contract_delivery")
    else:
        run_dbt(context, "run", "--select", cfg["publish_select"])
    if conf_of(context).get("test_fail_once") == "after_publish" \
            and context["ti"].try_number == 1:
        raise AirflowException(
            "Контролируемый сбой после публикации (test_fail_once=after_publish); "
            "повтор задачи реально перепишет витрину и завершится без дублей")


# -------------------------------------------------------------- checkpoint

def _checkpoint_scope(conn, dataset):
    """(scope_json, rows_written) публикации по скоупу staging."""
    cfg = MARTS[dataset]
    if cfg["strategy"] == "full":
        rows = scalar(conn, f"SELECT count(*) FROM {cfg['mart_table']}")
        return "[]", rows
    if cfg["strategy"] == "partition":
        dates = [r["delivery_date"] for r in query(
            conn, f"SELECT delivery_date FROM {cfg['scope_table']} ORDER BY 1")]
        rows = scalar(conn, f"SELECT count(*) FROM {cfg['candidate_table']}")
        return json.dumps([[d.isoformat()] for d in dates]), rows
    keys = query(conn, f"SELECT sales_date, pharmacy_bk, currency "
                       f"FROM {cfg['scope_table']} ORDER BY 1, 2, 3")
    rows = scalar(conn, f"SELECT count(*) FROM {cfg['candidate_table']}")
    return json.dumps([[k["sales_date"].isoformat(), k["pharmacy_bk"], k["currency"]]
                       for k in keys]), rows


def checkpoint_mart(dataset, **context):
    """Checkpoint СТРОГО после успешной публикации:

    1) перестроить стейт витрины (снимок staging, подготовленный до DQ — скоуп
       следующего запуска; полный пересчёт стейта не ведёт);
    2) одна строка ctl.dm_refresh_log на dag_id/run_id (retry не дублирует:
       MERGE по ключу запуска). Попытки до успешной публикации
       сюда не доходят — журнал остаётся честным.
    """
    cfg = MARTS[dataset]
    bd = resolve_business_date(context)
    dag_id, run_id = context["dag"].dag_id, context["run_id"]
    batch_id = str(conf_of(context).get("batch_id") or run_id)

    if cfg["state_select"]:
        run_dbt(context, "run", "--select", cfg["state_select"])
    with closing(trino_connect()) as conn:
        scope_json, rows_written = _checkpoint_scope(conn, dataset)
        execute(conn, """
            MERGE INTO iceberg.ctl.dm_refresh_log t
            USING (VALUES (?, ?, ?, CAST(? AS date), ?, ?, ?))
                s(dag_id, run_id, batch_id, business_date, strategy, scope_json, rows_written)
            ON t.dag_id = s.dag_id AND t.run_id = s.run_id
            WHEN MATCHED THEN UPDATE SET batch_id = s.batch_id,
                business_date = s.business_date, status = 'success',
                strategy = s.strategy, scope_json = s.scope_json,
                rows_written = s.rows_written, updated_at = current_timestamp(6)
            WHEN NOT MATCHED THEN INSERT VALUES (
                s.dag_id, s.run_id, s.batch_id, s.business_date, 'success',
                s.strategy, s.scope_json, s.rows_written, current_timestamp(6))
        """, [dag_id, run_id, batch_id, bd, cfg["strategy"], scope_json, rows_written])
        execute(conn, "DELETE FROM iceberg.ctl.dm_publish_pending WHERE dag_id = ? AND run_id = ?",
                [dag_id, run_id])
    log.info("checkpoint %s/%s: batch=%s, strategy=%s, scope=%s, rows_written=%s",
             dag_id, run_id, batch_id, cfg["strategy"], scope_json, rows_written)


# ------------------------------------------------------------------- DAG

# Расписание @daily (Europe/Moscow). start_date обязан быть в ПРОШЛОМ:
# Airflow при trigger создаёт task instances только для задач с
# start_date <= logical_date (DagRun.verify_integrity), «будущий» start_date
# молча даёт пустые успешные run-ы. Фоновые scheduled runs при этом не
# конфликтуют с проверкой чекера: суточный run дня без данных проходит
# сенсор (загрузчик подтверждает пустые дни после последнего факта —
# scripts/hw03/dm_ctl.py) и быстро освобождает слот max_active_runs=1;
# застрявший run гарантированно завершает dagrun_timeout.
START_DATE = pendulum.datetime(2025, 1, 1, tz=MSK)
DAGRUN_TIMEOUT = timedelta(seconds=1200)


def build_datamart_dag(dataset):
    cfg = MARTS[dataset]
    doc = f"""Витрина «{dataset}» (ДЗ-3, ADR-012).

Стратегия записи: `{cfg['strategy']}`. Сенсор `wait_dds` ждёт готовности
дня в физическом DDS и журнале загрузчика ctl.dds_readiness; `prep`
пересобирает staging (dbt, тег {cfg['prep_select']}); `dq_checks` исполняет
проверки кандидата (тег {cfg['dq_select']}) и блокирует публикацию при
нарушениях; `publish` записывает физическую витрину (тег
{cfg['publish_select']}); checkpoint перестраивает стейт и пишет журнал
ctl.dm_refresh_log. Бизнес-дата — conf.business_date либо день завершившегося
data interval; max_active_runs=1 ограничивает конфликтующие запуски.
"""
    with DAG(
        dag_id=cfg["dag_id"],
        schedule="@daily",
        start_date=START_DATE,
        catchup=False,
        max_active_runs=1,
        dagrun_timeout=DAGRUN_TIMEOUT,
        default_args={"owner": "dwh", "retries": 1,
                      "retry_delay": timedelta(seconds=10)},
        tags=["hw03", "datamart", dataset],
        doc_md=doc,
    ) as dag:
        wait_dds = PythonSensor(
            task_id="wait_dds",
            python_callable=poke_dds_readiness,
            op_kwargs={"dataset": dataset},
            mode="reschedule",
            timeout=900,
            poke_interval=15,
            retries=0,
        )
        prep = PythonOperator(task_id="prep", python_callable=prep_staging,
                              op_kwargs={"dataset": dataset})
        dq_checks = PythonOperator(task_id="dq_checks", python_callable=run_dq_checks,
                                   op_kwargs={"dataset": dataset}, retries=0)
        publish = PythonOperator(task_id="publish", python_callable=publish_mart,
                                 op_kwargs={"dataset": dataset},
                                 retries=2, retry_delay=timedelta(seconds=10))
        checkpoint = PythonOperator(task_id="checkpoint", python_callable=checkpoint_mart,
                                    op_kwargs={"dataset": dataset})
        wait_dds >> prep >> dq_checks >> publish >> checkpoint
    return dag
