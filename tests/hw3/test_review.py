"""Offline regressions against actual dbt SQL and the actual PyIceberg writer.

DuckDB executes rendered SQL after Trino->DuckDB transpilation; it is not
a Trino decimal-type/runtime validation. The overwrite test uses real
Iceberg Parquet files and a temporary local SQL catalog instead of HMS/S3.
"""
import sys
import tempfile
import unittest
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import duckdb
import jinja2
import sqlglot
from pyiceberg.catalog import load_catalog
from pyiceberg.io.pyarrow import schema_to_pyarrow
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.transforms import DayTransform
from pyiceberg.types import DateType, DecimalType, LongType, NestedField, StringType

REPO = Path(__file__).resolve().parents[2]
DWH = REPO / "dwh"
sys.path.insert(0, str(REPO / "dags"))
sys.path.insert(0, str(REPO / "hws_descriptions/hw3/self_checker"))
sys.path.insert(0, str(REPO / "scripts/hw03"))
from dm_iceberg import overwrite_delivery_partitions
from hw03_fixture import seed_rows
from hw03_model import calculate, compare
import superset_bi

import yaml
SPEC = yaml.safe_load((REPO / "hws_descriptions/hw3/self_checker/hw03_contract.yaml").read_text())
BD = "2026-10-03"


def render(path, **variables):
    vars_ = {"dm_business_date": BD, **variables}
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    env.globals.update(
        config=lambda **kw: "", ref=lambda name: name,
        source=lambda schema, name: name,
        var=lambda name, default=None: vars_.get(name, default),
    )
    return env.from_string((DWH / "macros/dm.sql").read_text() + "\n"
                           + path.read_text()).render()


class SQLTests(unittest.TestCase):
    def setUp(self):
        self.con = duckdb.connect()
        self.data = seed_rows("TEST", BD)
        # Explicit physical schema: fixture is the independent teacher payload.
        schemas = {
            "dim_sku": "sku varchar",
            "dim_sku_version": "sku varchar, sku_name varchar, category varchar, valid_from timestamptz",
            "dim_supplier": "supplier_bk varchar, supplier_name varchar",
            "dim_distribution_center": "dc_bk varchar, dc_name varchar",
            "dim_pharmacy": "pharmacy_bk varchar, pharmacy_name varchar, region varchar, city varchar",
            "fact_purchase_line": "purchase_bk varchar,line_no bigint,supplier_bk varchar,dc_bk varchar,sku varchar,ordered_at timestamptz,quantity decimal(18,3),unit_cost decimal(18,2),line_cost decimal(38,6),currency varchar",
            "fact_movement": "movement_bk varchar,movement_type varchar,src_type varchar,src_bk varchar,dst_type varchar,dst_bk varchar,qty decimal(18,3),moved_at timestamptz,dispatched_at timestamptz",
            "fact_sale_line": "receipt_bk varchar,line_no bigint,pharmacy_bk varchar,receipt_dt timestamptz,doc_type varchar,currency varchar,quantity decimal(18,3),unit_price decimal(18,2),line_discount decimal(18,2),is_rx_snapshot boolean",
        }
        for table, schema in schemas.items():
            self.con.execute(f"CREATE TABLE {table}({schema})")
        for cname, source in [
            ("dim_sku", "v_sku"), ("dim_sku_version", "v_sku"),
            ("dim_supplier", "v_supplier"), ("dim_distribution_center", "v_distribution_center"),
            ("dim_pharmacy", "v_pharmacy"), ("fact_purchase_line", "v_purchase_line"),
            ("fact_movement", "v_movement"), ("fact_sale_line", "v_sale_line"),
        ]:
            cols = [r[0] for r in self.con.execute(f"DESCRIBE {cname}").fetchall()]
            rows = []
            for row in self.data[source]:
                row = dict(row)
                if cname == "dim_sku_version":
                    row["valid_from"] = "2020-01-01T00:00:00+00:00"
                if cname == "fact_sale_line":
                    row.update(unit_price=row["line_amount"], line_discount=0)
                rows.append([row[col] for col in cols])
            self.con.executemany(f"INSERT INTO {cname} VALUES ({','.join('?' for _ in cols)})", rows)
        for name in ["dm_movement_current", "dm_sale_line_current", "dm_pharmacy_current"]:
            self.model(name)
        for name, source in [("dm_state_delivery","dm_movement_current"),
                             ("dm_state_sale_line","dm_sale_line_current"),
                             ("dm_state_pharmacy","dm_pharmacy_current")]:
            self.con.execute(f"CREATE TABLE {name} AS SELECT * FROM {source} WHERE false")

    def tearDown(self):
        self.con.close()

    def sql(self, path, **variables):
        raw = render(path, **variables)
        return sqlglot.transpile(raw, read="trino", write="duckdb")[0]

    def model(self, name, **variables):
        query = self.sql(DWH / "models/dm_staging" / (name + ".sql"), **variables)
        self.con.execute(f"CREATE OR REPLACE TABLE {name} AS {query}")

    def rows(self, table):
        cur = self.con.execute(f"SELECT * FROM {table}")
        names = [d[0] for d in cur.description]
        return [dict(zip(names, row)) for row in cur.fetchall()]

    def assert_dq(self, mart, should_pass=True):
        failed = []
        for p in sorted((DWH / "tests").glob(f"dm_{mart}_*.sql")):
            if self.con.execute(self.sql(p)).fetchall():
                failed.append(p.stem)
        self.assertEqual(not failed, should_pass, failed)

    def prep(self, delivery_scope=(), sales_scope=()):
        for name in ["dm_movement_current", "dm_sale_line_current", "dm_pharmacy_current", "dm_purchase_candidate"]:
            self.model(name)
        self.model("dm_delivery_scope", dm_saved_scope=delivery_scope)
        self.model("dm_sales_scope", dm_saved_scope=sales_scope)
        self.model("dm_delivery_candidate")
        self.model("dm_sales_candidate")

    def test_teacher_fixture_and_dq(self):
        self.prep()
        # Use the teacher's oracle, with real SQL candidates; convert its input types.
        inputs = {}
        for key, rows in self.data.items():
            inputs[key] = []
            for row in rows:
                r = {}
                for k, v in row.items():
                    if k in ("ordered_at", "moved_at", "dispatched_at", "receipt_dt") and v is not None:
                        v = datetime.fromisoformat(v)
                    elif k in ("quantity", "unit_cost", "line_cost", "qty", "line_amount"):
                        v = Decimal(v)
                    r[k] = v
                inputs[key].append(r)
        for mart, candidate, view in [
            ("purchases","dm_purchase_candidate","v_purchase_daily"),
            ("deliveries","dm_delivery_candidate","v_delivery_daily"),
            ("sales","dm_sales_candidate","v_pharmacy_sales_daily"),
        ]:
            expected = calculate(mart, inputs, BD)
            actual = self.rows(candidate)
            compare(expected, actual, SPEC["views"][view])
        for mart in ["purchase", "delivery", "sales"]:
            self.assert_dq(mart)

    def checkpoint(self):
        for name in ["dm_state_delivery","dm_state_sale_line","dm_state_pharmacy"]:
            self.model(name)

    def test_saved_scope_replay_and_old_new_keys(self):
        self.prep()
        original_days = [[r["delivery_date"].isoformat()] for r in self.rows("dm_delivery_scope")]
        original_keys = [[r["sales_date"].isoformat(),r["pharmacy_bk"],r["currency"]] for r in self.rows("dm_sales_scope")]
        self.checkpoint()
        self.prep()
        self.assertEqual(self.rows("dm_delivery_scope"), [])
        self.assertEqual(self.rows("dm_sales_scope"), [])
        self.prep(original_days, original_keys)
        self.assertEqual(len(self.rows("dm_delivery_scope")), len(original_days))
        self.assertEqual(len(self.rows("dm_sales_scope")), len(original_keys))
        self.con.execute("UPDATE fact_movement SET moved_at=moved_at+INTERVAL 1 DAY, dispatched_at=dispatched_at+INTERVAL 1 DAY WHERE movement_bk='TEST-MV3'")
        self.con.execute("UPDATE fact_sale_line SET receipt_dt=receipt_dt+INTERVAL 1 DAY, pharmacy_bk='TEST-B' WHERE receipt_bk='TEST-RC2'")
        self.prep()
        self.assertEqual({r["delivery_date"].isoformat() for r in self.rows("dm_delivery_scope")}, {"2026-10-02",BD})
        self.assertEqual({(r["sales_date"].isoformat(),r["pharmacy_bk"]) for r in self.rows("dm_sales_scope")}, {("2026-10-02","TEST-A"),(BD,"TEST-B")})
        self.assertNotIn(date(2026,10,2), {r["delivery_date"] for r in self.rows("dm_delivery_candidate")})

    def test_dq_missing_dimension_and_invalid_ratio(self):
        self.prep()
        self.con.execute("UPDATE dm_delivery_candidate SET late_share=0 WHERE late_movement_count>0")
        self.assert_dq("delivery", False)
        self.prep()
        self.con.execute("DELETE FROM dim_distribution_center")
        self.assert_dq("delivery", False)
        self.assert_dq("purchase", False)

    def test_negative_fixture_dq_and_fix(self):
        for mart, bad, fix in [
            ("purchase","UPDATE fact_purchase_line SET line_cost=101 WHERE purchase_bk='TEST-PO0'",
             "UPDATE fact_purchase_line SET line_cost=100 WHERE purchase_bk='TEST-PO0'"),
            ("delivery","UPDATE fact_movement SET dispatched_at=moved_at+INTERVAL 1 HOUR WHERE movement_bk='TEST-MV0'",
             "UPDATE fact_movement SET dispatched_at=moved_at-INTERVAL 48 HOUR WHERE movement_bk='TEST-MV0'"),
            ("sales","UPDATE fact_sale_line SET unit_price=0,line_discount=1 WHERE receipt_bk='TEST-RC0' AND line_no=1",
             "UPDATE fact_sale_line SET unit_price=100,line_discount=0 WHERE receipt_bk='TEST-RC0' AND line_no=1"),
        ]:
            with self.subTest(mart=mart):
                self.con.execute(bad)
                self.prep()
                self.assert_dq(mart, False)
                self.con.execute(fix)
                self.prep()
                self.assert_dq(mart)

    def test_checkpoint_uses_frozen_candidate_input(self):
        self.prep()
        self.con.execute("UPDATE fact_movement SET qty=qty+1 WHERE movement_bk='TEST-MV0'")
        self.con.execute("UPDATE fact_sale_line SET quantity=quantity+1 WHERE receipt_bk='TEST-RC0'")
        self.checkpoint()
        self.prep()
        self.assertEqual([r["delivery_date"].isoformat() for r in self.rows("dm_delivery_scope")], ["2026-10-01"])
        self.assertEqual([r["sales_date"].isoformat() for r in self.rows("dm_sales_scope")], ["2026-10-01"])

    def test_microsecond_sla_boundary(self):
        # 48h is on time; 48h + 1 microsecond is late.
        self.con.execute("UPDATE fact_movement SET dispatched_at=moved_at-INTERVAL '48 hours'-INTERVAL '1 microsecond' WHERE movement_bk='TEST-MV1'")
        self.prep()
        row = next(r for r in self.rows("dm_delivery_candidate") if r["timed_movement_count"]==2)
        self.assertEqual(row["late_movement_count"],1)
        self.assertEqual(row["late_share"], Decimal("0.5"))


class IcebergTest(unittest.TestCase):
    def test_native_writer_replay_and_empty_partition(self):
        schema = Schema(
            NestedField(1,"delivery_date",DateType()),
            NestedField(2,"dc_bk",StringType()),
            NestedField(3,"pharmacy_bk",StringType()),
            NestedField(4,"movement_count",LongType()),
            NestedField(5,"late_share",DecimalType(38,10)),
        )
        d1,d2,d3 = [date(2026,10,n) for n in (1,2,3)]
        with tempfile.TemporaryDirectory() as root:
            catalog = load_catalog("local",type="sql",uri=f"sqlite:///{root}/catalog.db",warehouse=f"file://{root}/warehouse")
            catalog.create_namespace("datamart")
            table = catalog.create_table("datamart.delivery_daily",schema=schema,
                                         partition_spec=PartitionSpec(PartitionField(1,1000,DayTransform(),"delivery_day")))
            cols = schema_to_pyarrow(table.schema())
            row = lambda d,n: dict(delivery_date=d, dc_bk="DC", pharmacy_bk="PH", movement_count=n,late_share=Decimal("0.5"))
            def write(rows, dates):
                class Cursor:
                    def execute(self, sql):
                        self.sql = sql
                    def fetchall(self):
                        return [tuple(r[n] for n in cols.names) for r in rows]
                class Conn:
                    def cursor(self): return Cursor()
                with patch("pyiceberg.catalog.load_catalog",return_value=catalog):
                    return overwrite_delivery_partitions(Conn(),dates,"test")
            write([row(d1,1),row(d2,2),row(d3,3)],[d1,d2,d3])
            before = catalog.load_table("datamart.delivery_daily")
            before_files = {t.file.file_path for t in before.scan(row_filter=f"delivery_date = '{d3}'").plan_files()}
            self.assertEqual(write([row(d1,9)],[d1,d2]),1)
            self.assertEqual(write([row(d1,9)],[d1,d2]),1)
            after = catalog.load_table("datamart.delivery_daily")
            self.assertEqual({(r["delivery_date"],r["movement_count"]) for r in after.scan().to_arrow().to_pylist()}, {(d1,9),(d3,3)})
            self.assertEqual(before_files,{t.file.file_path for t in after.scan(row_filter=f"delivery_date = '{d3}'").plan_files()})
            write([], [d1])
            final = catalog.load_table("datamart.delivery_daily")
            self.assertEqual(final.scan().to_arrow().to_pylist(),[row(d3,3)])


class ContractConfigTest(unittest.TestCase):
    def test_currency_filter_and_latest_run(self):
        ds = {k:{"id":i, "uuid":str(i)} for i,k in enumerate(superset_bi.DATASETS)}
        charts = {c["key"]:c for c in superset_bi.build_chart_specs(ds)}
        for dash in superset_bi.DASHBOARDS:
            filters = superset_bi.native_filters(dash["filters"],ds,[99])
            for f in filters:
                self.assertIn(99,f["scope"]["excluded"])
                if f["title"] == "Валюта":
                    self.assertTrue(f["controlValues"]["enableEmptyFilter"])
                    self.assertFalse(f["controlValues"]["multiSelect"])
                    self.assertEqual(f["defaultDataMask"]["extraFormData"]["filters"][0]["val"],["RUB"])
        self.assertIn("max_by(business_date, updated_at)",charts["p_refresh"]["params"]["metrics"][0]["sqlExpression"])
        self.assertEqual(charts["d_top_routes"]["params"]["timeseries_limit_metric"],
                         charts["d_measured"]["params"]["timeseries_limit_metric"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
