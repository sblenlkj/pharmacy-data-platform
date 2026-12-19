# Карта DDS → datamart → BI (ДЗ-3)

Физический DDS — Iceberg-схема `iceberg.dwh_detailed` (ADR 009–010).
Витрины — Iceberg-схема `iceberg.datamart`; staging витрин —
`iceberg.dm_staging`. Контрактные VIEW `contract_dm` только отображают
поля физических таблиц и в бизнес-коде не используются.

Расчёт всех трёх кандидатов реализован моделями dbt (заявка на бонус +1): `dwh/models/dm_staging/` →
`dwh/models/datamart/` → `dwh/models/contract_dm/`. Публикация доставки использует PyIceberg в Airflow. DDS читается через
`source()` (не `ref()`): селекторы загрузчика DDS (`stg_source_state+`,
`stg_<topic>+`) не затягивают витрины в загрузку порций — наполнение
выполняют только задачи Airflow (проверено `dbt ls`).

| Витрина | Зерно/ключ | Физические DDS-таблицы и JOIN | Физическая таблица результата | DAG | BI-отчёт |
|---|---|---|---|---|---|
| Закупки | дата заказа × поставщик × РЦ × SKU × валюта | `fact_purchase_line` ⋈ `dim_supplier` ⋈ `dim_distribution_center` ⋈ `dim_sku` ⋈ `dim_sku_version` (текущая версия: sku_name, category) | `datamart.purchase_daily` | `dm_purchase_full` | Отчёт 1 «Закупки» |
| Доставка | дата приёмки × РЦ × аптека | `fact_movement` (movement_type='transfer', src_type='dc', dst_type='pharmacy') | `datamart.delivery_daily` (партиция `day(delivery_date)`) | `dm_delivery_partition` | Отчёт 2 «Доставка» |
| Продажи и возвраты | дата документа × аптека × валюта | `fact_sale_line` ⋈ `dim_pharmacy` | `datamart.pharmacy_sales_daily` | `dm_pharmacy_sales_incremental` | Отчёт 3 «Продажи и возвраты» |

## Формулы

### Закупки (`v_purchase_daily`)

- `purchase_date` = дата `ordered_at` в Europe/Moscow (полуоткрытые интервалы,
  интервалы дат — calendar day).
- `line_cost` материализован в `fact_purchase_line` по формуле источника
  `quantity * unit_cost` (ADR 012 п. 6: хранение значения делает DQ
  согласованности содержательным; изначально вычислялся в представлениях —
  ADR 009).
- `purchase_line_count` = COUNT(*) строк закупок; `purchase_qty` = SUM(quantity);
  `purchase_amount` = SUM(line_cost);
  `avg_unit_cost` = `purchase_amount / purchase_qty`, NULL при нулевом знаменателе.
- `supplier_name`, `dc_name`, `sku_name`, `category` — текущие из DDS на
  зафиксированном входном срезе; после пересчёта старая классификация заменяется.
- Аналитика заказов, а не только завершённых приёмок: `received_at` не фильтрует.

### Доставка (`v_delivery_daily`)

- Только `transfer` из `dc` в `pharmacy`; `delivery_date` = дата `moved_at`
  в Europe/Moscow.
- `movement_count` = COUNT(*); `delivered_qty` = SUM(qty) (упаковки).
- `timed_movement_count` — движения с заполненным `dispatched_at`;
  `delivery_minutes_sum` = Σ (moved_at − dispatched_at) в минутах;
  `avg_delivery_minutes` = сумма / timed, NULL при timed = 0.
- SLA — строго больше 48 часов: `late_movement_count` — нарушения;
  `late_share` = late / timed ∈ [0,1], NULL при timed = 0.
- Неизвестная отгрузка входит в количество и объём, но не в длительности и SLA.

### Продажи и возвраты (`v_pharmacy_sales_daily`)

- `sales_date` = дата `receipt_dt` в Europe/Moscow; `doc_type` ∈ {sale, refund}.
- `line_amount` в DDS не хранится: `quantity * unit_price − line_discount`
  (формула источника, см. `contract.v_sale_line`).
- Чеки — DISTINCT `receipt_bk` отдельно для sale/refund.
- `gross_sales_amount`/`sold_qty` — суммы line_amount/quantity для sale;
  `refund_amount`/`returned_qty` — для refund (возвраты положительны в входном
  контракте); `net_sales_amount` = gross − refund; `net_qty` = sold − returned.
- `rx_net_sales_amount` = Σ line_amount со знаком (+sale/−refund) только для
  `is_rx_snapshot = true` — snapshot позиции, не текущий каталог.
- `avg_sale_receipt` = gross / sale_receipt_count, NULL при нуле.
- `pharmacy_name`, `region`, `city` — из `dim_pharmacy` (изменение атрибутов
  аптеки обновляет затронутые ключи). Клиентские данные не нужны.

### Общие правила

- Даты Europe/Moscow; суммы/количества DECIMAL; средние/доли ≥ 6 знаков,
  без округления; NULL-среднее не заменяется нулём; валюты не смешиваются;
  средние/доли при укрупнении — отношение сумм числителей/знаменателей.

## Стратегии обновления и обнаружение изменений

| Витрина | Стратегия | Механика dbt/Iceberg | Обнаружение затронутой области |
|---|---|---|---|
| Закупки | полный пересчёт всей истории до business_date | `purchase_daily` — materialization `table` (полная пересборка из кандидата), партиция `month(purchase_date)` | — (вся история) |
| Доставка | замена дневных партиций затронутых дней; пустой день — очистка партиции | `delivery_daily` — dbt создаёт пустую таблицу, `dags/dm_iceberg.py` вызывает native Iceberg `overwrite` с явным предикатом всех дней скоупа, партиция `day(delivery_date)` | `dm_delivery_scope` — full outer join текущего снимка `dm_movement_current` и стейта `dm_state_delivery` по `movement_bk` + `IS DISTINCT FROM` значимых полей |
| Продажи | delete/insert по составным ключам (sales_date, pharmacy_bk, currency) | `pharmacy_sales_daily` — incremental + стратегия `dm_delete_insert`: `DELETE ... WHERE EXISTS (ключ в скоупе)` + `INSERT`, партиция `month(sales_date)` | `dm_sales_scope` — диф снимков строк чеков по (`receipt_bk`,`line_no`) + все ключи аптек с изменившимися атрибутами (`dm_state_pharmacy`) |

- Общего `updated_at` в DDS нет (запрещено предполагать) — сравнение снимков
  по business key и значимым полям (без хэшей: `IS DISTINCT FROM` по самим
  колонкам); полное чтение DDS для поиска изменений допустимо (условие ДЗ).
- Перенос даты/ключа: диф даёт старую И новую группу — скоуп содержит обе;
  исчезновение последнего факта оставляет ключ в скоупе, в кандидате строки
  нет → overwrite очищает день доставки или DELETE удаляет группу продаж.
  Незатронутые дни/ключи не перепубликуются. Replay повторно включает
  область исходной порции, даже если диф пуст. MERGE в витринах не используется.
- Исправления произвольной давности обрабатываются (не «только вчера»).

### Конвейер запуска (теги dbt; вызовы DAG — dags/README.md)

| Шаг DAG | Закупки | Доставка | Продажи |
|---|---|---|---|
| подготовка | `dm_prep_purchases` (кандидат) | `dm_prep_delivery` (снимок table + скоуп + кандидат) | `dm_prep_sales` (2 снимка table + скоуп + кандидат) |
| публикация | `dm_publish_purchases` + `dm_contract_purchases` | dbt bootstrap при отсутствии, PyIceberg overwrite, `dm_contract_delivery` | `dm_publish_sales` + `dm_contract_sales` |
| checkpoint | — (журнал) | `dm_state_delivery` | `dm_state_sales` (строки + аптеки) |

Первый запуск закупок/продаж строит таблицу CTAS-ом из кандидата.
У доставки dbt создаёт пустую таблицу, writer публикует все дни скоупа.
Бизнес-дата передаётся через dbt vars; текущие снимки являются физическими
staging-таблицами и фиксируются на шаге prep. Checkpoint читает именно их.
Стейт читается скоупом как source(), чтобы prepare не перестраивал его.
dm-init создаёт только отсутствующие пустые стейт-таблицы с
dm_bootstrap_empty=true; уже существующий checkpoint сохраняется.

## Границы транзакций и восстановление

- Подготовка staging отделена от публикации и сохраняется для retry после сбоя.
- В ctl.dm_publish_pending до записи сохраняется область работ. Новый run
  после сбоя добавит её в скоуп. Checkpoint очищает pending только после
  обновления стейта и журнала. Для mode=replay читается также исходный
  scope_json по batch_id из ctl.dm_refresh_log.
- Checkpoint (строка `ctl.dm_refresh_log`, `dm_checkpoint` витрины) — строго
  после успешной публикации; retry не дублирует строку журнала.
- Контролируемый сбой `dag_run.conf.test_fail_once="after_publish"`: исключение
  на первой попытке после записи, до checkpoint; повтор реально перезаписывает
  и завершается без дублей.
- Атомарная непрерывная видимость delete+insert отдельным требованием не
  является; восстановление корректности после сбоя между DELETE и INSERT —
  повтор публикации по тому же staging.

## Проверочные VIEW `contract_dm`

| VIEW | Над чем | Назначение |
|---|---|---|
| `v_purchase_daily`, `v_delivery_daily`, `v_pharmacy_sales_daily` | физические таблицы `datamart.*` (dbt `contract_dm/`) | отображение полей для чекера, без пересчёта |
| `v_dds_readiness` | `ctl.dds_readiness` | готовность дней DDS (dataset, business_date, status, row_count) |
| `v_refresh_log` | `ctl.dm_refresh_log` | журнал запусков (dag_id, run_id, batch_id, strategy, scope_json, rows_written) |
| `v_dq_results` | `ctl.dm_dq_results` | результаты DQ-проверок |

Все представления перестраиваются задачей `publish` каждого DAG (тег
`dm_contract_<mart>` входит в publish-селектор; общие представления журналов
несут все три тега — CREATE OR REPLACE VIEW идемпотентен): стенд, поднятый
из репозитория с нуля, получает их первым запуском DAG-а.

## DQ (бонус +2)

Singular-тесты `dwh/tests/dm_<mart>_*.sql` с тегами `dm_dq_<mart>` —
по 4 семейства на витрину: ключи/NOT NULL, вход строк DDS (знаки,
doc_type, согласованность заголовка чека), бизнес-формулы агрегата
(net = gross − refund, late ≤ timed ≤ all, взвешенные средние, NULL при
нулевом знаменателе), сверка кандидата с прямой агрегацией DDS
(ловит размножение фактов после JOIN и отсутствующие справочники).
Запускаются DQ-задачей DAG до публикации (`dbt test --select
tag:dm_dq_<mart>`); dwh-init исключает их (`--exclude tag:dm_mart`).

## Историческая верификация команды (2026-12-13, до ревью)

Ручная эмуляция задач DAG (tools-контейнер, те же dbt-вызовы, бизнес-дата
2026-10-03) на рабочем стенде:

- Первое наполнение: закупки 3093 групп, доставка 432, продажи 12 603;
  официальный чекер `hw03_check.py` (read-only, без airflow-секции,
  отчёты `reports/hw03_task2_check*.json`) — `data.*` pass по всем
  трём витринам (сверка contract_dm ↔ физические таблицы ↔ эталон).
- Повтор без изменений: скоупы доставки/продаж пустые, публикация
  выполняет DELETE(0)+INSERT(0), контрольные суммы витрин неизменны.
- Исправление старых данных (line_discount чека 2025-04-03, quantity
  закупки 2025-02-15): скоуп продаж ровно 1 ключ, полный пересчёт закупок;
  чекер pass.
- Перенос дат (+1 день: движение 2026-05-27→28, чек 2025-04-03→04):
  скоуп доставки — оба дня (старая партиция заменена, новая создана),
  скоуп продаж — оба ключа, старая группа-одиночка удалена; чекер pass.
- Исчезновение группы доставки (удалены все движения дня/РЦ/аптеки):
  партиция дня очищена, агрегат удалён, DQ pass.
- Восстановление DDS (UPDATE + INSERT из Iceberg time-travel): все
  контрольные суммы вернулись к базовым, чекер pass.
- `dbt ls --select 'stg_source_state+'` не содержит dm-моделей;
  `dbt test --exclude tag:dm_mart` — 24 DDS-теста PASS.

Журнал прогонов DAG и сценарный режим — после задачи 3 (docs/run_journal.md).

## Отвергнутые альтернативы

- **Grafana вместо Superset** — слабее BI-семантика: таблица итогов одной
  строкой и «среднее как отношение сумм» требуют обходных приёмов.
- **MERGE для продаж** — прямо запрещён заданием (не заменяет delete/insert).
- **Обновение витрин по `now()`/вчера** — не покрывает исправления произвольной
  давности и переносы дат.
- **Полная перезапись инкрементальных витрин** — не заменяет требуемую стратегию
  (условие ДЗ).
- **Чтение `contract_dwh` в DAG/dbt/DQ** — запрещено; вход только физический DDS
  и собственный staging.
