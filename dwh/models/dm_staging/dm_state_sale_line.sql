{{ config(tags=['dm_state_sales']) }}

-- Стейт витрины продаж (часть 1): снимок строк чеков на момент успешной
-- публикации. Перестраивается checkpoint-задачей после публикации.
select
    receipt_bk,
    line_no,
    sales_date,
    pharmacy_bk,
    currency,
    doc_type,
    quantity,
    unit_price,
    line_discount,
    is_rx_snapshot
from {{ ref('dm_sale_line_current') }}
