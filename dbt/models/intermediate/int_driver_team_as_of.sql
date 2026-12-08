{{ config(materialized='ephemeral') }}

-- The input to the driver-team snapshot: every driver seen so far, as of one round
-- (var as_of, yyyyrr). A driver in that round is 'racing' with that weekend's team and car;
-- a driver not in it is 'not_entered', with their last team. updated_at is the start of the
-- weekend's first session, so the snapshot's validity dates are real dates, not the time the
-- snapshot ran, and every session of the weekend falls inside its row.
--
-- dbt snapshots record one state per run, so the history is built by replaying rounds in
-- order: f1sector-dbt build does this, and so does the Dagster pipeline, one round at a time.
with rounds as (
    select * from {{ ref('int_driver_team_rounds') }}
    where round_seq <= {{ var('as_of', 999999) }}
),
current_round as (
    select max(round_seq) as round_seq from rounds
),
latest as (
    select * from rounds
    qualify row_number() over (partition by driver_id order by round_seq desc) = 1
)
select
    l.driver_id,
    l.team_id,
    l.car_number,
    case when l.round_seq = c.round_seq then 'racing' else 'not_entered' end as status,
    least(r.fp1_start_utc, r.sq_start_utc, r.s_start_utc, r.q_start_utc, r.race_start_utc) as updated_at,
    c.round_seq as as_of_round
from latest as l
cross join current_round as c
join {{ ref('stg_jolpica__races') }} as r on r.year * 100 + r.round = c.round_seq
