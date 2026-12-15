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
