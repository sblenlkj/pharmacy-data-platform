# Ревью реализации ДЗ-3, 19.12.2026

Исходник: архив команды pharmacy-data-platform-hw3.zip. Требования:
переданный README_hw3.md совпал побайтно с hws_descriptions/hw3/README.md.
Преподавательский README, контракт, протокол, oracle, инспектор и чекер
не менялись. OLTP, генератор, миграции, основные модели DDS и CDC
сохранены. Старые отчёты команды оставлены как история.

## Что сделала команда и насколько выполнено задание

В архиве законченный стек предыдущих ДЗ, Airflow 2.11.2/LocalExecutor,
Superset 4.1.1, три физические модели и contract_dm, DQ, fixture,
маппинг, журнал и скрипт создания 3 дашбордов (22 чарта). DDS читается
через source, без OLTP/raw/contract_dwh в преобразованиях.

| Критерий | Исходная реализация |
|---|---|
| Airflow (1) | 3 DAG, сенсоры, расписание, business_date, max_active_runs=1, архивный pass |
| Физические витрины (6) | Зерно/суммы/типовые формулы присутствуют, но late_share делится с нулевой scale |
| Стратегии (3) | Полный расчёт и delete/insert продаж есть; доставка — SQL DELETE+INSERT вместо требуемого writer overwrite |
| Replay/recovery/changes/orchestration (4) | Архивный pass, но replay теряет исходный скоуп, checkpoint из view может уйти вперёд; готовность не снималась перед загрузкой |
| BI (6) | 3 отчёта, 22 чарта; недочёты фильтров, последней даты обновления, группировки по именам, Top-N |
| Бонус dbt/DQ | Модели и DQ-задачи есть, архивный DQ scenario pass; неполные проверки отношений и формул |

В reports/hw03_report.json команда подтверждает 7 автоматических баллов.
В reports/hw03_scenario_dq.json — 12 (11 основных + 1 DQ). Это архивные
результаты; 3 балла стратегии и 6 BI оцениваются вручную. Не следует
обещать 20/20 или 10/10 на основании этих JSON.

## Недостатки и исправления

1. **Стратегия доставки.** В get_incremental_dm_partition_sql были два
   самостоятельных SQL-оператора DELETE и INSERT, которые адаптер
   выполнял последовательно. Одно подключение к Trino не превращает их
   в partition overwrite. Теперь dbt строит кандидат и пустую
   физическую таблицу при первом запуске; publish вызывает PyIceberg
   0.10.0 над тем же Hive Metastore и MinIO с explicit overwrite_filter
   по всем датам скоупа. Включает пустые дни. Незапрошенные партиции
   не переписываются. Модель доставки защищена от случайной
   incremental SQL-публикации. Стабильны имена DAG/task/table/contract.
2. **SLA.** Деление DECIMAL(19,0)/DECIMAL(19,0) даёт дробную scale 0;
   последующий CAST не восстанавливает долю. Для двух движений 48 и 49
   часов должно быть 0.5, а не округлённое целое. Теперь числитель
   DECIMAL(29,10); timestamp(6) обрабатывается с точностью до микросекунд,
   порог строго > 172800000000 микросекунд. Без отгрузки NULL для
   длительности/доли. Сверка DQ считает SLA непосредственно по
   физическим timestamps.
3. **Реальный replay.** После успешного checkpoint сравнение текущего
   DDS и стейта даёт пустой диф. Протокол требует повторить исходную
   область batch_id. Теперь на mode=replay исходный scope_json
   добавляется к дифу. В обычном запуске без изменений чужие
   партиции/ключи не пишутся.
4. **Восстановление и checkpoint.** До публикации сохраняется pending
   scope в ctl.dm_publish_pending, новый run после исчерпания retry
   включает невосстановленные ключи. До DQ снимки движений, продаж и
   аптек физически фиксируются в staging, checkpoint копирует этот
   вход, а не live VIEW. Журнал refresh обновляется MERGE по dag_id/run_id.
   dm-init не обнуляет существующий checkpoint (создаёт только
   отсутствующие таблицы, с явным пустым bootstrap).
5. **Готовность.** Раньше счётчик ready мог оставаться прежним во
   время корректировки того же количества строк DDS. Перед записью
   статусы становятся loading; сенсор также проверяет отсутствие
   незавершённых порций. Подтверждение дней делается после успешной
   порции с явно переданной датой наблюдения в MSK; backfill проверяет
   журнал загрузчика. Fixture передаёт бизнес-дату. Пустой
   подтверждённый день не блокируется. Исторический сценарий
   преподавателя предполагает неизменный DDS между prep/publish;
   параллельные независимые загрузки и публикации не дают единого
   multi-table snapshot всего DDS и не заявлены как такой механизм.
6. **DQ.** Добавлены обязательные поля, дубли BK строк фактов, проверка
   связей со справочниками, проверка weighted average/SLA и NULL,
   независимая сверка Rx и длительности. Возврат только в отдельный
   день, неопределённая длительность и отрицательное нетто допустимы.
7. **BI.** Последнее обновление берёт max_by(business_date,updated_at),
   а не MAX(business_date); после исторического запуска последний день
   может стать меньше. Обязательная одна валюта и defaultDataMask с
   фильтром RUB. Фильтры и группировки используют BK + имя, чтобы не
   слить одноимённые аптеки и поставщиков. SQL метрика ранжирования по
   значению и BK задаёт Top-N, одинаковая для графика и таблицы маршрутов.
   Улучшены SLA-процент и SQL HAVING, проверка сумм верификатором в
   валюте RUB. Native range явно описан как полуоткрытый. Требуется
   реальное подтверждение поведения Superset 4.1.1 в браузере.
8. **Разворачивание.** Отдельное имя основного Compose, новые тома, DAG
   активны после первого запуска. Сценарный проект hw3s поднимается
   из тех же исходников на своих томах, DAG paused, Trino localhost:18080,
   не требует IP WSL команды или ручного копирования файлов S3/HMS.
   README, манифесты и документация согласованы, чекер не изменялся.

## Верификация

- Teacher checker --self-test: OK.
- 8 офлайн-тестов HW3: SQL кандидатов сопоставлен с oracle преподавателя,
  DQ на дефектах всех витрин/справочников, переносы и пустой день,
  сохранённый replay scope, checkpoint по фиксированному входу, граница
  48 часов + 1 мкс, валюта/последнее обновление BI, реальный PyIceberg
  overwrite/replay/empty day на временном каталоге с Parquet. Файл
  незатронутой партиции при этом сохранился.
- 10 регрессионных тестов HW2 пройдены, включая протокол loader.
- SQL-вычисления в тестах идут после трансляции Trino→DuckDB;
  PyIceberg тестируется с локальным SQL catalog, не с HMS/MinIO.
- Сборку Docker, реальный Trino, Airflow CLI, REST Superset и сценарный
  end-to-end тест не запускали. Установить dbt-core/dbt-trino в среде
  ревью не удалось (пакеты не найдены в доступном индексе); dbt parse
  не выдаётся за выполненный. Бонус dbt и ручные баллы определяет
  проверяющий, включая использование PyIceberg native writer.

Порядок реальной проверки (Windows PowerShell) — docs/hw3_validation.md.

## Точный список файлов

Изменено: 46. Добавлено: 5. Удалённых файлов нет.

### Изменены

- `.env.example`
- `README.md`
- `dags/README.md`
- `dags/dm_delivery_partition.py`
- `dags/dm_lib.py`
- `docker-compose.scenario.yml`
- `docker-compose.yml`
- `docs/adr/012-hw3-datamart-bi.md`
- `docs/datamart_mapping.md`
- `docs/run_journal.md`
- `docs/sources.md`
- `dwh/dbt_project.yml`
- `dwh/ddl/01_dm_ctl.sql`
- `dwh/macros/dm.sql`
- `dwh/models/datamart/delivery_daily.sql`
- `dwh/models/datamart/schema.yml`
- `dwh/models/dm_staging/dm_delivery_candidate.sql`
- `dwh/models/dm_staging/dm_delivery_scope.sql`
- `dwh/models/dm_staging/dm_movement_current.sql`
- `dwh/models/dm_staging/dm_pharmacy_current.sql`
- `dwh/models/dm_staging/dm_sale_line_current.sql`
- `dwh/models/dm_staging/dm_sales_scope.sql`
- `dwh/models/dm_staging/dm_state_delivery.sql`
- `dwh/models/dm_staging/schema.yml`
- `dwh/models/sources.yml`
- `dwh/tests/dm_delivery_amounts.sql`
- `dwh/tests/dm_delivery_lines.sql`
- `dwh/tests/dm_delivery_reconcile.sql`
- `dwh/tests/dm_purchase_keys.sql`
- `dwh/tests/dm_purchase_lines.sql`
- `dwh/tests/dm_sales_keys.sql`
- `dwh/tests/dm_sales_lines.sql`
- `dwh/tests/dm_sales_reconcile.sql`
- `hw03_submission.main.yaml`
- `hw03_submission.scenario.yaml`
- `hw03_submission.yaml`
- `infra/airflow/Dockerfile`
- `infra/airflow/requirements.txt`
- `scripts/hw03/apply_dm_ddl.py`
- `scripts/hw03/backfill_readiness.py`
- `scripts/hw03/dm_ctl.py`
- `scripts/hw03/superset_bi.py`
- `scripts/hw03/superset_bi_verify.py`
- `scripts/hw03_fixture`
- `scripts/load_dds`
- `tests/hw2/test_incremental.py`

### Добавлены

- `dags/dm_iceberg.py`
- `docs/hw3_review.md`
- `docs/hw3_validation.md`
- `tests/hw3/requirements.txt`
- `tests/hw3/test_review.py`
