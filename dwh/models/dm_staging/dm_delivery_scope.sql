{{ config(tags=['dm_prep_delivery']) }}

-- Скоуп замены дневных партиций: дни, затронутые изменениями DDS с момента
-- последней успешной публикации. Общего updated_at в DDS нет (запрещено
-- предполагать) — сравнение снимков по business key (movement_bk) и
-- значимым полям (дата приёмки, РЦ, аптека, объём, длительность) со
-- стейтом dm_state_delivery. Полное чтение DDS для поиска изменений
-- допустимо (условие ДЗ).
-- Перенос приёмки между датами: изменённая строка даёт ОБА дня — старый
-- (сторона стейта) и новый (сторона снимка); пустой результат дня
-- (исчезли все движения) — день остаётся в скоупе, партиция очищается
-- native overwrite на публикации. Незатронутые дни не публикуются.
with diff as (
    select
        c.delivery_date as new_date,
        s.delivery_date as old_date
    from {{ ref('dm_movement_current') }} c
    full outer join {{ source('dm_state', 'dm_state_delivery') }} s
        on s.movement_bk = c.movement_bk
    where c.movement_bk is null
       or s.movement_bk is null
       or c.delivery_date is distinct from s.delivery_date
       or c.dc_bk is distinct from s.dc_bk
       or c.pharmacy_bk is distinct from s.pharmacy_bk
       or c.qty is distinct from s.qty
       or c.duration_us is distinct from s.duration_us
)
select distinct delivery_date
from (
    select new_date as delivery_date from diff where new_date is not null
    union all
    select old_date as delivery_date from diff where old_date is not null
    {{ dm_saved_scope(['delivery_date']) }}
) both_sides
