-- One row per event and session in the FastF1 schedule. Event is the name without
-- " Grand Prix", as load.py names it.
with events as (
    {{ bronze_snapshot('fastf1', 'schedule') }}
),
sessions as (
    unpivot events
    on (Session1, Session1DateUtc) as s1, (Session2, Session2DateUtc) as s2,
       (Session3, Session3DateUtc) as s3, (Session4, Session4DateUtc) as s4,
       (Session5, Session5DateUtc) as s5
    into name slot value session_name, start_utc
)
select
    _year as year,
    RoundNumber as round,
    replace(EventName, ' Grand Prix', '') as event,
    EventName as event_name,
    OfficialEventName as official_event_name,
    Country as country,
    Location as location,
    EventFormat as event_format,
    cast(EventDate as date) as event_date,
    session_name,
    case session_name
        when 'Practice 1' then 'FP1' when 'Practice 2' then 'FP2' when 'Practice 3' then 'FP3'
        when 'Qualifying' then 'Q' when 'Sprint' then 'S' when 'Race' then 'R'
        when 'Sprint Qualifying' then 'SQ' when 'Sprint Shootout' then 'SQ'
    end as session_code,
    cast(start_utc as timestamp) as start_utc,
    _fetched_at
from sessions
where session_name is not null and session_name <> 'None'
