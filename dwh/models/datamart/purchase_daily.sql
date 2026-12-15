{{ config(
    materialized='table',
    properties={'partitioning': "ARRAY['month(purchase_date)']"},
    tags=['dm_publish_purchases']
) }}

-- Физическая витрина закупок (iceberg.datamart.purchase_daily):
-- ежедневный полный пересчёт. materialization=table — каждая публикация
-- полностью пересобирает Iceberg-версию таблицы из кандидата (подготовка
-- отделена от публикации и сохраняется для retry). BI читает эту таблицу,
-- не contract_dm.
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
from {{ ref('dm_purchase_candidate') }}
