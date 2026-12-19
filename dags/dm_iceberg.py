"""Native Iceberg overwrite of the explicitly selected daily partitions.

Trino is used to read the prepared dbt candidate; PyIceberg commits the
replacement through the same Hive catalog and MinIO as Trino. An empty
candidate still carries a nonempty overwrite predicate, clearing old data.
"""
import os
from datetime import date


def _hive_catalog():
    """Каталог Hive поверх того же HMS и MinIO, что использует Trino.

    Thrift-API Hive 4 (apache/hive:4.0.1): get_table_req; вызов get_table
    из pyiceberg соответствует Hive 3 и этим HMS не поддерживается.
    """
    from pyiceberg.catalog.hive import HiveCatalog
    from pyiceberg.exceptions import NoSuchTableError
    from hive_metastore.ttypes import GetTableRequest, NoSuchObjectException

    class Hive4Catalog(HiveCatalog):
        def _get_hive_table(self, open_client, database_name, table_name):
            request = GetTableRequest(
                dbName=database_name,
                tblName=table_name,
            )
            try:
                return open_client.get_table_req(request).table
            except NoSuchObjectException as exc:
                raise NoSuchTableError(table_name) from exc

    return Hive4Catalog(
        "iceberg",
        uri=os.environ.get("ICEBERG_HMS_URI", "thrift://hive-metastore:9083"),
        **{
            "s3.endpoint": os.environ.get("ICEBERG_S3_ENDPOINT", "http://minio:9000"),
            "s3.access-key-id": os.environ.get("ICEBERG_S3_ACCESS_KEY", "minioadmin"),
            "s3.secret-access-key": os.environ.get("ICEBERG_S3_SECRET_KEY", "minioadmin"),
            "s3.region": "us-east-1",
            "s3.force-virtual-addressing": "false",
            "py-io-impl": "pyiceberg.io.pyarrow.PyArrowFileIO",
        },
    )


def overwrite_delivery_partitions(conn, days, run_id, catalog=None):
    import pyarrow as pa
    from pyiceberg.expressions import In
    from pyiceberg.io.pyarrow import schema_to_pyarrow
    from pyiceberg.transforms import DayTransform, IdentityTransform

    days = set(days)
    if not days:
        return 0  # no affected partitions; never rewrite an unaffected day

    if catalog is None:
        catalog = _hive_catalog()
    table = catalog.load_table("datamart.delivery_daily")
    # Predicate overwrite is a full partition replacement only with this spec.
    schema = table.schema()
    fields = table.spec().fields
    if (len(fields) != 1
            or fields[0].source_id != schema.find_field("delivery_date").field_id
            or not isinstance(fields[0].transform, (DayTransform, IdentityTransform))):
        raise ValueError("delivery_daily must be partitioned by delivery_date")

    arrow_schema = schema_to_pyarrow(schema)
    names = arrow_schema.names
    cur = conn.cursor()
    cur.execute("SELECT " + ", ".join(names)
                + " FROM iceberg.dm_staging.dm_delivery_candidate")
    rows = [dict(zip(names, row)) for row in cur.fetchall()]
    if any(row["delivery_date"] not in days for row in rows):
        raise ValueError("candidate contains a date outside the overwrite scope")
    data = pa.Table.from_pylist(rows, schema=arrow_schema)
    # One catalog commit covers the explicit scope, including dates with no
    # candidate rows. No Trino DELETE/INSERT; unrelated data files stay in place.
    table.overwrite(
        data,
        overwrite_filter=In("delivery_date", {d.isoformat() if isinstance(d, date) else d for d in days}),
        snapshot_properties={"airflow.run_id": run_id, "dm.strategy": "partition"},
    )
    return len(rows)