{{ config(tags=['dm_mart', 'dm_dq_purchases']) }}

-- DQ закупок, сверка с исходными агрегатами DDS: кандидат = прямая
-- агрегация строк факта (без справочников) на том же срезе. Ловит
-- размножение фактов после JOIN со справочниками и потерянные строки.
with expected as (
    select
        {{ dm_day('l.ordered_at') }} as purchase_date,
        l.supplier_bk,
        l.dc_bk,
        l.sku,
        l.currency,
        count(*) as line_count,
        sum(l.quantity) as qty,
        sum(l.quantity * l.unit_cost) as amount
    from {{ source('dds', 'fact_purchase_line') }} l
    where true
      {{ dm_not_after('l.ordered_at') }}
    group by 1, 2, 3, 4, 5
)
select
    coalesce(e.purchase_date, c.purchase_date) as purchase_date,
    coalesce(e.supplier_bk, c.supplier_bk) as supplier_bk,
    coalesce(e.dc_bk, c.dc_bk) as dc_bk,
    coalesce(e.sku, c.sku) as sku,
    coalesce(e.currency, c.currency) as currency,
    case
        when c.purchase_date is null then 'missing_in_candidate'
        when e.purchase_date is null then 'extra_in_candidate'
        else 'aggregate_mismatch'
    end as violation
from expected e
full outer join {{ ref('dm_purchase_candidate') }} c
    on c.purchase_date = e.purchase_date
   and c.supplier_bk = e.supplier_bk
   and c.dc_bk = e.dc_bk
   and c.sku = e.sku
   and c.currency = e.currency
where e.purchase_date is null
   or c.purchase_date is null
   or e.line_count <> c.purchase_line_count
   or abs(e.qty - c.purchase_qty) > 0.000001
   or abs(e.amount - c.purchase_amount) > 0.000001
