{{ config(materialized='incremental', unique_key='session_id', incremental_strategy='delete+insert',
          pre_hook="{{ delete_changed_sessions(ref('fact_lap')) }}") }}

-- One row per lap and sector.
with laps as (
    select f.lap_key, f.session_key, f.driver_key, f.session_id, f.included, f._version,
           c.S1, c.S2, c.S3, c.Imputed
    from {{ ref('fact_lap') }} as f
    join {{ ref('int_laps_cleaned') }} as c using (lap_key)
    {% if is_incremental() %}
    where f.session_id in (select session_id from {{ ref('fact_lap') }} {{ changed_sessions(ref('fact_lap')) }})
    {% endif %}
)
select
    lap_key, session_key, driver_key, session_id,
    sector,
    cast(right(sector, 1) as integer) as sector_number,
    sector_time,
    Imputed = sector as is_imputed,
    included,
    _version
from (unpivot laps on S1, S2, S3 into name sector value sector_time)
