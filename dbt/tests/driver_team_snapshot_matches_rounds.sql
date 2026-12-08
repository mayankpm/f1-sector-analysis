-- The replayed snapshot holds, at the start of every round it has covered, exactly the seat
-- each driver had: their team and car that weekend if they took part ('racing'), otherwise
-- their last team ('not_entered'). Recomputed here straight from the rounds; any row is a
-- mismatch.
with rounds as (
    select r.year * 100 + r.round as round_seq,
           least(r.fp1_start_utc, r.sq_start_utc, r.s_start_utc, r.q_start_utc, r.race_start_utc) as starts
    from {{ ref('stg_jolpica__races') }} as r
    where r.year * 100 + r.round in (select round_seq from {{ ref('int_driver_team_rounds') }})
      and r.year * 100 + r.round <= (select max(as_of_round) from {{ ref('snap_driver_team') }})
),
expected as (
    select c.round_seq, c.starts, t.driver_id,
           arg_max(t.team_id, t.round_seq) as team_id,
           arg_max(t.car_number, t.round_seq) as car_number,
           case when max(t.round_seq) = c.round_seq then 'racing' else 'not_entered' end as status
    from rounds as c
    join {{ ref('int_driver_team_rounds') }} as t on t.round_seq <= c.round_seq
    group by all
),
actual as (
    select c.round_seq, s.driver_id, s.team_id, s.car_number, s.status
    from rounds as c
    join {{ ref('snap_driver_team') }} as s
        on c.starts >= s.dbt_valid_from and (s.dbt_valid_to is null or c.starts < s.dbt_valid_to)
)
select coalesce(e.round_seq, a.round_seq) as round_seq, coalesce(e.driver_id, a.driver_id) as driver_id,
       e.team_id as expected_team, a.team_id as snapshot_team,
       e.car_number as expected_car, a.car_number as snapshot_car,
       e.status as expected_status, a.status as snapshot_status
from expected as e
full join actual as a using (round_seq, driver_id)
where e.team_id is distinct from a.team_id
   or e.car_number is distinct from a.car_number
   or e.status is distinct from a.status
