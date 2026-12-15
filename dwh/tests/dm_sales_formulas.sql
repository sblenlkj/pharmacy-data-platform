{{ config(tags=['dm_mart', 'dm_dq_sales']) }}

-- DQ продаж, бизнес-формулы: net = gross − refund (аналогично количества),
-- границы rx-нетто (−refund ≤ rx ≤ gross, нетто может быть отрицательным —
-- не требуется net ≥ 0), счётчики чеков неотрицательны (день только с
-- возвратами легитимен: sale_receipt_count = 0), средний чек =
-- gross / число чеков продажи, NULL только при нулевом знаменателе.
select sales_date, pharmacy_bk, currency, 'net_amount_mismatch' as violation
from {{ ref('dm_sales_candidate') }}
where net_sales_amount is distinct from gross_sales_amount - refund_amount
union all
select sales_date, pharmacy_bk, currency, 'net_qty_mismatch' as violation
from {{ ref('dm_sales_candidate') }}
where net_qty is distinct from sold_qty - returned_qty
union all
select sales_date, pharmacy_bk, currency, 'negative_sums' as violation
from {{ ref('dm_sales_candidate') }}
where gross_sales_amount < 0 or refund_amount < 0
   or sold_qty < 0 or returned_qty < 0
union all
select sales_date, pharmacy_bk, currency, 'rx_net_out_of_bounds' as violation
from {{ ref('dm_sales_candidate') }}
where rx_net_sales_amount > gross_sales_amount
   or rx_net_sales_amount < -refund_amount
union all
select sales_date, pharmacy_bk, currency, 'wrong_avg_receipt' as violation
from {{ ref('dm_sales_candidate') }}
where abs(coalesce(avg_sale_receipt, 0)
         - cast(gross_sales_amount as decimal(38, 10))
           / nullif(sale_receipt_count, 0)) > 0.000001
   or avg_sale_receipt < 0
union all
select sales_date, pharmacy_bk, currency, 'counts_or_avg_inconsistent' as violation
from {{ ref('dm_sales_candidate') }}
where sale_receipt_count < 0
   or refund_receipt_count < 0
   or (sale_receipt_count = 0 and avg_sale_receipt is not null)
