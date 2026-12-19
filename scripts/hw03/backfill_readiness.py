#!/usr/bin/env python3
"""Разовая реконсиляция ctl.dds_readiness по фактическому DDS (ДЗ-3).

Для стендов, чья история DDS загружена до появления журнала готовности в
загрузчике: помечает все дни с фактами готовыми (ready) с фактическими
row_count. Последующие запуски scripts/load_dds поддерживают журнал сами
(реконсиляция после каждой успешной порции), fixture-команда — отдельно
hold/release. Заполнение витрин не выполняет.

Запуск: docker compose run --rm -T --no-deps tools \
    python scripts/hw03/backfill_readiness.py
"""
import os
import sys
import time
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dm_ctl

TRINO = {
    "host": os.environ.get("TRINO_HOST", "trino"),
    "port": int(os.environ.get("TRINO_PORT", "8080")),
    "user": os.environ.get("TRINO_USER", "admin"),
    "catalog": os.environ.get("TRINO_CATALOG", "iceberg"),
}


def main():
    import trino.dbapi

    last = None
    for _ in range(6):
        try:
            conn = trino.dbapi.connect(
                host=TRINO["host"], port=TRINO["port"], user=TRINO["user"],
                catalog=TRINO["catalog"], timezone="UTC")
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.fetchall()
            break
        except Exception as exc:  # noqa: BLE001 — произвольный сбой клиента/координатора
            last = exc
            time.sleep(5)
    else:
        raise SystemExit(f"backfill_readiness: trino недоступен ({TRINO['host']}): {last}")

    with closing(conn):
        cur = conn.cursor()
        applied = dm_ctl.ensure_ctl_tables(cur)
        print(f"backfill_readiness: применён 01_dm_ctl.sql ({applied} DDL)", flush=True)
        cur.execute("SELECT count_if(status='success'), count_if(status <> 'success') "
                    "FROM iceberg.ctl.load_batches")
        successful, pending = cur.fetchone()
        if not successful or pending:
            raise SystemExit("Нет подтверждённого завершённого DDS: сначала восстановите загрузку")
        confirmed_through = dm_ctl.observation_day()
        for dataset in dm_ctl.DATASETS:
            dm_ctl.refresh_readiness(cur, dataset, confirmed_through)
            print(f"backfill_readiness: {dataset} — готовность обновлена", flush=True)
        cur.execute("SELECT dataset, count(*) FROM iceberg.ctl.dds_readiness "
                    "GROUP BY 1 ORDER BY 1")
        for dataset, n in cur.fetchall():
            print(f"backfill_readiness: {dataset}: {n} дней ready", flush=True)
    print("backfill_readiness: DONE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
