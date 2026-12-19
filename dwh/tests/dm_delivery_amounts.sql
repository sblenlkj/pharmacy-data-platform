{{ config(tags=['dm_mart', 'dm_dq_delivery']) }}

-- DQ доставки, бизнес-формулы: late ≤ timed ≤ movement, суммы
-- длительностей неотрицательны, среднее и доля — отношения сумм,
-- late_share ∈ [0,1], NULL только при timed = 0.
select delivery_date, dc_bk, pharmacy_bk, 'counts_inconsistent' as violation
from {{ ref('dm_delivery_candidate') }}
where movement_count <= 0
   or timed_movement_count < 0
   or late_movement_count < 0
   or late_movement_count > timed_movement_count
   or timed_movement_count > movement_count
union all
select delivery_date, dc_bk, pharmacy_bk, 'nonpositive_delivered_qty' as violation
from {{ ref('dm_delivery_candidate') }}
where delivered_qty <= 0
union all
select delivery_date, dc_bk, pharmacy_bk, 'negative_minutes' as violation
from {{ ref('dm_delivery_candidate') }}
where delivery_minutes_sum < 0
   or coalesce(avg_delivery_minutes, 0) < 0
union all
select delivery_date, dc_bk, pharmacy_bk, 'late_share_out_of_range' as violation
from {{ ref('dm_delivery_candidate') }}
where coalesce(late_share, 0) < 0 or coalesce(late_share, 0) > 1
   or (timed_movement_count = 0 and (avg_delivery_minutes is not null or late_share is not null))
union all
select delivery_date, dc_bk, pharmacy_bk, 'null_or_wrong_ratio' as violation
from {{ ref('dm_delivery_candidate') }}
where movement_count is null or delivered_qty is null
   or timed_movement_count is null or delivery_minutes_sum is null or late_movement_count is null
   or (timed_movement_count = 0 and delivery_minutes_sum <> 0)
   or (timed_movement_count > 0 and (
       avg_delivery_minutes is null or late_share is null
       or abs(avg_delivery_minutes - cast(delivery_minutes_sum as decimal(30,10))
            / nullif(timed_movement_count, 0)) > 0.000001
       or abs(late_share - cast(late_movement_count as decimal(29,10))
            / nullif(timed_movement_count, 0)) > 0.000001))
