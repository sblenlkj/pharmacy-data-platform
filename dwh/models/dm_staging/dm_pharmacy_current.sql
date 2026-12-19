{{ config(materialized='table', tags=['dm_prep_sales']) }}

-- Текущий срез атрибутов аптек (dim_pharmacy — SCD1, merge по pharmacy_bk):
-- изменение имени/региона/города обновляет затронутые ключи витрины продаж.
select
    p.pharmacy_bk,
    p.pharmacy_name,
    p.region,
    p.city
from {{ source('dds', 'dim_pharmacy') }} p

{% if var('dm_bootstrap_empty', false) %} where false {% endif %}
