{{ config(tags=['dm_prep_purchases']) }}

-- Кандидат витрины закупок: полный пересчёт всей доступной истории до
-- бизнес-даты (strategy=full — скоуп не нужен, пересчитывается всё).
-- Аналитика заказов поставщикам: received_at не фильтруется (условие ДЗ).
-- line_cost — материализованное в факте значение (формула источника
-- quantity * unit_cost); сверку с независимой формулой выполняет
-- DQ-тест dm_purchase_reconcile.
-- Названия/категория — текущие из DDS (SCD1-справочники + открытая версия
-- dim_sku_version, как в contract_dwh.v_sku): после пересчёта старая
-- классификация заменяется. INNER JOIN: строки без справочника отсекаются
-- (проверяется DQ до публикации).
with lines as (
    select
        {{ dm_day('l.ordered_at') }} as purchase_date,
        l.supplier_bk,
        l.dc_bk,
        l.sku,
        l.currency,
        l.quantity,
        l.line_cost
    from {{ source('dds', 'fact_purchase_line') }} l
    where true
      {{ dm_not_after('l.ordered_at') }}
),
sku_current as (
    select sku, sku_name, category
    from (
        select
            v.sku,
            v.sku_name,
            v.category,
            row_number() over (partition by v.sku order by v.valid_from desc) as rn
        from {{ source('dds', 'dim_sku_version') }} v
    )
    where rn = 1
),
agg as (
    select
        l.purchase_date,
        l.supplier_bk,
        l.dc_bk,
        l.sku,
        l.currency,
        count(*) as purchase_line_count,
        sum(l.quantity) as purchase_qty,
        sum(l.line_cost) as purchase_amount
    from lines l
    group by 1, 2, 3, 4, 5
)
select
    a.purchase_date,
    a.supplier_bk,
    a.dc_bk,
    a.sku,
    a.currency,
    s.supplier_name,
    d.dc_name,
    v.sku_name,
    v.category,
    a.purchase_line_count,
    cast(a.purchase_qty as decimal(38, 6)) as purchase_qty,
    cast(a.purchase_amount as decimal(38, 6)) as purchase_amount,
    cast(cast(a.purchase_amount as decimal(26, 10))
         / cast(nullif(a.purchase_qty, 0) as decimal(26, 10)) as decimal(38, 10)) as avg_unit_cost
from agg a
join {{ source('dds', 'dim_supplier') }} s on s.supplier_bk = a.supplier_bk
join {{ source('dds', 'dim_distribution_center') }} d on d.dc_bk = a.dc_bk
join {{ source('dds', 'dim_sku') }} k on k.sku = a.sku
join sku_current v on v.sku = a.sku
