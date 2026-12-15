"""DAG витрины доставки `dm_delivery_partition` (ДЗ-3, ADR-012).

Замена дневных партиций Iceberg (day(delivery_date)): скоуп — дни, затронутые
изменениями DDS с последней успешной публикации (сравнение снимков по
business key, переносы дат дают оба дня); публикация выполняет DELETE
затронутых дней + INSERT кандидата одной сессией Trino, пустой день
очищается явно. Имя продублировано в hw03_submission.yaml
(airflow.dags.deliveries).
"""
from dm_lib import build_datamart_dag

dag = build_datamart_dag("deliveries")
