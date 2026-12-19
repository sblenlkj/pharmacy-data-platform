{{ config(tags=['dm_mart', 'dm_dq_delivery']) }}

-- DQ доставки, сверка с исходными агрегатами DDS по затронутым дням
-- (скоуп): кандидат = прямая агрегация движений transfer dc→pharmacy
-- тех же дней. Ловит размножение/потерю строк и ошибки среза.
with expected as (
    select
        {{ dm_day('m.moved_at') }} as delivery_date,
        m.src_bk as dc_bk,
        m.dst_bk as pharmacy_bk,
        count(*) as movement_count,
        sum(m.qty) as delivered_qty,
        count(m.dispatched_at) as timed_movement_count,
        sum(coalesce(cast(round(to_unixtime(m.moved_at) * 1000000) as bigint)
                     - cast(round(to_unixtime(m.dispatched_at) * 1000000) as bigint), 0)) as duration_us_sum,
        count(*) filter (where m.moved_at > m.dispatched_at + interval '48' hour) as late_movement_count
    from {{ source('dds','fact_movement') }} m
    where m.movement_type = 'transfer' and m.src_type = 'dc' and m.dst_type = 'pharmacy'
      and {{ dm_day('m.moved_at') }} in (select delivery_date from {{ ref('dm_delivery_scope') }})
      {{ dm_not_after('m.moved_at') }}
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
   or abs(cast(cast(e.duration_us_sum as decimal(30, 10)) / 60000000 as decimal(38, 10))
          - c.delivery_minutes_sum) > 0.000001
