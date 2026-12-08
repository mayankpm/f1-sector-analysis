-- One row per driver and classified session (race, sprint and qualifying), from Jolpica.
-- Each session partition is a snapshot: a re-published classification (a post-race penalty)
-- lands as a new file and replaces the old one here.
{% set kinds = [('results', 'R'), ('sprint', 'S'), ('qualifying', 'Q')] %}
with
{% for endpoint, code in kinds %}
{{ endpoint }} as (
    {{ bronze_snapshot('jolpica', endpoint) }}
),
{% endfor %}
unioned as (
    {% for endpoint, code in kinds %}
    select
        '{{ code }}' as session_code,
        *
    from {{ endpoint }}
    {% if not loop.last %}union all by name{% endif %}
    {% endfor %}
)
select
    _year || '_' || split_part(_session, '_', 1) || '_' || session_code as session_id,
    cast(season as integer) as year,
    cast(round as integer) as round,
    session_code,
    Driver_driverId as driver_id,
    Driver_code as driver_code,
    cast(Driver_permanentNumber as integer) as permanent_number,
    cast(number as integer) as car_number,
    Driver_givenName as given_name,
    Driver_familyName as family_name,
    cast(Driver_dateOfBirth as date) as date_of_birth,
    Driver_nationality as nationality,
    Constructor_constructorId as team_id,
    Constructor_name as team_name,
    Constructor_nationality as team_nationality,
    cast(position as integer) as position,
    positionText as position_text,
    status,
    cast(points as double) as points,
    cast(grid as integer) as grid,
    cast(laps as integer) as laps,
    cast(Time_millis as bigint) / 1000.0 as race_time_s,
    {{ lap_seconds('FastestLap_Time_time') }} as fastest_lap_s,
    cast(FastestLap_rank as integer) as fastest_lap_rank,
    {{ lap_seconds('Q1') }} as q1_s,
    {{ lap_seconds('Q2') }} as q2_s,
    {{ lap_seconds('Q3') }} as q3_s,
    _fetched_at
from unioned
