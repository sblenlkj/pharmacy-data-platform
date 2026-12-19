# ADR 012: Витрины ДЗ-3 — Airflow, dbt и Superset

| | |
|---|---|
| Статус | принят (ветка hw3) |
| Дата | 2026-12-13 |
| Связанные | ADR 009 (модель DDS), ADR 010 (lakehouse-движок и партиционирование), ADR 011 (порции/replay/idempotency) |
| Контекст | ДЗ-3: три витрины, Airflow 2.11.x + одна BI-система в compose, контрактные VIEW `contract_dm` |

## Контекст

Чекер ДЗ-3 независимо агрегирует `contract_dwh` и сверяет результат с
`contract_dm` и физическими таблицами витрин; сценарии запускают настоящие DAG
через CLI Airflow. Требуемые механизмы записи: полный пересчёт (закупки),
замена дневных партиций (доставка), delete/insert по затронутым ключам
(продажи). Общего `updated_at` в физическом DDS нет.

## Решения

### 1. Оркестрация — Airflow 2.11.2, LocalExecutor, CLI без API

- Образ `apache/airflow:2.11.2-python3.12` (эталон чекера; поддержка Airflow 3
  инспектором не заявлена). Metadata-БД — отдельный `postgres:16.16-alpine3.23`
  (`airflow-db`), executor `LocalExecutor`: одного планировщика достаточно,
  Celery/Redis не нужны.
- Чекер вызывает `docker compose exec -T airflow-scheduler`, поэтому API-пользователь
  и токены не создаются; webserver поднимается только для наблюдения и ручных
  запусков (127.0.0.1:8081, admin/admin — учебные учётки, литеральные константы
  в compose по ADR 010).
- Основной проект: DAG при создании unpaused, расписание инициирует первое
  наполнение. Сценарный проект: DAGS_ARE_PAUSED_AT_CREATION=true;
  проверяющий скрипт восстанавливает pause в конце сценария.

### 2. Витрины — модели dbt, запуск из задач Airflow (бонус +1)

- Тот же dbt-проект `dwh/` и target `main` (dbt-trino 1.12.0 в Airflow-образе —
  версия образа tools). Новый каталог моделей `dwh/models/datamart/` + staging
  витрин; DAG вызывают `dbt run/compile --select <тег витрины>` подпроцессом с
  `--project-dir /opt/airflow/dwh --profiles-dir /opt/airflow/dwh
  --target-path /tmp/dbt-<dag_id> --log-path /tmp/dbt-logs-<dag_id>` — каталог
  артефактов на DAG, чтобы параллельные витрины не конфликтовали в partial
  parse (репозиторий смонтирован read-only, как в `dwh-init`).
- Один DAG на витрину: `dm_purchase_full`, `dm_delivery_partition`,
  `dm_pharmacy_sales_incremental` (имена в `hw03_submission.yaml`).
- Модели читают только физический DDS (`iceberg.dwh_detailed.*`) и собственный
  staging; `contract_dwh`/`contract_dm`, raw и OLTP в трансформациях не участвуют.
- Физические витрины — Iceberg-таблицы схемы `iceberg.datamart` (файлы в том же
  бакете lakehouse), BI читает именно их, а не `contract_dm`.

### 3. Стратегии записи

| Витрина | Стратегия | Механика в Trino/Iceberg |
|---|---|---|
| Закупки | полный пересчёт | пересборка staging → модель `datamart.purchase_daily` с materialization `table`: каждый запуск публикации полностью перестраивает таблицу из кандидата (Iceberg: новая версия таблицы атомарной заменой); `--full-refresh` не нужен и DAG его не передаёт |
| Доставка | замена дневных партиций | по затронутым дням: PyIceberg 0.10.0: overwrite(Arrow-таблица кандидата, explicit filter по всем дням скоупа), один commit каталога Hive; пустой результат дня очищается тем же предикатом |
| Продажи | delete/insert по ключам | `DELETE ... WHERE (sales_date, pharmacy_bk, currency) IN (затронутые)` + `INSERT` из staging; MERGE не используется (запрещён заданием) |

Затронутые дни/ключи определяются сравнением снимка детальных данных DDS по
business key и сравнению значимых полей IS DISTINCT FROM с сохранённым предыдущим
снимком в схеме staging витрин — разрешённый заданием путь, т.к. общего
`updated_at` нет; метаданные загрузки (`ctl.load_batches`, ADR-011) дают
нижнюю границу свежих порций. Старые ключи берутся из предыдущего снимка
staging: перенос факта меняет и старую, и новую группу; исчезнувшая группа
удаляется. Полное чтение DDS для поиска изменений допустимо; полная перезапись
инкрементальных витрин — нет.

### 4. Служебные таблицы и контрактные VIEW

- `ctl.dds_readiness` (dataset, business_date, status loading/ready, row_count)
  — пишется загрузчиком DDS и fixture-командой; `contract_dm.v_dds_readiness` —
  VIEW над ней для чекера. Сенсор читает физический DDS и журнал загрузчика,
  а не это представление.
- `ctl.dm_refresh_log` (dag_id, run_id, batch_id, business_date, status,
  strategy, scope_json, rows_written) — одна строка на dag_id/run_id; retry
  не дублирует (checkpoint строго после успешной публикации);
  `contract_dm.v_refresh_log` — VIEW.
- `ctl.dm_dq_results` (dag_id, run_id, check_id, status, violation_count,
  sample_keys) + `contract_dm.v_dq_results` — см. п. 6.
- `contract_dm.v_purchase_daily / v_delivery_daily / v_pharmacy_sales_daily` —
  VIEW над физическими таблицами, только отображение полей; пересчёт из DDS
  внутри них запрещён.
- VIEW `contract_dm` перестраиваются задачей `publish` каждого DAG: тег
  `dm_contract_<mart>` добавлен в publish-селектор к `dm_publish_<mart>`
  (общие представления журналов несут все три тега). CREATE OR REPLACE VIEW
  идемпотентен и выполняется после создания базовой таблицы в том же вызове
  dbt — подъём стенда из репозитория с нуля не требует отдельной команды
  создания представлений.

### 5. Сенсоры, повторы и восстановление

- Сенсор `wait_dds` (PythonSensor): режим `reschedule`, `timeout=900`,
  `poke_interval=15`. Готовность = подтверждённая порция загрузчика:
  строка `ctl.dds_readiness(dataset, business_date)` в `ready` И совпадение
  её row_count с фактическим числом фактов дня в физическом DDS; оба счёта
  определены в одном модуле `scripts/hw03/dm_ctl.py` (общий для загрузчика
  и сенсора). Без записи/`loading`/расхождения — ожидание; пустой
  подтверждённый день (0=0) готов. Дополнительно проверяется отсутствие
  незавершённых порций ctl.load_batches, перед записью DDS статус loading.
  `contract_dm.v_dds_readiness` не читает.
- Журнал готовности ведёт загрузчик DDS: после успешной порции
  `refresh_readiness` (MERGE) подтверждает все дни диапазона наблюдения
  [первый факт … подтверждённая дата наблюдения], включая пустые («успешно загруженный пустой день
  тоже готов»), и пересчитывает row_count исчезнувших дней; разовый бэкфилл
  истории — `scripts/hw03/backfill_readiness.py`. Благодаря подтверждению
  пустых дней суточный scheduled run дня без данных проходит сенсор и не
  занимает слот max_active_runs.
- `start_date` — 2025-01-01 Europe/Moscow, ОБЯЗАТЕЛЬНО в прошлом: Airflow
  при trigger создаёт task instances только для задач со start_date <=
  logical_date («будущий» start_date даёт пустые успешные run-ы —
  DagRun.verify_integrity). `catchup=False`, `dagrun_timeout=1200` — гарант
  завершения застрявшего run-а (страховка слота max_active_runs=1);
  `timeout_seconds` манифеста (1500) покрывает ожидание за scheduled run-ом.
- `business_date` при ручном запуске — из `dag_run.conf.business_date`, при
  штатном — день завершившегося data interval; `now()` для выбора бизнес-даты
  повторного расчёта не используется. Повтор (mode=replay, тот же batch_id)
  не пропускается по batch_id: берётся исходный скоуп из журнала, даже
  когда диф пуст. Перед записью область фиксируется в ctl.dm_publish_pending;
  при новом run после сбоя pending добавляется в диф, после checkpoint
  очищается. Снимки prep материализованы, checkpoint не перечитывает DDS.
- `max_active_runs=1` на каждом DAG; подготовка staging отделена от публикации
  и сохраняется для retry. Контролируемый сбой: `dag_run.conf.test_fail_once =
  "after_publish"` — исключение на первой попытке (try_number==1) после
  записи витрины, но до checkpoint; retries=2, повтор реально перезаписывает
  данные и завершается без дублей (проверено: publish try=2, один checkpoint,
  дубликатов ключей нет).

### 6. DQ в DAG (бонус +2)

Проверки кандидата до публикации — задача `dq_checks`: `dbt compile` тега
`dm_dq_<mart>` берёт скомпилированный SQL singular-тестов (tests/dm_*.sql:
ключи/NOT NULL, вход кандидата, бизнес-формулы, сверка с прямой агрегацией
DDS) и исполняет его напрямую через Trino — так для каждой проверки известны
violation_count и ключи-примеры. Результаты пишутся в `ctl.dm_dq_results`
(check_id, pass/fail, violation_count, sample_keys — ключи строк-нарушителей
с business key), любой fail — исключение, публикация и checkpoint блокируются.
Отдельные DQ-DAG/скрипты не используются; тег витрины доставки —
`dm_dq_delivery` (ед. число).

Для содержательности проверки согласованности сумм закупок `line_cost`
материализуется в `fact_purchase_line` по формуле источника
`quantity * unit_cost` (раньше вычислялся в представлениях, ADR-009):
построчную согласованность ловит `dm_purchase_lines` (ветка
`line_cost_mismatch`, ключи-примеры — purchase_bk), а сверку витрины с
независимой формулой — `dm_purchase_reconcile` (см. п. 8: представимость
dq_bad-дефекта fixture-протокола).

### 7. BI — Superset 4.1.1

`apache/superset:4.1.1` + `sqlalchemy-trino==0.5.0` + `psycopg2-binary==2.9.13`
(штатный образ не содержит диалекта Trino и драйвера postgres). В образ
кладётся `infra/superset/superset_config.py`: без файла в `/app/pythonpath`
Superset игнорирует `DATABASE_URL`/`SUPERSET_SECRET_KEY` из compose и уходит
на SQLite в `superset_home`. Metadata-БД — отдельный postgres. Подключение к
витринам `trino://admin@trino:8080/iceberg`, схемы `datamart`. Выбран перед
Grafana/Metabase/Redash: нативный коннектор Trino, фильтры дашборда применяются
ко всем чартам (требование «общая логика фильтров»), таблица итогов одной
строкой и top-N из коробки.

Отчёты задачи 5 создаются скриптом `scripts/hw03/superset_bi.py` через REST
API из tools-контейнера (веб-порт Superset недоступен с хоста WSL):
подключение, 4 датасета (3 витрины + `ctl.dm_refresh_log`), 22 чарта, 3
дашборда с native-фильтрами и раскладкой. Идемпотентен, объекты ищутся по
именам. Особенности API 4.1, на которые опирается скрипт: только PUT для
обновлений (PATCH отсутствует), раскладка дашборда — `json_metadata.positions`
(CHART-ноды привязывают чарты), uuid датасетов REST не отдаёт (читаются из
metadata-БД). Проверка — `scripts/hw03/superset_bi_verify.py` в контейнере
superset: исполняет все чарты через `QueryContextFactory` (API 4.1 не
разворачивает form_data на сервере) и сверяет итоги с прямой агрегацией
Trino с допуском 0.000001.

### 8. Сценарный режим чекера и fixture-команда (задача 4)

- `scripts/hw03_fixture` — команда протокола checker_protocol.md: сценарий
  последним аргументом (`seed|correct|move|delete|hold|release|dq_bad|dq_fix`),
  JSON (`case_id`, `business_date`, `mart`?) на stdin, ответ — один JSON
  `{"case_id": ...}` в stdout, логи в stderr. Точная спецификация seed
  импортируется из выданного `self_checker/hw03_fixture.py` (репозиторий
  смонтирован в tools целиком). Команда трогает только строки с префиксом
  `<case_id>-` в физическом DDS (факты — delete+insert, измерения — по
  точным ключам, включая dim_sku+dim_sku_version для INNER JOIN кандидата)
  и готовность: мутации завершаются реконсиляцией `ctl.dds_readiness`,
  `hold` ставит `loading`, `release` — реконсиляция (готовность, включая
  пустой день). Витрины fixture не пишет.
- Отображение дефектов dq_bad на физические колонки: закупки —
  `line_cost=101` напрямую (материализован, п. 6); продажи —
  `line_amount = quantity * unit_price − line_discount`, поэтому −1
  представлено парой `unit_price=0, line_discount=1`, а correct 120 —
  `unit_price=120`; доставка — `dispatched_at` напрямую. Все три дефекта
  буквальны на уровне contract_dwh (оракул чекера поднимает ValueError).
- Сценарный стенд — отдельный Compose-проект hw3s на новых томах:
  сначала обычный bootstrap DDS из источника, затем остановка CDC.
  Сценарные DAG исходно paused; Trino 127.0.0.1:18080, чекер с Windows
  хоста через hw03_submission.scenario.yaml (disposable: true).
  Основной проект на это время остановлен; копирование томов не требуется.
- Инцидент восстановления (2026-12-14): развернутые на стенде staging-view
  были старее кода репозитория (зашитое окно последней CDC-порции вместо
  чтения `stg_source_state`, самой таблицы в `dwh_staging` не было), и
  `--full-refresh` факта закупок собрал его из «однострочных» view.
  Восстановление: `stg_source_state` перестроен из полного raw
  (batch-фильтр без порции = все события), три staging-view пересозданы
  актуальным кодом, факт пересобран; равенство опубликованной витрине
  подтверждено FULL OUTER JOIN по всем группам/суммам (0 расхождений),
  итоговый прогон DAG-а дал те же 3093 строки и суммы.

## Последствия

- +7 сервисов compose (airflow-db/init/scheduler/webserver, superset-db/init,
  superset) и 4 новых тома; литеральные константы в compose, `.env` не меняется.
- Все три кандидата и их SQL DQ остаются моделями dbt. Нативный writer
  PyIceberg для доставки нужен ради физического overwrite; вручную
  подтвердить бонус dbt у проверяющего. Полного refresh инкрементальных
  витрин нет.
- Стратегии записи на Trino/Iceberg подтверждаются вручную (native-аудит чекера
  только для Greenplum): журналы запуска +Iceberg-снапшоты/манифесты.
