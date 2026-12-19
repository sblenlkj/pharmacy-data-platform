# Журнал запуска ДЗ-3

Итоговое состояние (ветка hw3, все задачи закрыты):

- задача 2 (витрины dbt) — чекер data-фазы pass 2026-12-13; дизайн и
  соответствие колонок — `docs/datamart_mapping.md`, ADR-012;
- задача 3 (DAG и сенсоры) — чекер pass 2026-12-14; эксперименты стратегий
  записи (первое наполнение, исправление, перенос даты, пустая группа,
  повтор, сбой после commit + retry, ожидание сенсора, DQ-негативы) —
  таблица в разделе задачи 3;
- задача 4 (самопроверка) — сценарный прогон `--scenario --dq` 12/12
  авто-баллов и регулярный прогон pass; итоговые отчёты чекера —
  `reports/hw03_scenario_dq.json`, `reports/hw03_report.json`
  (артефакты защиты);
- задача 5 (BI) — 3 дашборда Superset, 22 чарта, верификация в разделе 5.

Сырые подтверждения стратегий: `ctl.dm_refresh_log` (strategy / scope_json
/ rows_written по каждому run_id из таблиц ниже), Iceberg-снапшоты витрин
на стенде, отчёты чекера в `reports/`.

---

## Задача 3: DAG и сенсоры — прогон 2026-12-13/14, стенд hw3

Окружение: Airflow 2.11.2 (LocalExecutor), dbt-trino 1.12.0, Trino 484 +
Iceberg + MinIO. Бизнес-дата всех прогонов — 2026-10-03 (конец наполненного
периода: последние чеки 2026-10-04 01:59 МСК). trigger:
`airflow dags trigger <dag> --run-id <id> --conf '{"business_date":...,
"batch_id":...}'` внутри `airflow-scheduler`.

| Прогон | run_id | Наблюдение | Время |
|---|---|---|---|
| Первое наполнение закупок | manual_test_p3 | 5 задач success; refresh_log: full/[]/3093; purchase_daily 3093 строки = прямая агрегация DDS (0 расхождений FULL OUTER JOIN) | 49 с |
| Суточный scheduled run | scheduled__2026-12-12T21:00… (все 3 DAG) | business_date=2026-12-13 из data interval, день подтверждён пустым в ctl.dds_readiness → полный проход и штатное завершение, не занимает слот max_active_runs | 160–170 с |
| Доставка, пустой скоуп | manual_test_d2 | state==DDS → скоуп [], DELETE+INSERT 0 строк реально исполнены (кастомная стратегия dm_partition в одной сессии Trino) | 66 с |
| Продажи, пустой скоуп | manual_test_s2 | скоуп [["2026-10-04","PH-S0000000042-0001","RUB"]] — группа за границей среза bd (стейт шире среза после scheduled run); кандидат пуст → DELETE группы, rows_written=0: исчезновение группы | 81 с |
| Повтор закупок (replay) | manual_test_p3_replay (batch hw03_test_p3, mode=replay) | полный пересчёт 3093 строки, суммы неизменны (354 815 180.00), дублей нет, своя строка журнала с исходным batch_id | ~60 с |
| Повтор продаж (replay) | manual_test_s2_replay | скоуп [], rows_written=0, итоги неизменны | ~75 с |
| Исправление доставки | manual_test_d3_correct (DDS: qty+1 у MOV-…-0001657, 2026-05-27) | скоуп [["2026-05-27"]], rows_written=72, delivered_qty группы 245→246 | 66 с |
| Перенос даты доставки | manual_test_d4_move (DDS: moved_at+1d у MOV-…-0000744) | скоуп ОБА дня [["2026-05-27"],["2026-05-28"]], rows_written=73; партиция 2026-05-28 = 1 строка (перенесённая группа), 2026-05-27 пересобрана | 67 с |
| Исправление продаж | manual_test_s5_correct (DDS: quantity 1→3 у RCPT-…-0014247 line 2) | скоуп ровно один ключ [["2026-09-20","PH-S0000000042-0005","RUB"]], rows_written=1, gross 3859.5→6879.5 (+2×1510), sold_qty 3→5 | 79 с |
| Сбой после commit и retry | manual_test_s3_fail (test_fail_once=after_publish) | publish try=2 (сбой на 1-й попытке после записи, до checkpoint), итог success; дублей ключей 0, строка журнала 1, итоги неизменны | ~90 с |
| Ожидание сенсора | manual_test_s4_hold | удалена строка ctl.dds_readiness sales/2026-10-03 → wait_dds up_for_reschedule, publish не стартует; возврат строки (ready/0) → DAG success | ожидание ~1 мин |
| DQ-негатив (продажи) | manual_test_s6_dqbad (DDS: quantity=-1) | dq_checks failed (dm_sales_lines: 2 нарушения, sample_keys с receipt_bk), publish upstream_failed, витрина неизменна, строки журнала нет; исправление → manual_test_s7_dqfix success, агрегат вернулся к исходному | ~60 с + ~75 с |
| DQ-негатив (доставка) | manual_test_d5_dqbad (DDS: dispatched_at=moved_at+1ч) | dm_delivery_lines: acceptance_before_dispatch, публикация заблокирована | ~60 с |
| DQ-негатив (закупки) | manual_test_p4_dqbad (DDS: quantity=-1) | dm_purchase_lines + dm_purchase_amounts fail, публикация заблокирована | ~55 с |
| Финальный сверочный прогон | manual_test_final_{p,d,s} после отката всех тест-мутаций DDS | все success; закупки: 0 расхождений с прямой агрегацией DDS; итоги вернулись к исходным (доставка 201 131/25 844, продажи 65 402 585.06/479 694.40/12 603) | 60–90 с |

Чекер (фаза данных в tools-контейнере по hw03_submission.container.yaml,
инспекция Airflow с хоста по hw03_submission.yaml, business-date 2026-10-03):
`data.purchases/deliveries/sales: pass 2/2`, `airflow: pass 1/1`;
`strategy.*: unverified` — для Trino подтверждаются вручную (Iceberg
commits/манифесты + этот журнал), native-аудит только для Greenplum.
Открытые на момент задачи 3 пункты (fixture сценарного режима, BI-отчёты)
закрыты в задачах 4–5 ниже.

---

## Задача 4: самопроверка — 2026-12-14/15, стенды hw3s (сценарий) + hw3 (регулярный)

**line_cost материализован в fact_purchase_line** (формула источника
quantity*unit_cost; раньше вычислялся в представлениях): dq_bad-дефект
`PO0.line_cost=101` fixture-протокола становится физически представимым,
DQ `dm_purchase_lines` получает построчную ветку `line_cost_mismatch`,
`dm_purchase_reconcile` — сверку с независимой формулой. Пересборка факта
`--full-refresh` + контроль: 5408 строк, sum(line_cost)=sum(quantity*unit_cost),
FULL OUTER JOIN с опубликованной витриной — 0 расхождений по всем
группам/суммам; прогон DAG `manual_linecost_verify` — success, 3093 строки,
итог 354 815 180.00 неизменен.

**Инцидент**: развернутые staging-view стенда оказались старее кода
репозитория (зашитое окно последней CDC-порции, таблицы stg_source_state
не было) — первый full-refresh факта собрал 1 строку из «однострочных» view.
Восстановление: stg_source_state из полного raw (200 337 строк состояния),
три staging-view актуальным кодом, факт пересобран (контроль выше).
Витрины не пострадали (сенсор отсёк запуск: расхождение row_count).

**Fixture-команда** `scripts/hw03_fixture` (seed/correct/move/delete/hold/
release/dq_bad/dq_fix, спецификация seed из self_checker/hw03_fixture.py).
Смоук на сценарном стенде (оракул чекера): validate_seed для
seed/correct/move/delete — ok; hold→loading, release→ready с совпадением
row_count; dq_bad: закупки «line_cost != quantity * unit_cost», доставка
«Приёмка раньше отгрузки», продажи «Отрицательные продажи/возвраты» —
буквальные дефекты contract_dwh; dq_fix восстанавливает; зачистка — 0
остатков.

**Сценарный стенд hw3s**: клон minio+hms (pg_dump), свежая metadata-БД
Airflow (DAG-и paused — проверено инспектором чекера: 2.11.2, 0 ошибок
импорта, @daily, Europe/Moscow), CDC не поднимается; trino 0.0.0.0:18080
(доступ из WSL через шлюз Windows-NAT — loopback-порты Docker дают RST).
Основной стенд на время сценарного прогона остановлен (память VM не
вмещает два стенда + k3s).

**Сценарный прогон чекера** (`--business-date 2026-10-03 --scenario --dq`,
отчёт `reports/hw03_scenario_dq.json`) — **полностью зелёная, exit 0**.
Подготовка окружения: основной стенд погашен с `docker update
--restart=no` (память VM не вмещает два стенда + k3s, а автоперезапуск
основного стенда рвёт лимиты чекера: 90 с fixture / 60 с exec-опрос), в
airflow-scheduler на время прогона запущен keep-warm демон (импорт
Airflow каждые 20 с — при вымывании page-cache голый import не влезает
в 60-с exec-RPC), Trino прогрет реальным seed заранее (25 с холодный /
13.5 с тёплый при лимите 90 с):

| Проверка | Результат |
|---|---|
| airflow | pass 1/1 |
| data.purchases / data.deliveries / data.sales | pass 2/2 ×3 |
| replay | pass 1/1 |
| recovery (fail once → повтор) | pass 1/1 |
| changes (correct/move/delete) | pass 1/1 |
| orchestration (hold/release) | pass 1/1 |
| bonus.dq (dq_bad → блокировка публикации → dq_fix) | pass 1/1 |

Итог 12/12 автоматических баллов; strategy.* — unverified по протоколу
(серверный аудит), bi.*/bonus.solo/dbt — ручные категории. После прогона
стенд чистый: DAG-и paused, незавершённых ранов нет.

**Регулярный прогон на основном стенде** (отчёт `reports/hw03_report.json`):
`data.purchases/deliveries/sales: pass 2/2`, `airflow: pass 1/1`, exit 0.
Доступ из WSL — публикация trino основного стенда на 0.0.0.0:18082
(`docker-compose.hostnet.yml`, манифест `hw03_submission.main.yaml` с
адресом шлюза 172.25.160.1); `up -d` без override-файла откатывает
публикацию обратно на 127.0.0.1 — применять всегда с обоими `-f`.

Техобслуживание стенда по итогам прогонов: dm_state_delivery /
dm_state_sale_line пересозданы drop + перезапуском dm-init (PASS=6; после
аварийного останова указатель HMS ссылался на недоехавшие в MinIO
метаданные Iceberg — витрины не затронуты, пустой стейт пересобирается
полным пересбором при следующем ране DAG по конструкции); после успешного
dm-init заново поднята depends_on-цепочка airflow, `airflow jobs check` —
один живой job.

---

## Задача 5: BI-отчёты Superset — прогон 2026-12-14/15, стенд hw3

Окружение: Superset 4.1.1 (кастомный образ: sqlalchemy-trino==0.5.0 +
psycopg2-binary==2.9.13 + superset_config.py в /app/pythonpath — без него
образ игнорирует DATABASE_URL и уходит на SQLite в superset_home; поймано
по пустому списку пользователей при живом healthcheck), metadata-БД
postgres 16.16. Подключение `trino://admin@trino:8080/iceberg`, схема
`datamart` + `ctl` (BI читает физические таблицы, не contract_dm).

Загрузка отчётов: `scripts/hw03/superset_bi.py` (tools-контейнер, REST API,
идемпотентно по именам): подключение, 4 датасета (3 витрины +
ctl.dm_refresh_log), 22 чарта, 3 дашборда «ДЗ-3 · …» с native-фильтрами
и раскладкой. Грабли API 4.1, закрытые в скрипте: обновления только PUT;
PUT датасета требует id существующих метрик и режет read-only поля колонок;
раскладка дашборда и привязка чартов — `json_metadata["positions"]`
(top-level position_json сохраняется, но чарты не привязывает); uuid
датасетов REST не отдаёт — читаются из metadata-БД (psycopg2); CSRF —
`/api/v1/security/csrf_token/` (без подчёркивания).

Проверка: `scripts/hw03/superset_bi_verify.py` in-process в контейнере
superset (`docker compose cp` + `exec`): REST не разворачивает form_data
сохранённого чарта, поэтому QueryContext строится сам
(QueryContextFactory; метрики-имена → SQL-adhoc по сохранённым метрикам,
granularity = main_dttm датасета — через неё применяется фильтр «Период»;
is_timeseries только для временных осей, иначе GROUP BY обрастает днём).

| Проверка | Результат |
|---|---|
| 22 чарта (3 дашборда) | все `success`; строки: закупки-детализация 2742 (SKU×поставщик), продажи-динамика 548 дней, Rx/остальные 548, сравнение аптек 36, топ-10 аптек 10, возвраты/продажи 36 аптек, доставка 12 (6 дней × РЦ), полнота 4 РЦ |
| Таблицы итогов vs Trino (12 метрик, допуск 1e-6) | закупки 354 815 180.00 / 1 620 800 / 218.913611; доставка 25 844 / 201 131 / 24.000000 ч / 0% SLA; продажи 65 402 585.06 / 479 694.40 / 64 922 890.66 / 21 000 чеков / 3 114.408812 — все OK |
| «Обновление витрины» vs ctl.dm_refresh_log | закупки full 3093 строк bd=2026-12-13; доставка partition bd=2026-10-03; продажи delete_insert bd=2026-12-13 — OK (max_by по updated_at) |
| Фильтры (native-семантика: валюта + период, AND) | закупки за 2025-02-15 RUB = 354 469 500.00; продажи за 2026-09-01 RUB = 137 794.55 — совпало с прямой агрегацией Trino; период полуоткрытый [полночь первой; полночь дня после последней) |
| Дашборды | чартов 7/8/7, фильтры: Закупки — Период/Валюта(одна, RUB)/РЦ/Поставщик/Категория/SKU; Доставка — Период/РЦ/Аптека; Продажи — Период/Валюта/Регион/Город/Аптека; таблица «Обновление витрины» исключена из «Периода» |

Низкие row counts закупок (2 месяца) и доставки (6 дней) — свойство
данных DDS (закупки: 2025-02-15 массово + 2026-09-05 DELTA-строки;
движения на 6 датах), не дефект чартов (проверено прямой агрегацией
Trino). Нарушений SLA в данных нет (все длительности ровно 24 ч) —
0% это корректный NULL-safe расчёт, не заглушка.
