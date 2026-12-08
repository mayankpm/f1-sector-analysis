{{ config(materialized='incremental', unique_key='session_id', incremental_strategy='delete+insert',
          pre_hook="{{ delete_changed_sessions(ref('int_laps_cleaned')) }}") }}

-- One row per session and rebuilt column: how many laps had that value rebuilt, and how many
-- of those passed every rule and so reached a metric. The other half of the old cleaning_log.
select
    session_id, max(_version) as _version, Year, Event, Session,
    Imputed as ImputedColumn,
    count(*) as Laps,
    count(*) filter (Included) as LapsUsed
from {{ ref('int_laps_cleaned') }}
{% if is_incremental() %}
{{ changed_sessions(ref('int_laps_cleaned')) }} and Imputed <> ''
{% else %}
where Imputed <> ''
{% endif %}
group by session_id, Year, Event, Session, ImputedColumn
