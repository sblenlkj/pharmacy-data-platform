{{ config(
    materialized='incremental',
    incremental_strategy='dm_delete_insert',
    unique_key=['sales_date', 'pharmacy_bk', 'currency'],
    properties={'partitioning': "ARRAY['month(sales_date)']"},
    tags=['dm_publish_sales']
) }}

-- Физическая витрина продаж и возвратов
-- (iceberg.datamart.pharmacy_sales_daily): delete/insert по затронутым
-- составным ключам. Первый запуск — CTAS полной истории из кандидата;
-- далее стратегия dm_delete_insert (macros/dm.sql): DELETE старых и новых
-- ключей скоупа + INSERT кандидата. MERGE не используется (запрещён
-- заданием). Повтор после сбоя идемпотентен по тому же скоупу.
-- depends_on: {{ ref('dm_sales_scope') }}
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
from {{ ref('dm_sales_candidate') }}
