{{ config(tags=['dm_prep_sales']) }}

-- Кандидат витрины продаж: агрегат только затронутых ключей (скоуп).
-- Чеки — DISTINCT receipt_bk отдельно для sale/refund. Возвраты во входном
-- контракте положительные: net = продажи − возвраты, возврат относится к
-- своей дате. rx_net — line_amount со знаком (+sale/−refund) только для
-- строк с is_rx_snapshot = true. Средний чек = gross / число чеков продажи,
-- NULL при нулевом знаменателе.
with lines as (
    select
        c.sales_date,
        c.pharmacy_bk,
        c.currency,
        c.doc_type,
        c.receipt_bk,
        c.quantity,
        c.quantity * c.unit_price - c.line_discount as line_amount,
        c.is_rx_snapshot
    from {{ ref('dm_sale_line_current') }} c
    join {{ ref('dm_sales_scope') }} s
        on s.sales_date = c.sales_date
       and s.pharmacy_bk = c.pharmacy_bk
       and s.currency = c.currency
),
agg as (
    select
        sales_date,
        pharmacy_bk,
        currency,
        count(distinct if(doc_type = 'sale', receipt_bk)) as sale_receipt_count,
        count(distinct if(doc_type = 'refund', receipt_bk)) as refund_receipt_count,
        sum(if(doc_type = 'sale', line_amount, 0)) as gross_sales_amount,
        sum(if(doc_type = 'refund', line_amount, 0)) as refund_amount,
        sum(if(doc_type = 'sale', quantity, 0)) as sold_qty,
        sum(if(doc_type = 'refund', quantity, 0)) as returned_qty,
        sum(
            case
                when not is_rx_snapshot then 0
                when doc_type = 'sale' then line_amount
                else -line_amount
            end
        ) as rx_net_sales_amount
    from lines
    group by 1, 2, 3
)
select
    a.sales_date,
    a.pharmacy_bk,
    a.currency,
    p.pharmacy_name,
    p.region,
    p.city,
    a.sale_receipt_count,
    a.refund_receipt_count,
    cast(a.gross_sales_amount as decimal(38, 6)) as gross_sales_amount,
    cast(a.refund_amount as decimal(38, 6)) as refund_amount,
    cast(a.gross_sales_amount - a.refund_amount as decimal(38, 6)) as net_sales_amount,
    cast(a.sold_qty as decimal(38, 6)) as sold_qty,
    cast(a.returned_qty as decimal(38, 6)) as returned_qty,
    cast(a.sold_qty - a.returned_qty as decimal(38, 6)) as net_qty,
    cast(a.rx_net_sales_amount as decimal(38, 6)) as rx_net_sales_amount,
    cast(cast(a.gross_sales_amount as decimal(26, 10))
         / cast(nullif(a.sale_receipt_count, 0) as decimal(19, 0)) as decimal(38, 10)) as avg_sale_receipt
from agg a
join {{ ref('dm_pharmacy_current') }} p on p.pharmacy_bk = a.pharmacy_bk
