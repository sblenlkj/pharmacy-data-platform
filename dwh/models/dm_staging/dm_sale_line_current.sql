{{ config(materialized='table', tags=['dm_prep_sales']) }}

-- Текущий снимок DDS для витрины продаж: значимые поля строк чеков
-- (business key receipt_bk + line_no) со срезом до бизнес-даты.
-- line_amount = quantity * unit_price − line_discount — формула источника,
-- в DDS не хранится. Rx — из snapshot позиции (is_rx_snapshot), не из
-- текущего каталога. Клиентские данные витрине не нужны.
select
    f.receipt_bk,
    f.line_no,
    {{ dm_day('f.receipt_dt') }} as sales_date,
    f.pharmacy_bk,
    f.currency,
    f.doc_type,
    f.quantity,
    f.unit_price,
    f.line_discount,
    f.is_rx_snapshot
from {{ source('dds', 'fact_sale_line') }} f
where true
  {{ dm_not_after('f.receipt_dt') }}
