{{ config(severity='warn') }}
-- Every resolved driver's acronym in the source agrees with Jolpica's code for them. A row
-- here is a match worth a look (a reserve in another driver's car, a changed code), not
-- necessarily a wrong one.
select session_id, source, source_key, source_acronym, jolpica_code, driver_id
from {{ ref('int_driver_xref') }}
where source <> 'jolpica' and source_acronym is distinct from jolpica_code
