{{ config(tags=['dm_mart', 'dm_dq_delivery']) }}

-- DQ доставки, вход кандидата (движения transfer dc→pharmacy среза):
-- положительный объём (упаковки), приёмка не раньше отгрузки
-- (длительность отрицательна быть не может).
select movement_bk, 'qty_not_positive' as violation
from {{ ref('dm_movement_current') }}
where qty <= 0
union all
select movement_bk, 'acceptance_before_dispatch' as violation
from {{ ref('dm_movement_current') }}
where duration_ms < 0
union all
select movement_bk, 'null_dc_or_pharmacy' as violation
from {{ ref('dm_movement_current') }}
where dc_bk is null or pharmacy_bk is null
