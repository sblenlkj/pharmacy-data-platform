{{ config(tags=['dm_contract_purchases', 'dm_contract_delivery', 'dm_contract_sales']) }}

-- v_dq_results (contract_dm): результаты DQ-проверок кандидата до
-- публикации (бонус +2). Физическую таблицу ctl.dm_dq_results пишет
-- DQ-задача DAG; публикация блокируется при fail.
select
    dag_id,
    run_id,
    check_id,
    status,
    violation_count,
    sample_keys
from {{ source('dm_ctl', 'dm_dq_results') }}
