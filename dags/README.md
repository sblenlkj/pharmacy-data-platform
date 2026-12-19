# DAG ДЗ-3

Каталог монтируется в контейнеры Airflow read-only (`/opt/airflow/dags`).

## Файлы

- `dm_lib.py` — общая библиотека (конфиг витрин, сенсор, dbt-обёртка, DQ,
  публикация, checkpoint) + фабрика DAG; `dm_purchase_full.py`,
  `dm_delivery_partition.py`, `dm_pharmacy_sales_incremental.py` — по одному
  DAG на витрину (имена продублированы в `hw03_submission.yaml` — при
  переименовании менять в обоих местах).
- Последовательность задач (task_id из манифеста):
  `wait_dds` (сенсор) → `prep` → `dq_checks` → `publish` → `checkpoint`.
  Подготовка staging отделена от публикации и сохраняется для retry.

## Расписание и бизнес-дата

- `@daily`, timezone Europe/Moscow, `catchup=False`, `max_active_runs=1`.
- **start_date обязан быть в прошлом**: Airflow при trigger создаёт task
  instances только для задач с `start_date <= logical_date`
  (DagRun.verify_integrity); «будущий» start_date молча даёт пустые
  успешные run-ы без задач.
- Суточный scheduled run дня без данных не висит в сенсоре: загрузчик DDS
  подтверждает в ctl.dds_readiness и пустые дни диапазона наблюдения
  (scripts/hw03/dm_ctl.py), поэтому run проходит сенсор и освобождает слот
  `max_active_runs=1` за обычное время. Застрявший run гарантированно
  завершает `dagrun_timeout` (1200 с).
- Бизнес-дата: ручной запуск — `dag_run.conf.business_date`; штатный — день
  завершившегося data interval; `now()` для выбора бизнес-даты повтора не
  используется (`resolve_business_date`).

## Сенсор `wait_dds`

- `PythonSensor`, режим `reschedule`, `timeout=900`, `poke_interval=15`.
- Готовность = подтверждённая порция загрузчика, а не непустота DDS:
  нет незавершённых ctl.load_batches; запись `ctl.dds_readiness (dataset, business_date)` в статусе `ready`
  И совпадение её `row_count` с фактическим числом фактов этого дня в
  физическом DDS (подсчёт един в `scripts/hw03/dm_ctl.py` — модуль общий
  для загрузчика и сенсора). Нет записи / `loading` / расхождение —
  ожидание; успешно загруженный пустой день (0 = 0) готов.
  `contract_dm.v_dds_readiness` сенсор не читает.

## dbt из задач

- `dbt run/compile --project-dir /opt/airflow/dwh --profiles-dir /opt/airflow/dwh
  --target-path /tmp/dbt-<dag_id> --log-path /tmp/dbt-logs-<dag_id>
  --select <тег> --vars '{"dm_business_date": "..."}'` — репозиторий
  смонтирован read-only, артефакты в /tmp, каталог на DAG (параллельные
  витрины не конфликтуют partial parse). Селекторы по тегам:
  подготовка `tag:dm_prep_*`, публикация `tag:dm_publish_*` вместе с
  `tag:dm_contract_*` (CREATE OR REPLACE VIEW проверочных представлений —
  стенд, поднятый из репозитория с нуля, получает их первым запуском
  DAG-а, отдельная команда не нужна), стейт `tag:dm_state_*`.
- `--vars` с dm_business_date передаётся КАЖДОМУ вызову (включая checkpoint:
  стейт должен быть снят на том же срезе, что и кандидат).

## DQ `dq_checks` (бонус +2)

- `dbt compile --select tag:dm_dq_*` → manifest.json → прямой запуск SQL
  каждого singular-теста (tests/dm_*.sql) через Trino: violation_count +
  выборка ключей-примеров.
- Результаты — строки `ctl.dm_dq_results` (check_id, pass/fail,
  violation_count, sample_keys); любой fail — исключение задачи,
  публикация не выполняется, checkpoint не пишется.
- Тег витрины доставки — `dm_dq_delivery` (ед. число), не `dm_dq_<dataset>`.

## Публикация `publish`

- Реально выполняется при каждом запуске (повторном в том числе): полный
  пересчёт закупок, native PyIceberg overwrite дневных партиций доставки,
  DELETE+INSERT ключей продаж. Replay использует исходный scope_json
  по batch_id; нормальный неизменившийся запуск не переписывает чужие дни.
- Тот же вызов перестраивает представления `contract_dm` (в селекторе
  публикации тег `dm_contract_<mart>`; общие представления журналов
  несут все три тега): идемпотентный CREATE OR REPLACE VIEW поверх уже
  созданной базовой таблицы.
- Контролируемый сбой: `dag_run.conf.test_fail_once = "after_publish"` —
  исключение на ПЕРВОЙ попытке (try_number == 1) после записи витрины, до
  checkpoint; retries=2, повтор идемпотентен, без дублей.

## Checkpoint

- После успешной публикации: перестроить стейт (`tag:dm_state_*`, тот же
  dm_business_date) и записать одну строку `ctl.dm_refresh_log` на
  dag_id/run_id (MERGE — retry задачи не дублирует строку):
  batch_id из conf (или run_id), strategy, scope_json (JSON-массив дней
  доставки / составных ключей продаж, [] для полного пересчёта),
  rows_written. Снимки текущих DDS материализованы в prep, а checkpoint
  копирует их. Область публикации фиксируется до записи в ctl.dm_publish_pending
  и удаляется после checkpoint; следующий run может восстановить pending.

## Fixture-команда сценарного режима (задача 4)

`scripts/hw03_fixture` — отдельная от DAG команда (checker_protocol.md):
seed/correct/move/delete/hold/release/dq_bad/dq_fix, stdin JSON
`{case_id, business_date, mart?}`, stdout `{"case_id": ...}`. Пишет только
`<case_id>-`-строки в физический DDS и `ctl.dds_readiness` (hold → loading,
release → реконсиляция), витрины не трогает. `line_cost` закупок
материализован в факте (см. ADR-012 п. 6/8): dq_bad `line_cost=101`
ловится DQ `dm_purchase_lines`, дефекты продаж представлены компонентами
`unit_price`/`line_discount` формулы источника. Сценарная копия стенда —
проект hw3s, манифест `hw03_submission.scenario.yaml` (disposable: true).

Основной Compose запускает расписание сразу. Сценарный override создаёт DAG paused. См. docs/hw3_validation.md.
