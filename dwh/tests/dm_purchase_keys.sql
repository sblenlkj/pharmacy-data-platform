{{ config(tags=['dm_mart', 'dm_dq_purchases']) }}

-- DQ закупок, семейство «ключи/NOT NULL»: дубли зерна и NULL в ключевых
-- полях кандидата (ключ витрины date × supplier × dc × sku × currency и
-- обязательные атрибуты справочников).
select purchase_date, supplier_bk, dc_bk, sku, currency, 'duplicate_grain_key' as violation
from {{ ref('dm_purchase_candidate') }}
group by 1, 2, 3, 4, 5
having count(*) > 1
union all
select purchase_date, supplier_bk, dc_bk, sku, currency, 'null_purchase_date' as violation
from {{ ref('dm_purchase_candidate') }} where purchase_date is null
union all
select purchase_date, supplier_bk, dc_bk, sku, currency, 'null_supplier_name' as violation
from {{ ref('dm_purchase_candidate') }} where supplier_name is null
union all
select purchase_date, supplier_bk, dc_bk, sku, currency, 'null_dc_name' as violation
from {{ ref('dm_purchase_candidate') }} where dc_name is null
union all
select purchase_date, supplier_bk, dc_bk, sku, currency, 'null_sku_name' as violation
from {{ ref('dm_purchase_candidate') }} where sku_name is null
union all
select purchase_date, supplier_bk, dc_bk, sku, currency, 'null_category' as violation
from {{ ref('dm_purchase_candidate') }} where category is null
union all
select purchase_date, supplier_bk, dc_bk, sku, currency, 'null_required' as violation
from {{ ref('dm_purchase_candidate') }}
where supplier_bk is null or dc_bk is null or sku is null or currency is null
   or purchase_line_count is null or purchase_qty is null or purchase_amount is null
   or (purchase_qty > 0 and avg_unit_cost is null)
