{{ config(tags=['dm_contract_purchases']) }}

-- v_purchase_daily (contract_dm): отображение полей физической таблицы
-- datamart.purchase_daily для чекера. Пересчёт из DDS внутри представления
-- запрещён (условие ДЗ) — только отображение.
select
    purchase_date,
    supplier_bk,
    dc_bk,
    sku,
    currency,
    supplier_name,
    dc_name,
    sku_name,
    category,
    purchase_line_count,
    purchase_qty,
    purchase_amount,
    avg_unit_cost
from {{ ref('purchase_daily') }}
