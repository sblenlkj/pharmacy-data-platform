# Superset 4.1.1: штатный образ не содержит SQLAlchemy-диалекта Trino —
# BI подключается к витринам iceberg.datamart через sqlalchemy-trino.
# superset_config.py кладём в /app/pythonpath: без него образ игнорирует
# DATABASE_URL/SUPERSET_SECRET_KEY и уходит на SQLite в superset_home.
# Сборка по документации Superset (USER root → COPY/pip → возврат superset).
FROM apache/superset:4.1.1
USER root
COPY superset_config.py /app/pythonpath/superset_config.py
RUN chown superset:superset /app/pythonpath/superset_config.py \
    && cd /app && pip install --no-cache-dir sqlalchemy-trino==0.5.0 psycopg2-binary==2.9.13
USER superset
