{{ config(tags=['dm_mart', 'dm_dq_purchases']) }}

-- DQ закупок, вход кандидата (строки DDS, срез до бизнес-даты):
-- положительное количество, неотрицательная цена, согласованность
-- хранимого line_cost с формулой источника quantity * unit_cost
-- (материализован в факте — ДЗ-3, задача 4; рассинхрон ловится здесь
-- построчно, а на агрегате — независимой формулой в dm_purchase_reconcile).
select l.purchase_bk, l.line_no, 'quantity_not_positive' as violation
from {{ source('dds', 'fact_purchase_line') }} l
where l.quantity <= 0
  {{ dm_not_after('l.ordered_at') }}
union all
select l.purchase_bk, l.line_no, 'negative_unit_cost' as violation
from {{ source('dds', 'fact_purchase_line') }} l
where l.unit_cost < 0
  {{ dm_not_after('l.ordered_at') }}
union all
select l.purchase_bk, l.line_no, 'line_cost_mismatch' as violation
from {{ source('dds', 'fact_purchase_line') }} l
where abs(l.line_cost - l.quantity * l.unit_cost) > 0.000001
  {{ dm_not_after('l.ordered_at') }}
union all
select l.purchase_bk, l.line_no, 'null_required_input' as violation
from {{ source('dds', 'fact_purchase_line') }} l
where l.ordered_at is null or ((l.purchase_bk is null or l.line_no is null
       or l.supplier_bk is null or l.dc_bk is null or l.sku is null
       or l.currency is null or l.quantity is null or l.unit_cost is null or l.line_cost is null)
       {{ dm_not_after('l.ordered_at') }})
union all
select l.purchase_bk, l.line_no, 'duplicate_fact_key' as violation
from {{ source('dds','fact_purchase_line') }} l
where true {{ dm_not_after('l.ordered_at') }}
group by 1,2 having count(*) > 1
union all
select l.purchase_bk, l.line_no, 'missing_dimension' as violation
from {{ source('dds','fact_purchase_line') }} l
where (not exists (select 1 from {{ source('dds','dim_supplier') }} s where s.supplier_bk = l.supplier_bk)
    or not exists (select 1 from {{ source('dds','dim_distribution_center') }} d where d.dc_bk = l.dc_bk)
    or not exists (select 1 from {{ source('dds','dim_sku') }} k where k.sku = l.sku)
    or not exists (select 1 from {{ source('dds','dim_sku_version') }} v where v.sku = l.sku))
  {{ dm_not_after('l.ordered_at') }}
