{{ config(tags=['dm_prep_delivery']) }}

-- Кандидат витрины доставки: агрегат только затронутых дней (скоуп).
-- Средние/доли — отношение сумм, NULL при нулевом знаменателе (не ноль).
-- SLA — строго больше 48 часов (48*3600*1000000 мкс). late_share — доля
-- от 0 до 1 (в BI отображается в процентах). minutes: сумма длительностей
-- в минутах = Σ duration_us / 60000000 — одно деление на группу после
-- суммирования (эквивалент эталона Σ(moved_at − dispatched_at)/60,
-- точность до долей микросекунды в минуте).
with agg as (
    select
        c.delivery_date,
        c.dc_bk,
        c.pharmacy_bk,
        count(*) as movement_count,
        sum(c.qty) as delivered_qty,
        count(c.duration_us) as timed_movement_count,
        sum(coalesce(c.duration_us, 0)) as duration_us_sum,
        count(*) filter (where c.duration_us > BIGINT '172800000000') as late_movement_count
    from {{ ref('dm_movement_current') }} c
    where c.delivery_date in (select delivery_date from {{ ref('dm_delivery_scope') }})
    group by 1, 2, 3
)
select
    delivery_date,
    dc_bk,
    pharmacy_bk,
    movement_count,
    cast(delivered_qty as decimal(38, 6)) as delivered_qty,
    timed_movement_count,
    cast(cast(duration_us_sum as decimal(30, 10)) / 60000000 as decimal(38, 10)) as delivery_minutes_sum,
    cast(cast(cast(duration_us_sum as decimal(30, 10)) / 60000000 as decimal(26, 10))
         / cast(nullif(timed_movement_count, 0) as decimal(19, 0)) as decimal(38, 10)) as avg_delivery_minutes,
    late_movement_count,
    cast(cast(late_movement_count as decimal(29, 10))
         / cast(nullif(timed_movement_count, 0) as decimal(19, 0)) as decimal(38, 10)) as late_share
from agg
