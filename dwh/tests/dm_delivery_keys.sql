{{ config(tags=['dm_mart', 'dm_dq_delivery']) }}

-- DQ доставки, ключи/NOT NULL: дубли зерна (date × dc × pharmacy), NULL
-- ключей кандидата.
select delivery_date, dc_bk, pharmacy_bk, 'duplicate_grain_key' as violation
from {{ ref('dm_delivery_candidate') }}
group by 1, 2, 3
having count(*) > 1
union all
select delivery_date, dc_bk, pharmacy_bk, 'null_delivery_date' as violation
from {{ ref('dm_delivery_candidate') }} where delivery_date is null
union all
select delivery_date, dc_bk, pharmacy_bk, 'null_dc_bk' as violation
from {{ ref('dm_delivery_candidate') }} where dc_bk is null
union all
select delivery_date, dc_bk, pharmacy_bk, 'null_pharmacy_bk' as violation
from {{ ref('dm_delivery_candidate') }} where pharmacy_bk is null
