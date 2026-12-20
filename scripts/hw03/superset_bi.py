#!/usr/bin/env python3
"""Загрузка BI-отчётов ДЗ-3 (задача 5) в Superset через REST API.

Запуск из tools-контейнера (веб-порт Superset недоступен с хоста WSL):

    docker compose run --rm -T --no-deps tools \
        python scripts/hw03/superset_bi.py          # создать/обновить отчёты

Проверка созданного (исполнение чартов + сверка итогов с Trino) — отдельный
скрипт superset_bi_verify.py, он запускается в контейнере superset: REST API
4.1 не разворачивает form_data сохранённого чарта на сервере.

Идемпотентен: database/dataset/chart/dashboard ищутся по именам и обновляются.
Читает только физические таблицы iceberg.datamart.* и журнал публикаций
ctl.dm_refresh_log (ADR-012 п. 7); contract_dm в BI не используется.

Три дашборда по README ДЗ-3 (закупки / доставка / продажи и возвраты):
- фильтры — native-фильтры Superset, применяются ко всем чартам отчёта,
  включая таблицу итогов; валюта — ровно одна, по умолчанию RUB;
- бизнес-дата последнего успешного обновления — таблица над ctl.dm_refresh_log
  (dag_id + status='success'), исключена из области действия фильтра «Период»;
- средние и доли — отношением сумм (SQL-метрики SUM/NULLIF-SUM), NULL
  при нулевом знаменателе не заменяется нулём.
"""
import itertools
import json
import os
import sys
import uuid

import requests

SUPERSET_URL = os.environ.get("SUPERSET_URL", "http://superset:8088")
SUPERSET_USERNAME = os.environ.get("SUPERSET_USERNAME", "admin")
SUPERSET_PASSWORD = os.environ.get("SUPERSET_PASSWORD", "admin")
# REST API Superset 4.1 не отдаёт uuid датасетов, а native-фильтры адресуются
# именно по datasetUuid — читаем их из metadata-БД (psycopg2 есть в tools).
SUPERSET_META_DB = os.environ.get(
    "SUPERSET_META_DB", "postgresql://superset:superset@superset-db:5432/superset"
)

DB_NAME = "Trino Iceberg"
DB_URI = "trino://admin@trino:8080/iceberg"

TRINO = {
    "host": os.environ.get("TRINO_HOST", "trino"),
    "port": int(os.environ.get("TRINO_PORT", "8080")),
    "user": os.environ.get("TRINO_USER", "admin"),
    "catalog": os.environ.get("TRINO_CATALOG", "iceberg"),
}


def log(message):
    print(f"superset_bi: {message}", file=sys.stderr, flush=True)


# --------------------------------------------------------------------------
# REST-клиент Superset (login + CSRF, JSON)
# --------------------------------------------------------------------------

class Superset:
    def __init__(self):
        self.base = SUPERSET_URL.rstrip("/")
        self.http = requests.Session()
        r = self.http.post(
            f"{self.base}/api/v1/security/login",
            json={
                "username": SUPERSET_USERNAME,
                "password": SUPERSET_PASSWORD,
                "provider": "db",
                "refresh": True,
            },
            timeout=60,
        )
        self._check(r, "login")
        self.token = r.json()["access_token"]
        # Superset 4.1: маршрут /api/v1/security/csrf_token/ (в 1.x был с
        # подчёркиванием); Bearer-JWT сам по себе CSRF не отменяет.
        self.csrf = None
        r = self.http.get(
            f"{self.base}/api/v1/security/csrf_token/", headers=self._headers(), timeout=60
        )
        if r.ok:
            self.csrf = r.json().get("result")

    def _headers(self, write=False):
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }
        if write and self.csrf:
            headers["X-CSRFToken"] = self.csrf
        return headers

    @staticmethod
    def _check(r, what):
        if not r.ok:
            raise RuntimeError(f"Superset API {what}: HTTP {r.status_code}: {r.text[:500]}")

    def get(self, path):
        r = self.http.get(f"{self.base}{path}", headers=self._headers(), timeout=120)
        self._check(r, f"GET {path}")
        return r.json()

    def post(self, path, payload):
        r = self.http.post(
            f"{self.base}{path}", headers=self._headers(write=True), json=payload, timeout=120
        )
        self._check(r, f"POST {path}")
        return r.json()

    def patch(self, path, payload):
        r = self.http.patch(
            f"{self.base}{path}", headers=self._headers(write=True), json=payload, timeout=120
        )
        self._check(r, f"PATCH {path}")
        return r.json()

    def put(self, path, payload):
        r = self.http.put(
            f"{self.base}{path}", headers=self._headers(write=True), json=payload, timeout=120
        )
        self._check(r, f"PUT {path}")
        return r.json()


def find_all(sp, resource, field, value):
    data = sp.get(f"/api/v1/{resource}/?q=(page_size:1000)")
    return [item for item in data["result"] if item.get(field) == value]


def dataset_uuids():
    """id → uuid физических датасетов из metadata-БД Superset."""
    import psycopg2

    conn = psycopg2.connect(SUPERSET_META_DB)
    try:
        with conn.cursor() as cur:
            cur.execute("select id, uuid from tables")
            return {row[0]: str(row[1]) for row in cur.fetchall()}
    finally:
        conn.close()


# --------------------------------------------------------------------------
# Датасеты: физические таблицы витрин + журнал публикаций
# --------------------------------------------------------------------------

def metric(name, label, expr, fmt=None):
    return {
        "metric_name": name,
        "verbose_name": label,
        "expression": expr,
        "d3format": fmt,
        "metric_type": None,
    }


def calc_column(name, label, expr, type_="VARCHAR"):
    return {
        "column_name": name,
        "verbose_name": label,
        "type": type_,
        "expression": expr,
        "is_dttm": False,
        "groupby": True,
        "filterable": True,
    }


DATASETS = {
    "purchases": {
        "schema": "datamart",
        "table": "purchase_daily",
        "main_dttm": "purchase_date",  # цель фильтра «Период» отчёта
        "calc": [
            calc_column(
                "sku_label",
                "SKU и название",
                "concat(CAST(sku AS varchar), ' — ', sku_name)",
            ),
            calc_column("supplier_label", "Поставщик",
                        "concat(supplier_bk, ' — ', supplier_name)"),
            calc_column("dc_label", "РЦ", "concat(dc_bk, ' — ', dc_name)"),
        ],
        "metrics": [
            metric("sum_amount", "Стоимость закупок", "SUM(purchase_amount)", ",.2f"),
            metric("sum_qty", "Упаковки", "SUM(purchase_qty)", ",.2f"),
            metric(
                "avg_price",
                "Средняя цена (Σстоимость/Σупаковки)",
                "SUM(purchase_amount) / NULLIF(SUM(purchase_qty), 0)",
                ",.4f",
            ),
        ],
    },
    "delivery": {
        "schema": "datamart",
        "table": "delivery_daily",
        "main_dttm": "delivery_date",
        "calc": [
            calc_column(
                "route",
                "Направление РЦ → аптека",
                "concat(CAST(dc_bk AS varchar), ' → ', CAST(pharmacy_bk AS varchar))",
            ),
        ],
        "metrics": [
            metric("sum_moves", "Перемещения", "SUM(movement_count)", ",.0f"),
            metric("sum_qty", "Упаковки", "SUM(delivered_qty)", ",.2f"),
            metric("sum_timed", "Измеренные движения", "SUM(timed_movement_count)", ",.0f"),
            metric(
                "avg_hours",
                "Среднее время доставки, ч",
                "SUM(delivery_minutes_sum) / NULLIF(SUM(timed_movement_count), 0) / 60.0",
                ",.1f",
            ),
            metric(
                "late_pct",
                "Нарушения SLA, %",
                "100.0000000000 * SUM(late_movement_count) / NULLIF(SUM(timed_movement_count), 0)",
                ",.2f",
            ),
        ],
    },
    "sales": {
        "schema": "datamart",
        "table": "pharmacy_sales_daily",
        "main_dttm": "sales_date",
        "calc": [calc_column("pharmacy_label", "Аптека",
                             "concat(pharmacy_bk, ' — ', pharmacy_name)")],
        "metrics": [
            metric("sum_gross", "Продажи", "SUM(gross_sales_amount)", ",.2f"),
            metric("sum_refund", "Возвраты", "SUM(refund_amount)", ",.2f"),
            metric("sum_net", "Нетто-продажи", "SUM(net_sales_amount)", ",.2f"),
            metric("sum_receipts", "Чеки продажи", "SUM(sale_receipt_count)", ",.0f"),
            metric(
                "avg_receipt",
                "Средний чек",
                "SUM(gross_sales_amount) / NULLIF(SUM(sale_receipt_count), 0)",
                ",.2f",
            ),
            metric("rx_net", "Нетто Rx", "SUM(rx_net_sales_amount)", ",.2f"),
            metric(
                "other_net",
                "Нетто остальные",
                "SUM(net_sales_amount) - SUM(rx_net_sales_amount)",
                ",.2f",
            ),
        ],
    },
    # Журнал публикаций: main_dttm сознательно НЕ назначаем, а таблицу
    # «Обновление витрины» исключаем из фильтра «Период» — бизнес-дата
    # последнего успешного обновления не должна зависеть от фильтров отчёта.
    "refresh": {
        "schema": "ctl",
        "table": "dm_refresh_log",
        "calc": [],
        "metrics": [],
    },
}


def ensure_database(sp):
    found = find_all(sp, "database", "database_name", DB_NAME)
    if found:
        return found[0]["id"]
    r = sp.post(
        "/api/v1/database/",
        {"database_name": DB_NAME, "sqlalchemy_uri": DB_URI, "expose_in_sqllab": True},
    )
    log(f"database {DB_NAME}: создан id={r['id']}")
    return r["id"]


# Поля DatasetColumnsPutSchema: read-only ключи ответа GET (changed_on и пр.)
# при PUT отклоняются — прогоняем колонки через белый список.
COLUMN_FIELDS = (
    "id", "column_name", "type", "advanced_data_type", "verbose_name", "description",
    "expression", "extra", "filterable", "groupby", "is_active", "is_dttm",
    "python_date_format", "uuid",
)


def ensure_dataset(sp, db_id, spec):
    found = [
        d
        for d in find_all(sp, "dataset", "table_name", spec["table"])
        if d.get("schema") == spec["schema"]
    ]
    if not found:
        sp.post(
            "/api/v1/dataset/",
            {"database": db_id, "schema": spec["schema"], "table_name": spec["table"]},
        )
        found = [
            d
            for d in find_all(sp, "dataset", "table_name", spec["table"])
            if d.get("schema") == spec["schema"]
        ]
        log(f"dataset {spec['schema']}.{spec['table']}: создан id={found[0]['id']}")
    pk = found[0]["id"]
    sp.put(f"/api/v1/dataset/{pk}/refresh", {})  # синхронизация колонок из Trino
    detail = sp.get(f"/api/v1/dataset/{pk}")["result"]

    columns = [
        {k: c[k] for k in COLUMN_FIELDS if k in c and c[k] is not None}
        for c in detail["columns"]
    ]
    known = {c["column_name"]: c for c in columns}
    for calc in spec["calc"]:
        if calc["column_name"] in known:
            known[calc["column_name"]].update(calc)
        else:
            columns.append(dict(calc))

    # PUT затирает метрики целиком, но требует id существующих (иначе 422
    # «already exist») — переносим id/uuid одноимённых из текущего состояния
    existing = {m["metric_name"]: m for m in detail.get("metrics", [])}
    metrics = []
    for m in spec["metrics"]:
        item = dict(m)
        old = existing.get(m["metric_name"])
        if old:
            for key in ("id", "uuid"):
                if old.get(key) is not None:
                    item[key] = old[key]
        metrics.append(item)
    payload = {"columns": columns, "metrics": metrics}
    dttm = spec.get("main_dttm")
    if dttm:
        payload["main_dttm_col"] = dttm
    sp.put(f"/api/v1/dataset/{pk}", payload)

    detail = sp.get(f"/api/v1/dataset/{pk}")["result"]
    return {
        "id": pk,
        "uuid": dataset_uuids().get(pk),
        "main_dttm": dttm,
        "coltypes": {c["column_name"]: c.get("type") for c in detail["columns"]},
    }


# --------------------------------------------------------------------------
# Построители параметров чартов (form_data Superset 4.1)
# --------------------------------------------------------------------------

def agg_sum(ds, col, label, fmt=None):
    m = {
        "expressionType": "SIMPLE",
        "column": {"column_name": col, "type": ds["coltypes"].get(col)},
        "aggregate": "SUM",
        "label": label,
    }
    if fmt:
        m["d3format"] = fmt
    return m


def sql_metric(expr, label, fmt=None):
    m = {"expressionType": "SQL", "sqlExpression": expr, "label": label}
    if fmt:
        m["d3format"] = fmt
    return m


def where_eq(col, value):
    return {
        "expressionType": "SIMPLE",
        "subject": col,
        "operator": "==",
        "operatorId": "EQUALS",
        "clause": "WHERE",
        "comparator": value,
        "value": value,
    }


def having_sum_gt(col, value=0):
    # SIMPLE-фильтр с агрегатой попадает в HAVING (движения без известной
    # отгрузки не входят в топ по среднему времени — README ДЗ-3, отчёт 2)
    return {
        "expressionType": "SQL",
        "clause": "HAVING",
        "sqlExpression": f"SUM({col}) > {int(value)}",
    }


def _base(ds, viz, metrics, groupby, filters, row_limit):
    return {
        "datasource": f'{ds["id"]}__table',
        "viz_type": viz,
        # Тайм-колонка чарта: без granularity native-фильтр «Период» не
        # материализуется в WHERE (Superset молча пропускает time_range,
        # если чарту не указана колонка времени). Для не-таймсерисных чартов
        # granularity только даёт колонку для предиката диапазона и не
        # добавляет GROUP BY; датасет журнала main_dttm не назначает —
        # «Обновление витрины» и так исключена из фильтра «Период».
        "granularity": ds.get("main_dttm"),
        "metrics": list(metrics),
        "groupby": list(groupby),
        "adhoc_filters": list(filters),
        "row_limit": row_limit,
        "color_scheme": "supersetColors",
        "annotation_layers": [],
        "time_range": "No filter",
    }


def table_params(ds, metrics, groupby=(), filters=(), row_limit=10000):
    p = _base(ds, "table", metrics, groupby, filters, row_limit)
    p.update(
        {
            "query_mode": "aggregate",
            "all_columns": [],
            "percent_metrics": [],
            "order_desc": True,
            "server_pagination": False,
            "server_page_length": 25,
            "page_length": "25",
            "order_by_cols": [],
        }
    )
    return p


def _timeseries(ds, viz, metrics, groupby, x_axis, grain, filters, row_limit):
    p = _base(ds, viz, metrics, groupby, filters, row_limit)
    p["x_axis"] = x_axis
    if grain:
        p["time_grain_sqla"] = grain
    p.update(
        {
            "truncate_metric": True,
            "rich_tooltip": True,
            "tooltipTimeFormat": "%d %b %Y",
            "y_axis_bounds": [None, None],
            "y_axis_format": ",.2f",
            "zoomable": False,
        }
    )
    return p


def line_params(
    ds,
    metrics,
    x_axis,
    grain=None,
    groupby=(),
    filters=(),
    row_limit=10000,
    y_title="",
    x_title="",
    legend=None,
    markers=True,
    y_fmt=",.2f",
):
    p = _timeseries(ds, "echarts_timeseries_line", metrics, groupby, x_axis, grain, filters, row_limit)
    p.update(
        {
            "show_value": False,
            "show_legend": bool(groupby or len(metrics) > 1) if legend is None else legend,
            "show_markers": markers,
            "marker_size": 6,
            "y_axis_title": y_title,
            "x_axis_title": x_title,
            "y_axis_format": y_fmt,
        }
    )
    return p


def bar_params(
    ds,
    metrics,
    x_axis,
    grain=None,
    groupby=(),
    filters=(),
    row_limit=10000,
    orientation="vertical",
    stack=None,
    sort_by_metric=False,
    y_title="",
    x_title="",
    legend=None,
    show_value=False,
    y_fmt=",.2f",
):
    p = _timeseries(ds, "echarts_timeseries_bar", metrics, groupby, x_axis, grain, filters, row_limit)
    p.update(
        {
            "orientation": orientation,
            "stack": stack,
            "sort_by_metric": sort_by_metric,
            "show_value": show_value,
            "show_legend": bool(groupby or len(metrics) > 1) if legend is None else legend,
            "y_axis_title": y_title,
            "x_axis_title": x_title,
            "y_axis_format": y_fmt,
        }
    )
    return p


def refresh_chart_params(ds, dag_id):
    # Таблица итогов одной строкой над журналом публикаций ctl.dm_refresh_log
    metrics = [
        sql_metric("max_by(business_date, updated_at)", "Бизнес-дата обновления"),
        sql_metric("max_by(strategy, updated_at)", "Стратегия"),
        sql_metric("max_by(rows_written, updated_at)", "Строк записано", ",.0f"),
        sql_metric("MAX(updated_at)", "Время чекпоинта"),
    ]
    filters = [where_eq("dag_id", dag_id), where_eq("status", "success")]
    return table_params(ds, metrics, filters=filters)


# --------------------------------------------------------------------------
# Спецификация чартов и дашбордов
# --------------------------------------------------------------------------

DAGS = {"purchases": "dm_purchase_full", "delivery": "dm_delivery_partition",
        "sales": "dm_pharmacy_sales_incremental"}

MD_PURCHASES = (
    "**Закупки (витрина ДЗ-3).** Единицы: суммы — в валюте фильтра **«Валюта»** "
    "(выбирается ровно одна, по умолчанию RUB); количество — упаковки; "
    "средняя цена = Σстоимость / Σупаковок. Период — фильтр **«Период»** по "
    "purchase_date (дате заказа), верхняя граница исключается; для включения последнего дня укажите следующий день; без выбора — "
    "вся история витрины. Фильтры объединяются по AND и применяются ко всем "
    "чартам отчёта, включая таблицу итогов. Доля категории считается от "
    "стоимости всех отфильтрованных закупок; средние — отношением сумм.\n\n"
    "Бизнес-дата последнего успешного обновления витрины — в таблице "
    "**«Обновление витрины»** (журнал публикаций ctl.dm_refresh_log).\n\n"
    "Источник — Iceberg-таблица iceberg.datamart.purchase_daily, наполняется "
    "DAG-ом dm_purchase_full (полный пересчёт); contract_dm отчётом не используется."
)

MD_DELIVERY = (
    "**Доставка из РЦ в аптеки (витрина ДЗ-3).** Единицы: количество — "
    "перемещения и упаковки; время — часы, среднее = Σминут / Σизмеренных "
    "перемещений / 60; SLA — строго больше 48 часов, нарушения = "
    "100 × Σlate / Σtimed. Движения без известной отгрузки входят в объём, "
    "но не в длительности и SLA; при отсутствии измерений среднее и доля не "
    "определены и не заменяются нулём. Направления без измерений не входят "
    "в топ по среднему времени.\n\n"
    "Период — фильтр **«Период»** по delivery_date (дате приёмки), использует "
    "интервал [начало, следующий день после последнего). Фильтры объединяются по AND и применяются ко всем "
    "чартам отчёта. Бизнес-дата последнего успешного обновления — в таблице "
    "**«Обновление витрины»** (ctl.dm_refresh_log).\n\n"
    "Источник — Iceberg-таблица iceberg.datamart.delivery_daily, наполняется "
    "DAG-ом dm_delivery_partition (замена дневных партиций); contract_dm не используется."
)

MD_SALES = (
    "**Продажи и возвраты (витрина ДЗ-3).** Единицы: суммы — в валюте фильтра "
    "**«Валюта»** (ровно одна, по умолчанию RUB); возвраты — положительные "
    "суммы, нетто = продажи − возвраты; средний чек = Σпродажи / Σчеки "
    "продажи. Доля возвратов может превышать 100 %: возвраты могут относиться "
    "к продажам другого периода. «Остальные» = нетто − Rx-нетто; нетто может "
    "быть отрицательным, поэтому круговая диаграмма для этой разбивки не "
    "используется.\n\n"
    "Период — фильтр **«Период»** по sales_date (дате документа), использует "
    "интервал [начало, следующий день после последнего). Фильтры объединяются по AND и применяются ко всем "
    "чартам отчёта. Бизнес-дата последнего успешного обновления — в таблице "
    "**«Обновление витрины»** (ctl.dm_refresh_log).\n\n"
    "Источник — Iceberg-таблица iceberg.datamart.pharmacy_sales_daily, "
    "наполняется DAG-ом dm_pharmacy_sales_incremental (delete/insert по "
    "затронутым ключам); contract_dm не используется."
)


def build_chart_specs(ds):
    """Возвращает список (key, dataset_key, slice_name, params)."""

    def saved(name):
        return name  # ссылка на сохранённую метрику датасета по имени

    charts = []

    def add(key, ds_key, name, params):
        charts.append({"key": key, "ds": ds_key, "name": name, "params": params})

    # ---------------- Отчёт 1: закупки ----------------
    add("p_refresh", "refresh", "Закупки — обновление витрины",
        refresh_chart_params(ds["refresh"], DAGS["purchases"]))
    add("p_totals", "purchases", "Закупки — итоги",
        table_params(ds["purchases"], ["sum_amount", "sum_qty", "avg_price"]))
    add("p_line", "purchases", "Закупки — динамика по месяцам",
        line_params(ds["purchases"], ["sum_amount"], "purchase_date", "P1M",
                    y_title="Стоимость закупок", x_title="Месяц заказа", legend=False))
    add("p_top_sku", "purchases", "Закупки — топ-5 товаров по стоимости",
        bar_params(ds["purchases"], ["sum_amount"], "sku_label",
                   orientation="horizontal", sort_by_metric=True, row_limit=5,
                   show_value=True, y_title="Стоимость закупок"))
    add("p_cat_share", "purchases", "Закупки — структура по категориям",
        bar_params(ds["purchases"],
                   [sql_metric(
                       "100.0 * SUM(purchase_amount) / NULLIF(SUM(SUM(purchase_amount)) OVER (), 0)",
                       "Доля в стоимости закупок, %", ",.2f")],
                   "category", show_value=True,
                   y_title="Доля в стоимости закупок, %", x_title="Категория"))
    add("p_top_supplier", "purchases", "Закупки — топ-5 поставщиков по стоимости",
        bar_params(ds["purchases"], ["sum_amount"], "supplier_label",
                   orientation="horizontal", sort_by_metric=True, row_limit=5,
                   show_value=True, y_title="Стоимость закупок"))
    add("p_detail", "purchases", "Закупки — детализация SKU × поставщик",
        table_params(ds["purchases"], ["sum_qty", "sum_amount", "avg_price"],
                     groupby=["sku_label", "supplier_label"]))

    # ---------------- Отчёт 2: доставка ----------------
    add("d_refresh", "refresh", "Доставка — обновление витрины",
        refresh_chart_params(ds["refresh"], DAGS["delivery"]))
    add("d_totals", "delivery", "Доставка — итоги",
        table_params(ds["delivery"], ["sum_moves", "sum_qty", "avg_hours", "late_pct"]))
    add("d_load", "delivery", "Доставка — нагрузка РЦ по дням",
        bar_params(ds["delivery"], ["sum_moves"], "delivery_date", "P1D",
                   groupby=["dc_bk"], stack="Stack",
                   y_title="Число перемещений", x_title="Дата приёмки"))
    add("d_avg_time", "delivery", "Доставка — среднее время по РЦ",
        # Superset 4.1 (этот билд): линейный viz с dimension-сериями и
        # null-пропусками в wide-формате молча рисует пустой плот (легенда
        # и оси есть). Категорийный bar по dc_bk — проверенно работающая
        # форма (как у p_cat_share/d_sla); динамика по датам остаётся в
        # «нагрузке РЦ по дням».
        bar_params(ds["delivery"], ["avg_hours"], "dc_bk", show_value=True,
                   y_title="Среднее время доставки, ч", x_title="РЦ",
                   y_fmt=",.1f"))
    add("d_sla", "delivery", "Доставка — нарушения SLA по РЦ",
        bar_params(ds["delivery"], ["late_pct"], "dc_bk", show_value=True,
                   y_title="Доля доставок дольше 48 ч, %", x_title="РЦ"))
    add("d_top_routes", "delivery", "Доставка — топ-5 медленных направлений",
        bar_params(ds["delivery"], ["avg_hours"], "route",
                   orientation="horizontal", sort_by_metric=True, row_limit=5,
                   filters=[having_sum_gt("timed_movement_count")],
                   show_value=True, y_title="Среднее время, ч"))
    # соседняя таблица: число измеренных движений для тех же направлений топ-5
    add("d_measured", "delivery", "Доставка — измеренные движения по направлениям",
        table_params(ds["delivery"], ["avg_hours", "sum_timed"],
                     groupby=["route"],
                     filters=[having_sum_gt("timed_movement_count")], row_limit=5))
    add("d_completeness", "delivery", "Доставка — полнота измерения времени по РЦ",
        table_params(ds["delivery"],
                     ["sum_moves", "sum_timed",
                      sql_metric("SUM(movement_count) - SUM(timed_movement_count)",
                                 "Без известной отгрузки", ",.0f")],
                     groupby=["dc_bk"]))

    # ---------------- Отчёт 3: продажи и возвраты ----------------
    add("s_refresh", "refresh", "Продажи — обновление витрины",
        refresh_chart_params(ds["refresh"], DAGS["sales"]))
    add("s_totals", "sales", "Продажи — итоги",
        table_params(ds["sales"],
                     ["sum_gross", "sum_refund", "sum_net", "sum_receipts", "avg_receipt"]))
    add("s_line", "sales", "Продажи — динамика продаж и возвратов",
        line_params(ds["sales"], ["sum_gross", "sum_refund"], "sales_date", "P1D",
                    markers=False, y_title="Сумма", x_title="Дата документа"))
    add("s_top_pharm", "sales", "Продажи — топ-10 аптек по нетто-продажам",
        bar_params(ds["sales"], ["sum_net"], "pharmacy_label",
                   orientation="horizontal", sort_by_metric=True, row_limit=10,
                   show_value=True, y_title="Нетто-продажи"))
    add("s_refund_ratio", "sales", "Продажи — возвраты к продажам по аптекам",
        bar_params(ds["sales"],
                   [sql_metric(
                       "100.0 * SUM(refund_amount) / NULLIF(SUM(gross_sales_amount), 0)",
                       "Возвраты / продажи, %", ",.2f")],
                   "pharmacy_label", show_value=True,
                   y_title="Возвраты / продажи, %", x_title="Аптека"))
    add("s_rx", "sales", "Продажи — нетто-продажи Rx и остальные",
        bar_params(ds["sales"], ["rx_net", "other_net"], "sales_date", "P1D",
                   y_title="Нетто-продажи", x_title="Дата документа"))
    add("s_pharm_table", "sales", "Продажи — сравнение аптек",
        table_params(ds["sales"],
                     ["sum_gross", "sum_refund", "sum_net", "sum_receipts", "avg_receipt"],
                     groupby=["pharmacy_label"]))
    # Use the SQL sort metric, separate from the displayed metric.
    # Equal values are ranked by the underlying business key; the same
    # ordering drives the top routes and their measured-count table.
    ranked = {
        "p_top_sku": ("SUM(purchase_amount)", "MIN(sku)", "sum_amount"),
        "p_top_supplier": ("SUM(purchase_amount)", "MIN(supplier_bk)", "sum_amount"),
        "d_top_routes": ("SUM(delivery_minutes_sum) / NULLIF(SUM(timed_movement_count), 0)",
                         "MIN(dc_bk), MIN(pharmacy_bk)", "avg_hours"),
        "d_measured": ("SUM(delivery_minutes_sum) / NULLIF(SUM(timed_movement_count), 0)",
                       "MIN(dc_bk), MIN(pharmacy_bk)", "avg_hours"),
        "s_top_pharm": ("SUM(net_sales_amount)", "MIN(pharmacy_bk)", "sum_net"),
    }
    for chart in charts:
        if chart["key"] in ranked:
            value, key, metric_name = ranked[chart["key"]]
            chart["params"].update({
                "timeseries_limit_metric": sql_metric(
                    f"-ROW_NUMBER() OVER (ORDER BY {value} DESC, {key})", "Порядок Top-N"),
                "order_desc": True,
                "x_axis_sort_series": metric_name,
                "x_axis_sort_series_ascending": False,
            })
    return charts


DASHBOARDS = [
    {
        "title": "ДЗ-3 · Закупки",
        "md": MD_PURCHASES,
        "ds": "purchases",
        "refresh_chart": "p_refresh",
        "layout": [
            [("p_refresh", 6, 32), ("p_totals", 6, 32)],
            [("p_line", 6, 50), ("p_cat_share", 6, 50)],
            [("p_top_sku", 6, 50), ("p_top_supplier", 6, 50)],
            [("p_detail", 12, 65)],
        ],
        "filters": [
            ("time", "Период", "По purchase_date (дате заказа); верхняя граница исключается; для включения последнего дня укажите следующий день"),
            ("select", "Валюта", ("purchases", "currency"),
             {"multi": False, "default": ["RUB"], "default_label": "RUB"},
             "Ровно одна валюта; по умолчанию RUB"),
            ("select", "РЦ", ("purchases", "dc_label"), {}, ""),
            ("select", "Поставщик", ("purchases", "supplier_label"), {}, ""),
            ("select", "Категория", ("purchases", "category"), {}, ""),
            ("select", "SKU", ("purchases", "sku_label"), {}, ""),
        ],
    },
    {
        "title": "ДЗ-3 · Доставка из РЦ в аптеки",
        "md": MD_DELIVERY,
        "ds": "delivery",
        "refresh_chart": "d_refresh",
        "layout": [
            [("d_refresh", 6, 32), ("d_totals", 6, 32)],
            [("d_load", 6, 50), ("d_avg_time", 6, 50)],
            [("d_sla", 6, 50), ("d_top_routes", 6, 50)],
            [("d_measured", 12, 40)],
            [("d_completeness", 12, 50)],
        ],
        "filters": [
            ("time", "Период", "По delivery_date (дате приёмки); верхняя граница исключается; для включения последнего дня укажите следующий день"),
            ("select", "РЦ", ("delivery", "dc_bk"), {}, ""),
            ("select", "Аптека", ("delivery", "pharmacy_bk"), {}, ""),
        ],
    },
    {
        "title": "ДЗ-3 · Продажи и возвраты",
        "md": MD_SALES,
        "ds": "sales",
        "refresh_chart": "s_refresh",
        "layout": [
            [("s_refresh", 6, 32), ("s_totals", 6, 32)],
            [("s_line", 12, 50)],
            [("s_top_pharm", 6, 50), ("s_refund_ratio", 6, 50)],
            [("s_rx", 12, 50)],
            [("s_pharm_table", 12, 65)],
        ],
        "filters": [
            ("time", "Период", "По sales_date (дате документа); верхняя граница исключается; для включения последнего дня укажите следующий день"),
            ("select", "Валюта", ("sales", "currency"),
             {"multi": False, "default": ["RUB"], "default_label": "RUB"},
             "Ровно одна валюта; по умолчанию RUB"),
            ("select", "Регион", ("sales", "region"), {}, ""),
            ("select", "Город", ("sales", "city"), {}, ""),
            ("select", "Аптека", ("sales", "pharmacy_label"), {}, ""),
        ],
    },
]


# --------------------------------------------------------------------------
# Native-фильтры (Dashboard 4.1, json_metadata.native_filter_configuration)
# --------------------------------------------------------------------------

def _filter_id():
    return f"NATIVE_FILTER-{uuid.uuid4().hex[:12]}"


def native_filters(specs, datasets, excluded_chart_ids):
    filters = []
    for spec in specs:
        kind, title = spec[0], spec[1]
        if kind == "time":
            # «Период» — не применяется к таблице «Обновление витрины»:
            # бизнес-дата последнего обновления не зависит от фильтров отчёта
            entry = {
                "id": _filter_id(),
                "name": title,
                "description": spec[2],
                "filterType": "filter_time",
                "targets": [{}],
                "controlValues": {},
                "defaultDataMask": {"filterState": {"value": None}},
                "scope": {"rootPath": ["ROOT_ID"], "excluded": list(excluded_chart_ids)},
            }
        else:
            _, _, (ds_key, column), opts, desc = spec
            entry = {
                "id": _filter_id(),
                "name": title,
                "description": desc,
                # Superset 4.1: тип селекта — filter_select (select2 был до 4.x,
                # реестр плагинов его не знает → «Item with key "select2" is
                # not registered» в панели фильтров)
                "filterType": "filter_select",
                "targets": [
                    {"datasetId": datasets[ds_key]["id"], "column": {"name": column}}
                ],
                "defaultDataMask": {
                    "filterState": {
                        "value": opts.get("default"),
                        "label": opts.get("default_label"),
                    }
                },
                "controlValues": {
                    "multiSelect": opts.get("multi", True),
                    "defaultToFirstItem": False,
                    "searchAllOptions": True,
                    "enableEmptyFilter": not opts.get("multi", True),
                    "inverseSelection": False,
                },
                "scope": {"rootPath": ["ROOT_ID"], "excluded": list(excluded_chart_ids)},
            }
            if opts.get("default"):
                entry["defaultDataMask"]["extraFormData"] = {
                    "filters": [{"col": column, "op": "IN", "val": opts["default"]}]
                }
        entry["type"] = "NATIVE_FILTER"
        entry["cascadeParentIds"] = []
        filters.append(entry)
    return filters


def build_position(dash, charts):
    counter = itertools.count()
    pos = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        "GRID_ID": {"type": "GRID", "id": "GRID_ID", "children": []},
    }

    def add_row(children):
        row_id = f"ROW-{next(counter)}"
        # meta.background обязателен: меню строки дашборда читает
        # row.meta.background — без meta фронтенд падает
        # «Cannot read properties of undefined (reading 'background')»
        pos[row_id] = {
            "type": "ROW",
            "id": row_id,
            "children": children,
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        }
        pos["GRID_ID"]["children"].append(row_id)

    md_id = f"MARKDOWN-{next(counter)}"
    # Superset 4.1: содержимое markdown-ноды — meta.code (meta.text
    # молча игнорируется → рендерится дефолтная заглушка «Header 1/2/3»)
    pos[md_id] = {"type": "MARKDOWN", "id": md_id,
                  "meta": {"width": 12, "height": 30, "code": dash["md"]}}
    add_row([md_id])

    for row in dash["layout"]:
        children = []
        for key, width, height in row:
            chart = charts[key]
            node_id = f'CHART-{chart["id"]}'
            pos[node_id] = {
                "type": "CHART",
                "id": node_id,
                "children": [],
                "meta": {
                    "chartId": chart["id"],
                    "sliceName": chart["name"],
                    "width": width,
                    "height": height,
                },
            }
            children.append(node_id)
        add_row(children)
    return pos


# --------------------------------------------------------------------------
# apply
# --------------------------------------------------------------------------

def ensure_chart(sp, spec):
    found = find_all(sp, "chart", "slice_name", spec["name"])
    if found:
        # PUT-only ресурс (PATCH в 4.1 не поддержан): обновляем параметры.
        # viz_type — top-level поле чарта, отдельно от params: без него смена
        # типа чарта не применяется (params_bar под старым line-viz).
        sp.put(f'/api/v1/chart/{found[0]["id"]}', {
            "viz_type": spec["params"]["viz_type"],
            "params": json.dumps(spec["params"]),
        })
        return found[0]["id"]
    r = sp.post(
        "/api/v1/chart/",
        {
            "slice_name": spec["name"],
            "viz_type": spec["params"]["viz_type"],
            "datasource_id": spec["ds_id"],
            "datasource_type": "table",
            "params": json.dumps(spec["params"]),
        },
    )
    log(f'chart «{spec["name"]}»: создан id={r["id"]}')
    return r["id"]


def ensure_dashboard(sp, dash, datasets, charts):
    excluded = [charts[dash["refresh_chart"]]["id"]]
    # Superset 4.1: раскладка живёт в json_metadata["positions"] — именно там
    # set_dash_metadata находит CHART-ноды и привязывает срезы к дашборду
    # (top-level position_json сохраняется без привязки).
    meta = {
        "native_filter_configuration": native_filters(dash["filters"], datasets, excluded),
        "positions": build_position(dash, charts),
        "refresh_frequency": 0,
        "expanded_slices": {},
        "color_scheme": "supersetColors",
    }
    payload = {
        "dashboard_title": dash["title"],
        "json_metadata": json.dumps(meta, ensure_ascii=False),
        "published": True,
    }
    found = find_all(sp, "dashboard", "dashboard_title", dash["title"])
    if not found:
        sp.post("/api/v1/dashboard/", payload)
        log(f'dashboard «{dash["title"]}»: создан')
        found = find_all(sp, "dashboard", "dashboard_title", dash["title"])
    sp.put(f'/api/v1/dashboard/{found[0]["id"]}', payload)
    return found[0]["id"]


def apply():
    sp = Superset()
    log(f"подключён к {SUPERSET_URL}")
    db_id = ensure_database(sp)
    datasets = {}
    for key, spec in DATASETS.items():
        datasets[key] = ensure_dataset(sp, db_id, spec)
        log(f'dataset {spec["schema"]}.{spec["table"]}: id={datasets[key]["id"]}')

    specs = build_chart_specs(datasets)
    charts = {}
    for spec in specs:
        spec["ds_id"] = datasets[spec["ds"]]["id"]
        chart_id = ensure_chart(sp, spec)
        charts[spec["key"]] = {"id": chart_id, "name": spec["name"]}
    log(f"чарты: {len(charts)} шт. (созданы/обновлены)")

    for dash in DASHBOARDS:
        dash_id = ensure_dashboard(sp, dash, datasets, charts)
        rel = sp.get(f"/api/v1/dashboard/{dash_id}/charts")["result"]
        log(f'dashboard «{dash["title"]}»: id={dash_id}, чартов привязано: {len(rel)}')
    log("apply: готово; дашборды — http://localhost:8088 (admin/admin)")


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main():
    apply()


if __name__ == "__main__":
    main()
