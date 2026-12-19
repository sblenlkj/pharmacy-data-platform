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
    {%- if var('dm_bootstrap_empty', false) -%}
and false
    {%- elif dm_bd() != '' -%}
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

{# A delivery model is bootstrapped empty by dbt. The Airflow publish task
   then replaces the explicit partition scope using PyIceberg. Refuse any
   accidental incremental dbt run rather than silently use DELETE/INSERT. #}
{% macro get_incremental_dm_partition_sql(arg_dict) -%}
    {{ exceptions.raise_compiler_error("Delivery publication requires the Airflow PyIceberg writer") }}
{%- endmacro %}

{# Merge previously attempted and replayed publication scopes into the diff.
   Values are supplied by the DAG as arrays of strings, never SQL fragments. #}
{% macro dm_saved_scope(columns) -%}
    {% for key in var('dm_saved_scope', []) %}
        union all
        select
        {% for column in columns %}
            cast('{{ key[loop.index0] | replace("'", "''") }}' as {{ 'date' if loop.first else 'varchar' }}){% if not loop.last %}, {% endif %}
        {% endfor %}
    {% endfor %}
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
