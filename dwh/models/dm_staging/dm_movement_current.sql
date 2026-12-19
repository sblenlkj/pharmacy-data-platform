{{ config(materialized='table', tags=['dm_prep_delivery']) }}

-- Текущий снимок DDS для витрины доставки: только transfer из dc в pharmacy,
-- дата приёмки — календарный день moved_at в Europe/Moscow, срез до
-- бизнес-даты включительно. Полные микросекунды из timestamp(6):
-- date_diff по целым секундам + дробные части, округлённые до мкс.
-- NULL = неизвестная отгрузка.
select
    m.movement_bk,
    {{ dm_day('m.moved_at') }} as delivery_date,
    m.src_bk as dc_bk,
    m.dst_bk as pharmacy_bk,
    m.qty,
    case
        when m.dispatched_at is null then null
        else date_diff('second', date_trunc('second', m.dispatched_at),
                                 date_trunc('second', m.moved_at)) * 1000000
             + cast(round((to_unixtime(m.moved_at)
                         - to_unixtime(date_trunc('second', m.moved_at))) * 1000000) as bigint)
             - cast(round((to_unixtime(m.dispatched_at)
                         - to_unixtime(date_trunc('second', m.dispatched_at))) * 1000000) as bigint)
    end as duration_us
from {{ source('dds', 'fact_movement') }} m
where m.movement_type = 'transfer'
  and m.src_type = 'dc'
  and m.dst_type = 'pharmacy'
  {{ dm_not_after('m.moved_at') }}
