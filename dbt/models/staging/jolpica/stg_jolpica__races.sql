-- One row per Grand Prix in the Jolpica schedule, with its circuit and session dates.
with races as (
    {{ bronze_snapshot('jolpica', 'races') }}
)
select
    cast(season as integer) as year,
    cast(round as integer) as round,
    raceName as race_name,
    cast(date as date) as race_date,
    cast(date || ' ' || coalesce(replace(time, 'Z', ''), '00:00:00') as timestamp) as race_start_utc,
    Circuit_circuitId as circuit_id,
    Circuit_circuitName as circuit_name,
    Circuit_Location_locality as locality,
    Circuit_Location_country as country,
    cast(Circuit_Location_lat as double) as latitude,
    cast(Circuit_Location_long as double) as longitude,
    -- Session start times, for the sessions the weekend had (sprint weekends have SQ and S).
    {% for col, code in [('FirstPractice', 'fp1'), ('SecondPractice', 'fp2'), ('ThirdPractice', 'fp3'),
                         ('SprintQualifying', 'sq'), ('Sprint', 's'), ('Qualifying', 'q')] %}
    cast({{ col }}_date || ' ' || coalesce(replace({{ col }}_time, 'Z', ''), '00:00:00') as timestamp) as {{ code }}_start_utc,
    {% endfor %}
    url,
    _fetched_at
from races
