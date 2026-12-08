-- Three-way reconciliation at lap grain: the same lap as FastF1, OpenF1 and Jolpica each have
-- it, matched on session, resolved driver and lap number. Jolpica has race laps only, so
-- qualifying and sprint compare two sources. Only sessions every expected source has landed
-- are compared, so a session still being backfilled does not read as missing laps.
--
-- FastF1 and OpenF1 both record F1's live timing feed, independently; Jolpica's lap times come
-- from the official results service. Times are compared to the millisecond.
with fastf1 as (
    select l.session_id, x.driver_id, l.LapNumber as lap_number, round(l.LapTime, 3) as lap_time
    from {{ ref('stg_fastf1__laps') }} as l
    join {{ ref('int_driver_xref') }} as x
        on x.source = 'fastf1' and x.session_id = l.session_id and x.source_key = l.Driver
),
openf1 as (
    select l.session_id, x.driver_id, l.lap_number, round(l.lap_duration, 3) as lap_time
    from {{ ref('stg_openf1__laps') }} as l
    join {{ ref('int_driver_xref') }} as x
        on x.source = 'openf1' and x.session_id = l.session_id and x.source_key = l.driver_number::varchar
),
jolpica as (
    select session_id, driver_id, lap_number, round(lap_time_s, 3) as lap_time
    from {{ ref('stg_jolpica__laps') }}
),
sessions as (
    -- Sessions landed by FastF1 and OpenF1, and by Jolpica too when it is a race.
    select session_id
    from (select distinct session_id from fastf1) as f
    join (select distinct session_id from openf1) as o using (session_id)
    where session_id not like '%\_R' escape '\'
       or session_id in (select session_id from jolpica)
),
laps as (
    select session_id, driver_id, lap_number,
           f.lap_time as fastf1_s, o.lap_time as openf1_s, j.lap_time as jolpica_s
    from fastf1 as f
    full join openf1 as o using (session_id, driver_id, lap_number)
    full join jolpica as j using (session_id, driver_id, lap_number)
    where session_id in (select session_id from sessions)
)
select
    *,
    split_part(session_id, '_', 3) as session_code,
    (fastf1_s is not null)::int + (openf1_s is not null)::int + (jolpica_s is not null)::int as sources_with_time,
    greatest(abs(fastf1_s - openf1_s), abs(fastf1_s - jolpica_s), abs(openf1_s - jolpica_s)) as max_diff_s,
    case
        when (fastf1_s is not null)::int + (openf1_s is not null)::int + (jolpica_s is not null)::int < 2 then 'single_source'
        when coalesce(greatest(abs(fastf1_s - openf1_s), abs(fastf1_s - jolpica_s), abs(openf1_s - jolpica_s)), 0) <= 0.0015
            then 'match'
        -- The live feed has no lap 1 time in a race, so FastF1 copies Jolpica's; OpenF1 times
        -- lap 1 itself, from a different start reference. A difference there is by definition.
        when lap_number = 1 and split_part(session_id, '_', 3) in ('R', 'S')
             and (jolpica_s is null or abs(fastf1_s - jolpica_s) <= 0.0015) then 'explained'
        else 'MISMATCH'
    end as result,
    case when lap_number = 1 and split_part(session_id, '_', 3) in ('R', 'S')
              and abs(openf1_s - coalesce(jolpica_s, fastf1_s)) > 0.0015
         then 'lap 1: FastF1 takes the official time from Jolpica, OpenF1 times it from its own start reference'
    end as note
from laps
