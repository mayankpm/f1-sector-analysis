-- Only known rule names (or '' for included laps). Ported from sql/tests.
select ExcludeReason, count(*) as laps
from {{ ref('int_laps_cleaned') }}
where ExcludeReason not in ('', 'deleted', 'not_counted', 'pit_in_out', 'track_status', 'standing_start',
                            'missing_timing', 'timing_mismatch', 'slow_lap', 'sector_outlier')
group by all
