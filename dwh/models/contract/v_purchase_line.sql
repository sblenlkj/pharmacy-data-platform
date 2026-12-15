-- v_purchase_line: строки закупок. line_cost читается из факта, где
-- материализуется по формуле источника quantity * unit_cost (ДЗ-3:
-- хранимое значение делает DQ-проверку согласованности содержательной).
select
    purchase_bk,
    line_no,
    supplier_bk,
    dc_bk,
    sku,
    batch_bk,
    ordered_at,
    received_at,
    quantity,
    unit_cost,
    line_cost,
    currency
from {{ ref('fact_purchase_line') }}
