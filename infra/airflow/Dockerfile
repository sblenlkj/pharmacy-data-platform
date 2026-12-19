# Airflow 2.11.2 — эталонная версия чекера ДЗ-3 (поддержка Airflow 3
# инспектором не заявлена). Чекер работает CLI внутри контейнера
# airflow-scheduler, HTTP API и токены не нужны.
# dbt-trino ставим той же версией, что в tools-образе ДЗ-2: DAG запускают
# dbt по read-only монтированию dwh, profiles.yml читает TRINO_* из окружения.
FROM apache/airflow:2.11.2-python3.12
COPY infra/airflow/requirements.txt /tmp/requirements.txt
USER airflow
# В образе python — virtualenv: установка без --user (user-site не виден)
RUN pip install --no-cache-dir "apache-airflow==2.11.2" -r /tmp/requirements.txt && pip check
