{#
 Слой витрин ДЗ-3 (ADR-012): бизнес-дата, конвертация дат и кастомные
 инкрементальные стратегии dbt-trino для Iceberg.

 Вар dm_business_date передаётся DAG через --vars; '' = не задана
 (bootstrap пустого стейта / ручной запуск без верхней границы —
 подготовка staging допускается и вне Airflow, публикация — нет).
#}

{% macro dm_bd() -%}
    {{ var('dm_business_date', '') }}
{%- endmacro %}

{# Календарный день значения timestamp with time zone в Europe/Moscow:
   часовой пояс задаётся явно (сессия Trino/dbt может быть любой), полуоткрытые
   интервалы дня — [00:00, 00:00+1д) Europe/Moscow. #}
{% macro dm_day(expr) -%}
    cast(at_timezone({{ expr }}, 'Europe/Moscow') as date)
{%- endmacro %}

{# Верхняя граница входного среза: факты до business_date включительно
   («вся доступная история <= end» эталона чекера). #}
{% macro dm_not_after(expr) -%}
    {%- if dm_bd() != '' -%}
and {{ dm_day(expr) }} <= date '{{ dm_bd() }}'
    {%- endif -%}
{%- endmacro %}

{#
 Кастомные инкрементальные стратегии публикации.

 dbt-trino разбивает возвращённый SQL по «;» (sqlparse) и исполняет
 операторы последовательно в одном подключении/сессии — delete и insert
 фактически выполняются одной сессией к Trino (совместимый writer Iceberg).
 Стратегия вызывается только на инкрементальном прогоне (таблица существует):
   - первый запуск строит таблицу dbt CTAS из кандидата (полная история);
   - повтор задачи после сбоя выполняет delete+insert повторно по тому же
     скоупу — идемпотентно, без дублей (стейт обновляется только после
     успешной публикации, поэтому скоуп повтора совпадает с исходным).

 Скоуп затронутой области — таблица dm_staging.dm_*_scope, построенная
 на шаге подготовки: для доставки — дни, для продаж — составные ключи,
 включая старые (перенос даты/ключа) и исчезнувшие группы.
#}

{# Доставка: замена дневных партиций. Iceberg day(delivery_date) — DELETE
   затронутых дней (файлы партиций) + INSERT кандидата. День из скоупа без
   строк кандидата очищается (dynamic overwrite пустым набором этого
   не гарантирует — условие ДЗ). #}
{% macro get_incremental_dm_partition_sql(arg_dict) -%}
    {%- set target = arg_dict["target_relation"] -%}
    {%- set temp = arg_dict["temp_relation"] -%}
    {%- set cols = arg_dict["dest_columns"] | map(attribute="name") | join(", ") -%}
delete from {{ target }}
where delivery_date in (select delivery_date from {{ ref('dm_delivery_scope') }});
insert into {{ target }} ({{ cols }})
select {{ cols }} from {{ temp }}
{%- endmacro %}

{# Продажи: delete/insert по затронутым составным ключам. MERGE не
   используется (запрещён заданием — не заменяет требуемый delete/insert).
   Исчезнувшая группа: ключ в скоупе, строки в кандидате нет → DELETE
   удаляет агрегат, ничего не вставляется. #}
{% macro get_incremental_dm_delete_insert_sql(arg_dict) -%}
    {%- set target = arg_dict["target_relation"] -%}
    {%- set temp = arg_dict["temp_relation"] -%}
    {%- set cols = arg_dict["dest_columns"] | map(attribute="name") | join(", ") -%}
delete from {{ target }}
where exists (
    select 1
    from {{ ref('dm_sales_scope') }} s
    where s.sales_date = {{ target }}.sales_date
      and s.pharmacy_bk = {{ target }}.pharmacy_bk
      and s.currency = {{ target }}.currency
);
insert into {{ target }} ({{ cols }})
select {{ cols }} from {{ temp }}
{%- endmacro %}
