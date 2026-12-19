{{ config(
    materialized='incremental',
    incremental_strategy='dm_partition',
    unique_key=['delivery_date', 'dc_bk', 'pharmacy_bk'],
    properties={'partitioning': "ARRAY['day(delivery_date)']"},
    tags=['dm_publish_delivery']
) }}

-- dbt creates the empty partitioned physical table on first publication.
-- Existing partitions are replaced by the PyIceberg writer inside publish.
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

where false -- bootstrap only; all rows are published by the native writer
