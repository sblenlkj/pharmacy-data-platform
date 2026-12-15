{{ config(tags=['dm_contract_purchases', 'dm_contract_delivery', 'dm_contract_sales']) }}

-- v_refresh_log (contract_dm): журнал публикаций витрин для чекера —
-- одна строка на dag_id/run_id. Физическая таблица ctl.dm_refresh_log
-- пишется checkpoint-задачей DAG строго после успешной публикации.
select
    dag_id,
    run_id,
    batch_id,
    business_date,
    status,
    strategy,
    scope_json,
    rows_written
from {{ source('dm_ctl', 'dm_refresh_log') }}
