-- Per session, how the three sources agree on laps: how many laps each has, how many have a
-- time in at least two sources, and how many of those match to the millisecond.
select
    session_id,
    any_value(session_code) as session_code,
    count(*) as laps,
    count(fastf1_s) as fastf1_timed,
    count(openf1_s) as openf1_timed,
    count(jolpica_s) as jolpica_timed,
    count(*) filter (result <> 'single_source') as compared,
    count(*) filter (result = 'match') as matched,
    count(*) filter (result = 'explained') as explained,
    count(*) filter (result = 'MISMATCH') as mismatched,
    -- Share of the laps compared that match, leaving out differences explained by definition.
    round(count(*) filter (result = 'match')
          / nullif(count(*) filter (result in ('match', 'MISMATCH')), 0), 4) as match_share,
    max(max_diff_s) as max_diff_s
from {{ ref('recon_laps_three_way') }}
group by session_id
