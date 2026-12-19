{{ config(tags=['dm_mart', 'dm_dq_sales']) }}

-- DQ продаж, сверка с исходными агрегатами DDS по затронутым ключам
-- (скоуп): кандидат = прямая агрегация строк чеков тех же ключей,
-- включая DISTINCT-чики. Ловит размножение/потерю строк и ошибки среза.
with expected as (
    select
        {{ dm_day('c.receipt_dt') }} as sales_date,
        c.pharmacy_bk,
        c.currency,
        count(distinct if(c.doc_type = 'sale', c.receipt_bk)) as sale_receipt_count,
        count(distinct if(c.doc_type = 'refund', c.receipt_bk)) as refund_receipt_count,
        sum(if(c.doc_type = 'sale', c.quantity * c.unit_price - c.line_discount, 0)) as gross_sales_amount,
        sum(if(c.doc_type = 'refund', c.quantity * c.unit_price - c.line_discount, 0)) as refund_amount,
        sum(if(c.doc_type = 'sale', c.quantity, 0)) as sold_qty,
        sum(if(c.doc_type = 'refund', c.quantity, 0)) as returned_qty,
        sum(if(c.is_rx_snapshot, if(c.doc_type = 'sale', 1, -1) *
            (c.quantity * c.unit_price - c.line_discount), 0)) as rx_net_sales_amount
    from {{ source('dds','fact_sale_line') }} c
    join {{ ref('dm_sales_scope') }} s
        on s.sales_date = {{ dm_day('c.receipt_dt') }}
       and s.pharmacy_bk = c.pharmacy_bk
       and s.currency = c.currency
    where true {{ dm_not_after('c.receipt_dt') }}
    group by 1, 2, 3
)
select
    coalesce(e.sales_date, c.sales_date) as sales_date,
    coalesce(e.pharmacy_bk, c.pharmacy_bk) as pharmacy_bk,
    coalesce(e.currency, c.currency) as currency,
    case
        when c.sales_date is null then 'missing_in_candidate'
        when e.sales_date is null then 'extra_in_candidate'
        else 'aggregate_mismatch'
    end as violation
from expected e
full outer join {{ ref('dm_sales_candidate') }} c
    on c.sales_date = e.sales_date
   and c.pharmacy_bk = e.pharmacy_bk
   and c.currency = e.currency
where e.sales_date is null
   or c.sales_date is null
   or e.sale_receipt_count <> c.sale_receipt_count
   or e.refund_receipt_count <> c.refund_receipt_count
   or abs(e.gross_sales_amount - c.gross_sales_amount) > 0.000001
   or abs(e.refund_amount - c.refund_amount) > 0.000001
   or abs(e.sold_qty - c.sold_qty) > 0.000001
   or abs(e.returned_qty - c.returned_qty) > 0.000001
   or abs(e.rx_net_sales_amount - c.rx_net_sales_amount) > 0.000001
