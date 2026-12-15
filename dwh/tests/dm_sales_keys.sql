{{ config(tags=['dm_mart', 'dm_dq_sales']) }}

-- DQ продаж, ключи/NOT NULL: дубли зерна (date × pharmacy × currency),
-- NULL ключей и обязательных атрибутов аптек.
select sales_date, pharmacy_bk, currency, 'duplicate_grain_key' as violation
from {{ ref('dm_sales_candidate') }}
group by 1, 2, 3
having count(*) > 1
union all
select sales_date, pharmacy_bk, currency, 'null_sales_date' as violation
from {{ ref('dm_sales_candidate') }} where sales_date is null
union all
select sales_date, pharmacy_bk, currency, 'null_pharmacy_attr' as violation
from {{ ref('dm_sales_candidate') }}
where pharmacy_bk is null or pharmacy_name is null
   or region is null or city is null
