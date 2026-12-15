"""DAG витрины закупок `dm_purchase_full` (ДЗ-3, ADR-012).

Ежедневный полный пересчёт: кандидат = вся доступная история до бизнес-даты
(strategy=full, скоуп не нужен), публикация перестраивает Iceberg-версию
iceberg.datamart.purchase_daily атомарной заменой. Имя продублировано в
hw03_submission.yaml (airflow.dags.purchases).
"""
from dm_lib import build_datamart_dag

dag = build_datamart_dag("purchases")
