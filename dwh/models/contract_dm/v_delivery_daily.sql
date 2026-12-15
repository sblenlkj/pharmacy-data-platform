{{ config(tags=['dm_contract_delivery']) }}

-- v_delivery_daily (contract_dm): отображение полей физической таблицы
-- datamart.delivery_daily для чекера. Только отображение, без пересчёта.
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
from {{ ref('delivery_daily') }}
