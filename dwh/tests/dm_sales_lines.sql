{{ config(tags=['dm_mart', 'dm_dq_sales']) }}

-- DQ продаж, вход кандидата (строки чеков среза): допустимый doc_type,
-- положительное количество, неотрицательные суммы строк, согласованность
-- заголовка чека (дата/аптека/тип/валюта не противоречат между строками).
select receipt_bk, line_no, 'invalid_doc_type' as violation
from {{ ref('dm_sale_line_current') }}
where doc_type not in ('sale', 'refund')
union all
select receipt_bk, line_no, 'quantity_not_positive' as violation
from {{ ref('dm_sale_line_current') }}
where quantity <= 0
union all
select receipt_bk, line_no, 'negative_line_amount' as violation
from {{ ref('dm_sale_line_current') }}
where quantity * unit_price - line_discount < 0
union all
select receipt_bk, min(line_no) as line_no, 'inconsistent_receipt_header' as violation
from {{ ref('dm_sale_line_current') }}
group by receipt_bk
having count(distinct sales_date) > 1
    or count(distinct pharmacy_bk) > 1
    or count(distinct doc_type) > 1
    or count(distinct currency) > 1
union all
select receipt_bk, line_no, 'null_required_input' as violation
from {{ source('dds','fact_sale_line') }} f
where receipt_dt is null or ((receipt_bk is null or line_no is null
   or pharmacy_bk is null or currency is null or doc_type is null
   or quantity is null or unit_price is null or line_discount is null or is_rx_snapshot is null)
   {{ dm_not_after('f.receipt_dt') }})
union all
select receipt_bk, line_no, 'duplicate_fact_key' as violation
from {{ ref('dm_sale_line_current') }}
group by 1,2 having count(*) > 1
union all
select c.receipt_bk, c.line_no, 'missing_pharmacy' as violation
from {{ ref('dm_sale_line_current') }} c
where not exists (
    select 1 from {{ ref('dm_pharmacy_current') }} p where p.pharmacy_bk = c.pharmacy_bk
)
