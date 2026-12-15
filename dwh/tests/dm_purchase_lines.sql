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
