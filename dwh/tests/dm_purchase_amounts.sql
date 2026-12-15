{{ config(tags=['dm_mart', 'dm_dq_purchases']) }}

-- DQ закупок, бизнес-формулы агрегата: суммы и количества согласованы,
-- правильная взвешенная средняя цена (amount/qty с допуском 1e-6),
-- NULL-среднее только при нулевом знаменателе.
select purchase_date, supplier_bk, dc_bk, sku, currency, 'nonpositive_qty' as violation
from {{ ref('dm_purchase_candidate') }}
where purchase_qty <= 0 or purchase_line_count <= 0
union all
select purchase_date, supplier_bk, dc_bk, sku, currency, 'negative_amount' as violation
from {{ ref('dm_purchase_candidate') }}
where purchase_amount < 0
union all
select purchase_date, supplier_bk, dc_bk, sku, currency, 'wrong_avg_unit_cost' as violation
from {{ ref('dm_purchase_candidate') }}
where abs(coalesce(avg_unit_cost, 0)
         - cast(purchase_amount as decimal(38, 10)) / nullif(purchase_qty, 0)) > 0.000001
   or avg_unit_cost < 0
union all
select purchase_date, supplier_bk, dc_bk, sku, currency, 'avg_not_null_on_zero_qty' as violation
from {{ ref('dm_purchase_candidate') }}
where purchase_qty = 0 and avg_unit_cost is not null
