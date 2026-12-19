{{ config(tags=['dm_prep_sales']) }}

-- Скоуп delete/insert: составные ключи (sales_date, pharmacy_bk, currency),
-- затронутые изменениями DDS с последней успешной публикации. Сравнение
-- снимков по business key (receipt_bk, line_no) и значимым полям со стейтом
-- dm_state_sale_line; изменение атрибутов аптеки (dm_state_pharmacy)
-- затрагивает все ключи её строк в текущем DDS.
-- Изменение даты/аптеки/валюты строки даёт старый И новый ключ (обе стороны
-- снимка); исчезнувшая группа — только старый ключ: в кандидате строки нет,
-- публикация удалит агрегат. Незатронутые ключи не перепубликуются.
with diff as (
    select
        c.sales_date as new_date, c.pharmacy_bk as new_pharmacy, c.currency as new_currency,
        s.sales_date as old_date, s.pharmacy_bk as old_pharmacy, s.currency as old_currency
    from {{ ref('dm_sale_line_current') }} c
    full outer join {{ source('dm_state', 'dm_state_sale_line') }} s
        on s.receipt_bk = c.receipt_bk and s.line_no = c.line_no
    where c.receipt_bk is null
       or s.receipt_bk is null
       or c.sales_date is distinct from s.sales_date
       or c.pharmacy_bk is distinct from s.pharmacy_bk
       or c.currency is distinct from s.currency
       or c.quantity is distinct from s.quantity
       or c.unit_price is distinct from s.unit_price
       or c.line_discount is distinct from s.line_discount
       or c.is_rx_snapshot is distinct from s.is_rx_snapshot
       or c.doc_type is distinct from s.doc_type
),
pharmacy_changed as (
    select p.pharmacy_bk
    from {{ ref('dm_pharmacy_current') }} p
    left join {{ source('dm_state', 'dm_state_pharmacy') }} sp
        on sp.pharmacy_bk = p.pharmacy_bk
    where sp.pharmacy_bk is null
       or p.pharmacy_name is distinct from sp.pharmacy_name
       or p.region is distinct from sp.region
       or p.city is distinct from sp.city
)
select distinct sales_date, pharmacy_bk, currency
from (
    select new_date as sales_date, new_pharmacy as pharmacy_bk, new_currency as currency
    from diff where new_date is not null
    union all
    select old_date, old_pharmacy, old_currency
    from diff where old_date is not null
    union all
    select c.sales_date, c.pharmacy_bk, c.currency
    from {{ ref('dm_sale_line_current') }} c
    join pharmacy_changed pc on pc.pharmacy_bk = c.pharmacy_bk
    {{ dm_saved_scope(['sales_date', 'pharmacy_bk', 'currency']) }}
) both_sides
