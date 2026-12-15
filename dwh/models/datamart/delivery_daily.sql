{{ config(
    materialized='incremental',
    incremental_strategy='dm_partition',
    unique_key=['delivery_date', 'dc_bk', 'pharmacy_bk'],
    properties={'partitioning': "ARRAY['day(delivery_date)']"},
    tags=['dm_publish_delivery']
) }}

-- Физическая витрина доставки (iceberg.datamart.delivery_daily):
-- замена дневных партиций Iceberg (day(delivery_date)). Первый запуск —
-- CTAS полной истории из кандидата; далее кастомная стратегия
-- dm_partition (macros/dm.sql): DELETE затронутых дней из скоупа +
-- INSERT кандидата одной сессией Trino. Повтор после сбоя выполняет
-- delete+insert по тому же скоупу — без дублей.
-- depends_on: {{ ref('dm_delivery_scope') }}
select
    delivery_date,
    dc_bk,
    pharmacy_bk,
    movement_count,
    delivered_qty,
    timed_movement_count,
    delivery_minutes_sum,
    avg_delivery_minutes,
    late_movement_count,
    late_share
from {{ ref('dm_delivery_candidate') }}
