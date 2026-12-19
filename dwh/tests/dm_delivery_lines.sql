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
where duration_us < 0
union all
select movement_bk, 'null_dc_or_pharmacy' as violation
from {{ ref('dm_movement_current') }}
where dc_bk is null or pharmacy_bk is null
union all
select movement_bk, 'missing_dc_or_pharmacy' as violation
from {{ ref('dm_movement_current') }} c
where not exists (
    select 1 from {{ source('dds','dim_distribution_center') }} d where d.dc_bk = c.dc_bk
) or not exists (
    select 1 from {{ source('dds','dim_pharmacy') }} p where p.pharmacy_bk = c.pharmacy_bk
)
union all
select movement_bk, 'duplicate_movement' as violation
from {{ ref('dm_movement_current') }}
group by movement_bk having count(*) > 1
union all
select movement_bk, 'null_required_input' as violation
from {{ source('dds','fact_movement') }} m
where movement_type = 'transfer' and src_type = 'dc' and dst_type = 'pharmacy'
  and (moved_at is null or ((movement_bk is null or qty is null or src_bk is null or dst_bk is null)
    {{ dm_not_after('m.moved_at') }}))
union all
select m.movement_bk, 'acceptance_before_dispatch_source' as violation
from {{ source('dds','fact_movement') }} m
where m.movement_type='transfer' and m.src_type='dc' and m.dst_type='pharmacy'
  and m.moved_at < m.dispatched_at
  {{ dm_not_after('m.moved_at') }}
