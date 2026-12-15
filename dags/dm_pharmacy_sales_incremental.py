"""DAG витрины продаж и возвратов `dm_pharmacy_sales_incremental`
(ДЗ-3, ADR-012).

Delete/insert по затронутым составным ключам (sales_date × аптека × валюта):
изменение даты/аптеки/валюты строки или атрибутов аптеки затрагивает старый
и новый ключ, исчезнувшая группа удаляется. MERGE не используется (запрещён
заданием — не заменяет требуемый delete/insert). Имя продублировано в
hw03_submission.yaml (airflow.dags.sales).
"""
from dm_lib import build_datamart_dag

dag = build_datamart_dag("sales")
