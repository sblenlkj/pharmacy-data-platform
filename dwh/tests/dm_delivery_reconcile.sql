{{ config(tags=['dm_mart', 'dm_dq_delivery']) }}

-- DQ доставки, сверка с исходными агрегатами DDS по затронутым дням
-- (скоуп): кандидат = прямая агрегация движений transfer dc→pharmacy
-- тех же дней. Ловит размножение/потерю строк и ошибки среза.
with expected as (
    select
        c.delivery_date,
        c.dc_bk,
        c.pharmacy_bk,
        count(*) as movement_count,
        sum(c.qty) as delivered_qty,
        count(c.duration_ms) as timed_movement_count,
        sum(coalesce(c.duration_ms, 0)) as duration_ms_sum,
        count_if(c.duration_ms > 48 * 3600 * 1000) as late_movement_count
    from {{ ref('dm_movement_current') }} c
    where c.delivery_date in (select delivery_date from {{ ref('dm_delivery_scope') }})
    group by 1, 2, 3
)
select
    coalesce(e.delivery_date, c.delivery_date) as delivery_date,
    coalesce(e.dc_bk, c.dc_bk) as dc_bk,
    coalesce(e.pharmacy_bk, c.pharmacy_bk) as pharmacy_bk,
    case
        when c.delivery_date is null then 'missing_in_candidate'
        when e.delivery_date is null then 'extra_in_candidate'
        else 'aggregate_mismatch'
    end as violation
from expected e
full outer join {{ ref('dm_delivery_candidate') }} c
    on c.delivery_date = e.delivery_date
   and c.dc_bk = e.dc_bk
   and c.pharmacy_bk = e.pharmacy_bk
where e.delivery_date is null
   or c.delivery_date is null
   or e.movement_count <> c.movement_count
   or e.timed_movement_count <> c.timed_movement_count
   or e.late_movement_count <> c.late_movement_count
   or abs(e.delivered_qty - c.delivered_qty) > 0.000001
   or abs(cast(cast(e.duration_ms_sum as decimal(26, 6)) / 60000 as decimal(38, 10))
          - c.delivery_minutes_sum) > 0.000001
