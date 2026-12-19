-- Служебный слой витрин ДЗ-3 (ADR-012). Применяется идемпотентно
-- сервисом dm-init (scripts/hw03/apply_dm_ddl.py) после начальной загрузки
-- DDS; dbt этими таблицами не владеет — ctl.dds_readiness пишут загрузчик
-- DDS и fixture-команда, ctl.dm_refresh_log / ctl.dm_dq_results — задачи DAG.
-- Схемы dm_staging/datamart и стейт-таблицы создаёт сам dbt
-- (пустой bootstrap стейта — тем же dm-init), здесь только ctl.

-- Журнал готовности загрузчика DDS для сенсоров: одна строка на
-- (dataset, business_date); status loading|ready; row_count — число фактов
-- этого дня в физическом DDS (успешно загруженный пустой день тоже ready).
CREATE TABLE IF NOT EXISTS iceberg.ctl.dds_readiness (
    dataset        varchar,                      -- purchases | deliveries | sales
    business_date  date,
    status         varchar,                      -- loading | ready
    row_count      bigint,
    updated_at     timestamp(6) with time zone
);

-- Журнал публикаций витрин: одна строка на dag_id/run_id (retry не дублирует:
-- строка пишется checkpoint-задачей строго после успешной публикации).
CREATE TABLE IF NOT EXISTS iceberg.ctl.dm_refresh_log (
    dag_id         varchar,
    run_id         varchar,
    batch_id       varchar,
    business_date  date,
    status         varchar,                      -- success | failed
    strategy       varchar,                      -- full | partition | delete_insert
    scope_json     varchar,                      -- JSON-массив дат/ключей, [] для full
    rows_written   bigint,
    updated_at     timestamp(6) with time zone
);

-- Результаты DQ-проверок кандидата до публикации (бонус +2).
CREATE TABLE IF NOT EXISTS iceberg.ctl.dm_dq_results (
    dag_id          varchar,
    run_id          varchar,
    check_id        varchar,
    business_date   date,
    status          varchar,                     -- pass | fail
    violation_count bigint,
    sample_keys     varchar,                     -- JSON-массив ключей-примеров
    checked_at      timestamp(6) with time zone
);

-- The scope is committed before touching the mart and kept until successful
-- checkpoint. Even a new run after exhausted retries can repair this scope.
CREATE TABLE IF NOT EXISTS iceberg.ctl.dm_publish_pending (
    dag_id     varchar,
    run_id     varchar,
    scope_json varchar
);
