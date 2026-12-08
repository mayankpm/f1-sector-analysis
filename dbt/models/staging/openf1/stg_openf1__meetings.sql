-- One row per meeting (race weekend). round numbers the season's Grands Prix by date,
-- leaving out testing, so meetings join to Jolpica and FastF1 rounds.
with meetings as (
    {{ bronze_snapshot('openf1', 'meetings') }}
)
select
    meeting_key,
    year,
    meeting_name,
    meeting_official_name,
    {{ utc_ts('date_start') }} as date_start,
    circuit_key,
    circuit_short_name,
    country_name,
    location,
    case when meeting_name not ilike '%testing%' then
        row_number() over (partition by year, meeting_name not ilike '%testing%' order by date_start)
    end as round,
    _fetched_at
from meetings
where not coalesce(is_cancelled, false)
