{{ config(materialized='view') }}

-- The old mixed-grain cleaning_log, rebuilt from its two halves for the Tableau workbook and
-- the parity check against pandas. Summing Laps here double counts imputed laps; use
-- fct_cleaning_reasons and fct_imputations instead.
select Year, Event, Session, Reason, Laps
from {{ ref('fct_cleaning_reasons') }}
union all
select Year, Event, Session, 'imputed_' || ImputedColumn, Laps
from {{ ref('fct_imputations') }}
union all
select Year, Event, Session, 'imputed_' || ImputedColumn || '_used', LapsUsed
from {{ ref('fct_imputations') }}
where LapsUsed > 0
