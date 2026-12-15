{{ config(tags=['dm_contract_purchases', 'dm_contract_delivery', 'dm_contract_sales']) }}

-- v_dds_readiness (contract_dm): готовность дней DDS для чекера —
-- dataset (purchases|deliveries|sales), business_date, status
-- (loading|ready), row_count (число фактов дня в DDS). Физическую таблицу
-- ctl.dds_readiness пишут загрузчик DDS и fixture-команда; сам сенсор
-- читает физический DDS и журнал загрузчика, а не это представление.
select
    dataset,
    business_date,
    status,
    row_count
from {{ source('dm_ctl', 'dds_readiness') }}
