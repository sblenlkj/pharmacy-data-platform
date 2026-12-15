{{ config(materialized='view', tags=['dm_prep_delivery']) }}

-- Текущий снимок DDS для витрины доставки: только transfer из dc в pharmacy,
-- дата приёмки — календарный день moved_at в Europe/Moscow, срез до
-- бизнес-даты включительно. duration_ms — длительность приёмки от отгрузки
-- в миллисекундах (date_diff('millisecond') точен для микросекундных
-- исходных таймстемпов; суб-мс данные источника не используют).
-- NULL = отгрузка неизвестна: входит в количество и объём, но не в
-- длительности и SLA.
select
    m.movement_bk,
    {{ dm_day('m.moved_at') }} as delivery_date,
    m.src_bk as dc_bk,
    m.dst_bk as pharmacy_bk,
    m.qty,
    case
        when m.dispatched_at is null then null
        else date_diff('millisecond', m.dispatched_at, m.moved_at)
    end as duration_ms
from {{ source('dds', 'fact_movement') }} m
where m.movement_type = 'transfer'
  and m.src_type = 'dc'
  and m.dst_type = 'pharmacy'
  {{ dm_not_after('m.moved_at') }}
