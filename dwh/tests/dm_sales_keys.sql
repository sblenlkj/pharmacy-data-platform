{{ config(tags=['dm_mart', 'dm_dq_sales']) }}

-- DQ продаж, ключи/NOT NULL: дубли зерна (date × pharmacy × currency),
-- NULL ключей и обязательных атрибутов аптек.
select sales_date, pharmacy_bk, currency, 'duplicate_grain_key' as violation
from {{ ref('dm_sales_candidate') }}
group by 1, 2, 3
having count(*) > 1
union all
select sales_date, pharmacy_bk, currency, 'null_sales_date' as violation
from {{ ref('dm_sales_candidate') }} where sales_date is null
union all
select sales_date, pharmacy_bk, currency, 'null_pharmacy_attr' as violation
from {{ ref('dm_sales_candidate') }}
where pharmacy_bk is null or pharmacy_name is null
   or region is null or city is null
union all
select sales_date, pharmacy_bk, currency, 'null_required' as violation
from {{ ref('dm_sales_candidate') }}
where currency is null or sale_receipt_count is null or refund_receipt_count is null
   or gross_sales_amount is null or refund_amount is null or net_sales_amount is null
   or sold_qty is null or returned_qty is null or net_qty is null or rx_net_sales_amount is null
   or (sale_receipt_count > 0 and avg_sale_receipt is null)
