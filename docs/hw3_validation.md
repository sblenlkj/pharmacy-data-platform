# Проверка ДЗ-3 на Windows / Docker Desktop

Все команды ниже выполняются в **PowerShell из корня распакованного проекта**
(где лежит docker-compose.yml). Исходные данные генерируются штатным
bootstrap ДЗ-1/ДЗ-2. Не надо заранее клонировать тома MinIO или базы HMS.
Старые тома ДЗ-2 не переиспользуются: в этой версии добавлены line_cost,
новый формат стейта доставки и служебные таблицы. Два стенда одновременно
не нужны.

## 0. Офлайн-тесты (без Docker)

SQL кандидатов сверяется с oracle преподавателя, DQ-проверки и скоупы
старых/новых ключей — на fixture чекера (DuckDB после трансляции
Trino→DuckDB); нативный overwrite PyIceberg — на временном локальном
каталоге с реальными Parquet-файлами. Это не проверка Trino decimal-типов
и HMS/MinIO — они проверяются ниже на стенде.

```powershell
python -m pip install -r tests/hw3/requirements.txt
python -m unittest discover -s tests/hw3 -v
```

Ожидается 8 тестов OK (SQLTests, IcebergTest, ContractConfigTest).
Docker не нужен.

## 1. Основной стенд

```powershell
docker compose ls
docker compose config --quiet
docker compose up -d --build
docker compose ps -a
```

Если порты 5432/6432/8080/9000 и др. заняты прежним Compose-проектом,
остановить его через Docker Desktop, либо docker compose stop из каталога
того проекта. Не удалять тома старой домашки. Новый проект по умолчанию
называется pharmacy-hw3. Не передавать другое -p или старый
COMPOSE_PROJECT_NAME без синхронизации манифеста.

Следить за завершением загрузок:

```powershell
docker compose logs -f --tail=100 dwh-init dm-init
```

Ожидаемые маркеры INITIAL DDS LOAD DONE, ICEBERG MAINTENANCE DONE,
DM STRUCTURES DONE. Ctrl+C прекращает просмотр логов, не контейнеры.
В docker compose ps -a сервисы db-init, cdc-init, dwh-init, dm-init,
airflow-init, superset-init должны быть Exited (0). Основные сервисы,
scheduler и webserver Airflow, Superset — Up/healthy.

```powershell
docker compose exec -T airflow-scheduler airflow version
docker compose exec -T airflow-scheduler airflow dags list-import-errors
docker compose exec -T airflow-scheduler python -c "import pyiceberg, pyarrow; print(pyiceberg.__version__, pyarrow.__version__)"
docker compose exec -T airflow-scheduler airflow dags list
```

Airflow 2.11.x, ошибок импорта нет, видны три DAG:
dm_purchase_full, dm_delivery_partition, dm_pharmacy_sales_incremental.

## 2. Первое наполнение

Airflow: http://localhost:8081, admin/admin. На основном стенде DAG
активны со старта, выполняют последнее завершившееся суточное расписание.
Во вкладке Grid убедиться, что по каждому DAG есть успешный run из пяти
задач (wait_dds → prep → dq_checks → publish → checkpoint).
Если scheduled run ещё выполняется — дождаться. Если сенсор ждёт, проверить
journal готовности, а не запускать SQL наполнения вручную:

```powershell
docker compose exec -T trino trino --execute "SELECT dataset, max(business_date), count_if(status='ready') FROM iceberg.ctl.dds_readiness GROUP BY 1"
docker compose exec -T trino trino --execute "SELECT batch_id, status FROM iceberg.ctl.load_batches"
docker compose exec -T trino trino --execute "SELECT dag_id, run_id, business_date, strategy, rows_written, status FROM iceberg.ctl.dm_refresh_log ORDER BY updated_at DESC"
```

Для нового ручного запуска через UI Airflow выбрать Trigger DAG w/ config,
например {"business_date":"2026-12-18","batch_id":"manual-initial"}.
Использовать дату с подтверждённой готовностью всех трёх датасетов,
включающую всю исходную историю. Выполнить все три DAG с одной датой.
Если требуется подтвердить новый день, после догоняющей загрузки raw
выполнить штатный loader (он сам ведёт журнал):

```powershell
docker compose run --rm -T --no-deps tools python scripts/load_dds
```

Сенсоры не должны принимать неподтверждённую дату. Смена даты в fixture
и полные пересчёты руками в основном стенде не нужны.

## 3. Чекер без изменений DDS

Установить зависимости на Windows-хосте; Airflow CLI нужен Docker
Desktop, поэтому чекер целиком запускается с хоста, не из tools.

```powershell
python -m pip install -r hws_descriptions/hw3/self_checker/requirements.txt tzdata
python hws_descriptions/hw3/self_checker/hw03_check.py --self-test
```

Проверить бизнес-дату последнего успешного обновления каждой витрины:

```powershell
docker compose exec -T trino trino --execute "SELECT dag_id, max_by(business_date,updated_at) AS bd FROM iceberg.ctl.dm_refresh_log WHERE status='success' GROUP BY 1"
```

Если все три даты совпадают, подставить эту дату в переменную bd
(пример — 2026-12-18; не использовать её вслепую):

```powershell
$bd = '2026-12-18'
python hws_descriptions/hw3/self_checker/hw03_check.py --submission hw03_submission.yaml --business-date $bd --json reports/hw03_report.json
```

Ожидается exit 0, airflow pass 1/1, data.purchases, data.deliveries,
data.sales по 2/2 = 7 подтверждённых автоматических баллов.
Стратегии strategy.* будут unverified (для Iceberg код/журналы
оцениваются вручную), это не ошибка. При расхождении дат перезапустить
три DAG на единой подтверждённой дате и дождаться checkpoint.

## 4. BI

```powershell
docker compose run --rm -T --no-deps tools python scripts/hw03/superset_bi.py
docker compose cp scripts/hw03/superset_bi_verify.py superset:/tmp/
docker compose exec -T superset python /tmp/superset_bi_verify.py
```

Ожидается три созданных дашборда и 22 чарта (18 обязательных + три отметки
последнего обновления + таблица числа измеренных движений для топа
направлений). В конце verify — ИТОГ: все чарты исполняются...
Прочитать возможные сообщения FAIL, а не только финальное число.

Superset: http://localhost:8088, admin/admin. Проверить глазами:

- Закупки: стоимость, количество, взвешенная цена; топ-5 товаров и
  поставщиков; категории, детализация, динамика по месяцам.
- Доставка: среднее время, доля SLA, нагрузка, медленные направления,
  полнота измерений. Проверить совпадение топ-5 на графике и в таблице
  числа измерений, исключение неизмеренных направлений.
- Продажи: gross/refund/net, DISTINCT чеки, средний чек, Rx/остальные,
  аптеки, динамика. Возвраты положительные, net может быть отрицательным.
- Валюта: RUB по умолчанию, один обязательный выбор; очистка выбора
  не должна приводить к суммированию нескольких валют.
- Все показатели (включая итоги) должны изменяться при фильтрах.
  Таблица последнего обновления глобальная, фильтры отчёта её не сменяют.
  При равных показателях Top-N должен выбирать меньший business key.
- Superset имеет исключительную верхнюю границу календарного range:
  например для 1–3 октября выбирать начало 01.10 00:00, конец 04.10 00:00.
  Подсказки в отчёте описывают эту семантику. Проверить её в браузере.
- На пустом срезе нет ложных нулевых средних или процентов.

Серверная проверка строит query context из сохранённых параметров;
она не является тестом фронтенда. Именно поэтому проверка native-фильтров,
порядка Top-N и визуального вида в браузере обязательна.

## 5. Доказательства стратегий

```powershell
docker compose exec -T trino trino --execute "SELECT dag_id, business_date, strategy, scope_json, rows_written FROM iceberg.ctl.dm_refresh_log ORDER BY updated_at DESC"
docker compose exec -T trino trino --execute 'SELECT committed_at, operation, summary FROM iceberg.datamart."delivery_daily$snapshots" ORDER BY committed_at DESC'
docker compose exec -T trino trino --execute 'SELECT partition, file_path, record_count FROM iceberg.datamart."delivery_daily$files" ORDER BY file_path'
docker compose exec -T trino trino --execute "SELECT * FROM iceberg.ctl.dm_publish_pending"
```

Для доставки summary содержит airflow.run_id и dm.strategy. PyIceberg
overwrite публикует предикат дней через единый commit метаданных каталога;
начальный write может дать APPEND, последующий overwrite внутри
транзакции может иметь DELETE и APPEND snapshots, это штатная механика
Iceberg writer, а не два самостоятельных SQL-коммита Trino. На дельте
сравнить списки файлов до/после: незатронутые даты сохранили файлы, день
со всеми удалёнными фактами исчез. В продажах DELETE/INSERT по ключам.
Журнал pending пуст после успешных checkpoint.

## 6. Отдельная сценарная копия

**Не** выполнять --scenario на основном стенде. Остановить основной, чтобы
освободить память и порты; данных это не удаляет.

```powershell
docker compose stop
docker compose -p hw3s -f docker-compose.yml -f docker-compose.scenario.yml config --quiet
docker compose -p hw3s -f docker-compose.yml -f docker-compose.scenario.yml up -d --build
docker compose -p hw3s -f docker-compose.yml -f docker-compose.scenario.yml ps -a
```

Дождаться Exited (0) dwh-init, dm-init; Airflow scheduler healthy.
Сценарная копия строит DDS штатным bootstrap на независимых томах и
первоначально оставляет три DAG paused. Не запускать би-скрипт на копии.

```powershell
docker compose -p hw3s -f docker-compose.yml -f docker-compose.scenario.yml stop cdc-ingest kafka-connect
docker compose -p hw3s -f docker-compose.yml -f docker-compose.scenario.yml exec -T airflow-scheduler airflow dags list
```

Выполнять сценарий с последним завершившимся московским календарным
днём: он готов после штатного bootstrap и совпадает с датой scheduled run.
Проверить отсутствие старых активных DagRun и pause всех трёх DAG.
Следующая команда вычисляет дату вчера по Europe/Moscow (UTC+03:00):

```powershell
$scenarioBd = python -c "from datetime import datetime,timedelta,timezone; print((datetime.now(timezone(timedelta(hours=3))).date()-timedelta(days=1)).isoformat())"
python hws_descriptions/hw3/self_checker/hw03_check.py --submission hw03_submission.scenario.yaml --business-date $scenarioBd --scenario --dq --json reports/hw03_scenario_dq.json
```

Ожидается 12/12 подтверждённых автоматических баллов (11 основных + 1 DQ):
airflow, data.* (6), replay, recovery, changes, orchestration, bonus.dq.
Сценарий выполняет много реальных DAG, может занимать десятки минут.
При ошибке сначала посмотреть конкретное поле message JSON и task logs UI
Airflow (копия http://localhost:18081), не менять преподавательский чекер.
Для повторной проверки с чистыми сценарными данными создать заново
**только** disposable hw3s; после проверок сохранить отчёт и журналы.
Основной стенд при этом сохраняет собственные данные и BI.

```powershell
docker compose -p hw3s -f docker-compose.yml -f docker-compose.scenario.yml stop
docker compose up -d
```

## 7. Отчёт и сдача

Новые результаты сохранять под стандартными именами
reports/hw03_report.json и reports/hw03_scenario_dq.json, перезаписав
архивные прогоны. В docs/run_journal.md добавить фактические результаты
своего запуска: бизнес-даты, версии, run_id/try_number, scope, DQ,
сравнение агрегатов и BI. Архивные JSON предыдущих прогонов не выдавать
за свежие. Снять видео по
hws_descriptions/hw3/bi_demo_checklist.md, в том числе SQL-сверку и
изменение BI после успешного нового запуска DAG.

Сохранить код в ветке hw3 существующего репозитория. Не коммитить тома,
.env, журналы с credentials или видео. Проверить git diff --cached
--check для кода; исходные технические логи могут содержать пробелы
на концах строк.
