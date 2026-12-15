{{ config(tags=['dm_contract_sales']) }}

-- v_pharmacy_sales_daily (contract_dm): отображение полей физической
-- таблицы datamart.pharmacy_sales_daily для чекера. Только отображение.
select
    sales_date,
    pharmacy_bk,
    currency,
    pharmacy_name,
    region,
    city,
    sale_receipt_count,
    refund_receipt_count,
    gross_sales_amount,
    refund_amount,
    net_sales_amount,
    sold_qty,
    returned_qty,
    net_qty,
    rx_net_sales_amount,
    avg_sale_receipt
from {{ ref('pharmacy_sales_daily') }}
