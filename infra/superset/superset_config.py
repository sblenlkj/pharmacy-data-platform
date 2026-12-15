# Конфигурация Superset ДЗ-3 (ADR-012 п. 7). Образ apache/superset не читает
# DATABASE_URL/SUPERSET_SECRET_KEY без файла в /app/pythonpath — без него
# приложение падает на SQLite в superset_home вместо metadata-БД из compose.
# Значения берём из переменных окружения сервиса, ничего не дублируем.
import os

SQLALCHEMY_DATABASE_URI = os.environ.get(
    "DATABASE_URL",
    "sqlite:////app/superset_home/superset.db?check_same_thread=false",
)

SECRET_KEY = os.environ.get("SUPERSET_SECRET_KEY", "pharmacy-hw3-superset-local")

# Учебный стенд: без CSRF-строгости TALISMAN и внешних лимитов.
TALISMAN_ENABLED = False

# Trino не держит фоновые сессии; ограничиваем длительность запроса SQL Lab.
SQLLAB_TIMEOUT = 300
SQLLAB_QUERY_COST_ESTIMATE_TIMEOUT = 300

# Скриншоты дашбордов не используются (нет playwright в образе).
SCREENSHOT_MODE = False
