#!/usr/bin/env python3
"""Внутрипроцессная проверка BI-отчётов ДЗ-3 в контейнере Superset.

REST API Superset 4.1 не разворачивает form_data сохранённого чарта в
query context на сервере (это делает фронтенд), поэтому проверка идёт тем
же кодом, что и PUT /api/v1/chart/warm_up_cache: Slice.get_query_context()
+ ChartDataCommand.run(). Запуск с хоста WSL:

    docker compose cp scripts/hw03/superset_bi_verify.py superset:/tmp/
    docker compose exec -T superset python /tmp/superset_bi_verify.py

Проверяет: (1) все чарты трёх дашбордов исполняются без ошибок; (2) таблицы
итогов и «Обновление витрины» совпадают с прямой агрегацией Trino
(допуск 0.000001, как у чекера ДЗ-3); (3) чарты привязаны к дашбордам и
native-фильтры сохранены. Скрипт только читает: force=True лишь обходит
кэш чтения, состояние витрин и метаданных не меняется.
"""
import sys
import traceback
from decimal import Decimal, InvalidOperation

TRINO = {"host": "trino", "port": 8080, "user": "admin", "catalog": "iceberg"}
TOL = Decimal("0.000001")

DASHBOARDS = ["ДЗ-3 · Закупки", "ДЗ-3 · Доставка из РЦ в аптеки", "ДЗ-3 · Продажи и возвраты"]

CHARTS = [
    "Закупки — обновление витрины", "Закупки — итоги", "Закупки — динамика по месяцам",
    "Закупки — топ-5 товаров по стоимости", "Закупки — структура по категориям",
    "Закупки — топ-5 поставщиков по стоимости", "Закупки — детализация SKU × поставщик",
    "Доставка — обновление витрины", "Доставка — итоги", "Доставка — нагрузка РЦ по дням",
    "Доставка — среднее время по РЦ", "Доставка — нарушения SLA по РЦ",
    "Доставка — топ-5 медленных направлений", "Доставка — измеренные движения по направлениям",
    "Доставка — полнота измерения времени по РЦ",
    "Продажи — обновление витрины", "Продажи — итоги", "Продажи — динамика продаж и возвратов",
    "Продажи — топ-10 аптек по нетто-продажам", "Продажи — возвраты к продажам по аптекам",
    "Продажи — нетто-продажи Rx и остальные", "Продажи — сравнение аптек",
]

# (чарт, колонка ответа, прямой SQL к физическим таблицам Trino)
CHECKS = [
    ("Закупки — итоги", "Стоимость закупок",
     "SELECT SUM(purchase_amount) FROM iceberg.datamart.purchase_daily WHERE currency='RUB'"),
    ("Закупки — итоги", "Упаковки",
     "SELECT SUM(purchase_qty) FROM iceberg.datamart.purchase_daily WHERE currency='RUB'"),
    ("Закупки — итоги", "Средняя цена (Σстоимость/Σупаковки)",
     "SELECT SUM(purchase_amount)/NULLIF(SUM(purchase_qty),0) FROM iceberg.datamart.purchase_daily WHERE currency='RUB'"),
    ("Доставка — итоги", "Перемещения",
     "SELECT SUM(movement_count) FROM iceberg.datamart.delivery_daily"),
    ("Доставка — итоги", "Упаковки",
     "SELECT SUM(delivered_qty) FROM iceberg.datamart.delivery_daily"),
    ("Доставка — итоги", "Среднее время доставки, ч",
     "SELECT SUM(delivery_minutes_sum)/NULLIF(SUM(timed_movement_count),0)/60.0 "
     "FROM iceberg.datamart.delivery_daily"),
    ("Доставка — итоги", "Нарушения SLA, %",
     "SELECT 100.0000000000*SUM(late_movement_count)/NULLIF(SUM(timed_movement_count),0) "
     "FROM iceberg.datamart.delivery_daily"),
    ("Продажи — итоги", "Продажи",
     "SELECT SUM(gross_sales_amount) FROM iceberg.datamart.pharmacy_sales_daily WHERE currency='RUB'"),
    ("Продажи — итоги", "Возвраты",
     "SELECT SUM(refund_amount) FROM iceberg.datamart.pharmacy_sales_daily WHERE currency='RUB'"),
    ("Продажи — итоги", "Нетто-продажи",
     "SELECT SUM(net_sales_amount) FROM iceberg.datamart.pharmacy_sales_daily WHERE currency='RUB'"),
    ("Продажи — итоги", "Чеки продажи",
     "SELECT SUM(sale_receipt_count) FROM iceberg.datamart.pharmacy_sales_daily WHERE currency='RUB'"),
    ("Продажи — итоги", "Средний чек",
     "SELECT SUM(gross_sales_amount)/NULLIF(SUM(sale_receipt_count),0) "
     "FROM iceberg.datamart.pharmacy_sales_daily WHERE currency='RUB'"),
    ("Закупки — обновление витрины", "Бизнес-дата обновления",
     "SELECT CAST(max_by(business_date, updated_at) AS varchar) FROM iceberg.ctl.dm_refresh_log "
     "WHERE dag_id='dm_purchase_full' AND status='success'"),
    ("Доставка — обновление витрины", "Бизнес-дата обновления",
     "SELECT CAST(max_by(business_date, updated_at) AS varchar) FROM iceberg.ctl.dm_refresh_log "
     "WHERE dag_id='dm_delivery_partition' AND status='success'"),
    ("Продажи — обновление витрины", "Бизнес-дата обновления",
     "SELECT CAST(max_by(business_date, updated_at) AS varchar) FROM iceberg.ctl.dm_refresh_log "
     "WHERE dag_id='dm_pharmacy_sales_incremental' AND status='success'"),
]


def build_query_context(slc, extra_filters=None):
    """QueryContext из params чарта — серверный аналог buildQuery фронта.

    REST API 4.1 не разворачивает form_data, а Slice.query_context
    заполняется только при сохранении чарта из UI. Наш набор чартов
    однороден (table / line / bar), поэтому конвертация простая:
    метрики-имена → SQL-adhoc по сохранённым метрикам датасета,
    HAVING-фильтры → extras.having, x_axis → groupby.
    """
    import json

    from superset.common.query_context_factory import QueryContextFactory
    from superset.daos.datasource import DatasourceDAO
    from superset.utils.core import DatasourceType

    params = json.loads(slc.params)
    ds_id = int(str(params["datasource"]).split("__")[0])
    ds = DatasourceDAO().get_datasource(DatasourceType("table"), ds_id)
    if ds is None:
        raise RuntimeError(f"датасет {ds_id} не найден")

    saved = {m.metric_name: m for m in ds.metrics}

    def expand(m):
        if isinstance(m, str):
            mm = saved.get(m)
            if mm is None:
                raise RuntimeError(f"метрика {m!r} отсутствует в датасете")
            return {
                "expressionType": "SQL",
                "sqlExpression": mm.expression,
                "label": mm.verbose_name or m,
            }
        return m

    metrics = [expand(m) for m in params.get("metrics", [])]
    groupby = [c for c in params.get("groupby", [])]
    x_axis = params.get("x_axis")
    temporal = bool(params.get("time_grain_sqla"))  # временная ось vs категориальная
    if x_axis and x_axis not in groupby:
        groupby = [x_axis] + groupby

    where_filters, where_sql, having_sql = [], [], []
    for f in params.get("adhoc_filters", []):
        if f.get("expressionType") == "SQL":
            expr = f["sqlExpression"]
            (having_sql if f.get("clause") == "HAVING" else where_sql).append(f"({expr})")
        elif f.get("clause") == "HAVING" or f.get("aggregate"):
            having_sql.append(f'({f["aggregate"]}({f["subject"]}) {f["operator"]} {f["value"]})')
        else:
            where_filters.append({"col": f["subject"], "op": f["operator"], "val": f["value"]})
    # extra_filters — эмуляция применения native-фильтров дашборда
    # (значения конвертируются в тот же вид, что шлёт фронтенд)
    if extra_filters is None and ds.table_name in {"purchase_daily", "pharmacy_sales_daily"}:
        extra_filters = [{"col": "currency", "op": "==", "val": "RUB"}]
    for f in extra_filters or []:
        if f.get("col") == "__time_range__":
            where_filters.append(
                {"col": "__timestamp", "op": "TEMPORAL_RANGE", "val": f["val"]}
            )
        else:
            where_filters.append({"col": f["col"], "op": f["op"], "val": f["val"]})

    sort_metric = params.get("timeseries_limit_metric")
    orderby = ([[expand(sort_metric), not params.get("order_desc", True)]] if sort_metric
               else [[metrics[0], False]] if params.get("sort_by_metric") and metrics else [])
    query = {
        # granularity = временная колонка датасета: фильтр «Период» попадает
        # в WHERE именно через неё. В GROUP BY время добавляется только при
        # is_timeseries, поэтому категориальные оси не обрастают днём.
        "granularity": ds.main_dttm_col,
        "groupby": groupby,
        "metrics": metrics,
        "filters": where_filters,
        "extras": {
            "time_grain_sqla": params.get("time_grain_sqla"),
            "where": " AND ".join(where_sql),
            "having": " AND ".join(having_sql),
        },
        "row_limit": params.get("row_limit", 10000),
        "orderby": orderby,
        "is_timeseries": temporal,
    }
    return QueryContextFactory().create(
        datasource={"id": ds_id, "type": "table"},
        queries=[query],
        form_data={"slice_id": slc.id},
        force=True,
    )


def main() -> int:
    from superset.app import create_app

    app = create_app()
    failures = []
    with app.app_context(), app.test_request_context("/"):
        # импорты superset-моделей требуют контекста приложения — после create_app
        import json

        from flask import g

        from superset import db, security_manager
        from superset.commands.chart.data.get_data_command import ChartDataCommand
        from superset.models.dashboard import Dashboard
        from superset.models.slice import Slice

        g.user = security_manager.find_user("admin")

        charts = {s.slice_name: s for s in
                  db.session.query(Slice).filter(Slice.slice_name.in_(CHARTS)).all()}
        payloads = {}
        for name in CHARTS:
            slc = charts.get(name)
            if slc is None:
                failures.append(f"{name}: чарт не найден")
                continue
            try:
                ctx = build_query_context(slc)
                cmd = ChartDataCommand(ctx)
                cmd.validate()
                payload = cmd.run()
            except Exception as ex:  # noqa: BLE001 — любая ошибка = FAIL чарта
                failures.append(f"{name}: {ex}")
                print(f"FAIL {name}: {ex}")
                traceback.print_exc(file=sys.stderr)
                continue
            payloads[name] = payload
            queries = payload["queries"]
            q0 = queries[0]
            rows = q0.get("data") or []
            first = rows[0] if rows else {}
            sample = {k: first[k] for k in list(first)[:3]}
            statuses = {q["status"] for q in queries}
            print(f'{statuses} {name}: rows={len(rows)} {sample}')
            for q in queries:
                if q.get("error"):
                    failures.append(f'{name}: {q["error"]}')

        # дашборды: привязка чартов и native-фильтры
        for title in DASHBOARDS:
            dash = db.session.query(Dashboard).filter_by(dashboard_title=title).one_or_none()
            if dash is None:
                failures.append(f"дашборд «{title}» не найден")
                continue
            meta = json.loads(dash.json_metadata) if dash.json_metadata else {}
            filters = meta.get("native_filter_configuration", [])
            print(f'дашборд «{title}»: чартов {len(dash.slices)}, '
                  f'фильтров {len(filters)}: {[f.get("name") for f in filters]}')
            if not dash.slices:
                failures.append(f"дашборд «{title}»: не привязаны чарты")
            if not filters:
                failures.append(f"дашборд «{title}»: нет native-фильтров")

        # применение фильтров дашборда (валюта + период, AND): тот же вид
        # form data, что генерируют native-фильтры; период «включая обе
        # даты» = полуоткрытый интервал до полуночи дня после последней
        import trino

        conn = trino.dbapi.connect(
            host=TRINO["host"], port=TRINO["port"], user=TRINO["user"],
            catalog=TRINO["catalog"],
        )
        cur = conn.cursor()
        print("фильтры (валюта + период):")
        filtered = [
            ("Закупки — итоги", "Стоимость закупок",
             [{"col": "currency", "op": "==", "val": "RUB"},
              {"col": "__time_range__", "val": "2025-02-15 : 2025-02-16"}],
             "SELECT SUM(purchase_amount) FROM iceberg.datamart.purchase_daily "
             "WHERE currency='RUB' AND purchase_date >= DATE '2025-02-15' "
             "AND purchase_date < DATE '2025-02-16'"),
            ("Продажи — итоги", "Продажи",
             [{"col": "currency", "op": "==", "val": "RUB"},
              {"col": "__time_range__", "val": "2026-09-01 : 2026-09-02"}],
             "SELECT SUM(gross_sales_amount) FROM iceberg.datamart.pharmacy_sales_daily "
             "WHERE currency='RUB' AND sales_date >= DATE '2026-09-01' "
             "AND sales_date < DATE '2026-09-02'"),
        ]
        for chart_name, label, extra, sql in filtered:
            slc = charts[chart_name]
            ctx = build_query_context(slc, extra_filters=extra)
            cmd = ChartDataCommand(ctx)
            cmd.validate()
            block = cmd.run()["queries"][0]
            rows = block.get("data") or []
            got = rows[0].get(label) if rows else None
            cur.execute(sql)
            expected = cur.fetchone()[0]
            try:
                g_, e_ = Decimal(str(got)), Decimal(str(expected))
                ok = abs(g_ - e_) <= TOL
            except (InvalidOperation, TypeError):
                ok = str(got) == str(expected)
            print(f'{"OK  " if ok else "FAIL"} {chart_name} · {label} '
                  f'{[f.get("col", "период") for f in extra]}: '
                  f'superset={got!r} trino={expected!r}')
            if not ok:
                failures.append(f"{chart_name} · {label} c фильтром: {got!r} != {expected!r}")

        # сверка итогов с прямыми запросами Trino
        print("сверка с Trino:")
        cache = {}
        for chart_name, label, sql in CHECKS:
            block = payloads.get(chart_name, {}).get("queries", [{}])[0]
            rows = block.get("data") or []
            got = rows[0].get(label) if rows else None
            if sql not in cache:
                cur.execute(sql)
                cache[sql] = cur.fetchone()[0]
            expected = cache[sql]
            try:
                g_, e_ = Decimal(str(got)), Decimal(str(expected))
                ok = abs(g_ - e_) <= TOL
            except (InvalidOperation, TypeError):
                ok = str(got) == str(expected)
            print(f'{"OK  " if ok else "FAIL"} {chart_name} · {label}: '
                  f'superset={got!r} trino={expected!r}')
            if not ok:
                failures.append(f"{chart_name} · {label}: {got!r} != {expected!r}")

        # Check the actual top-N membership and ordering against independent
        # SQL, using the same default currency and excluding untimed routes.
        route_sql = (
            "SELECT concat(dc_bk, ' → ', pharmacy_bk) FROM iceberg.datamart.delivery_daily "
            "GROUP BY dc_bk, pharmacy_bk HAVING SUM(timed_movement_count)>0 "
            "ORDER BY SUM(delivery_minutes_sum)/SUM(timed_movement_count) DESC, dc_bk, pharmacy_bk LIMIT 5"
        )
        top_checks = [
            ("Закупки — топ-5 товаров по стоимости", "sku_label", "SKU и название",
             "SELECT concat(sku, ' — ', sku_name) FROM iceberg.datamart.purchase_daily "
             "WHERE currency='RUB' GROUP BY sku, sku_name ORDER BY SUM(purchase_amount) DESC, sku LIMIT 5"),
            ("Закупки — топ-5 поставщиков по стоимости", "supplier_label", "Поставщик",
             "SELECT concat(supplier_bk, ' — ', supplier_name) FROM iceberg.datamart.purchase_daily "
             "WHERE currency='RUB' GROUP BY supplier_bk, supplier_name "
             "ORDER BY SUM(purchase_amount) DESC, supplier_bk LIMIT 5"),
            ("Доставка — топ-5 медленных направлений", "route", "Направление РЦ → аптека", route_sql),
            ("Доставка — измеренные движения по направлениям", "route", "Направление РЦ → аптека", route_sql),
            ("Продажи — топ-10 аптек по нетто-продажам", "pharmacy_label", "Аптека",
             "SELECT concat(pharmacy_bk, ' — ', pharmacy_name) FROM iceberg.datamart.pharmacy_sales_daily "
             "WHERE currency='RUB' GROUP BY pharmacy_bk, pharmacy_name "
             "ORDER BY SUM(net_sales_amount) DESC, pharmacy_bk LIMIT 10"),
        ]
        for name, col, label, sql in top_checks:
            rows = payloads.get(name, {}).get("queries", [{}])[0].get("data") or []
            actual = [r.get(col, r.get(label)) for r in rows]
            cur.execute(sql)
            expected = [r[0] for r in cur.fetchall()]
            if actual != expected:
                failures.append(f"{name}: top-N/order {actual!r} != {expected!r}")
            else:
                print(f"OK {name}: top-N, rank and tie ordering")
        conn.close()

    if failures:
        print(f"\nИТОГ: {len(failures)} проблем")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("\nИТОГ: все чарты исполняются, итоги совпали с Trino, дашборды настроены")
    return 0


if __name__ == "__main__":
    sys.exit(main())
