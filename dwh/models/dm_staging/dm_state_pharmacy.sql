{{ config(tags=['dm_state_sales']) }}

-- Стейт витрины продаж (часть 2): снимок атрибутов аптек на момент
-- успешной публикации — изменение имени/региона/города затрагивает все
-- ключи аптеки на следующем запуске.
select
    pharmacy_bk,
    pharmacy_name,
    region,
    city
from {{ ref('dm_pharmacy_current') }}
