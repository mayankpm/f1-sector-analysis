# Telemetry processing

OpenF1 car telemetry (speed, throttle, brake, gear, RPM, DRS) and car positions (x, y, z), each about 3.7 samples a second per car, aligned to laps and turned into per-lap features and mini-sectors in dbt (`dbt/models/marts/telemetry`).

## Aligning samples to laps: as-of joins

Telemetry, position and lap timing are three separate streams with their own timestamps; no sample has a lap number. `fact_telemetry` aligns them with two DuckDB `ASOF JOIN`s, which match each row to the latest row of another table at or before it, per car:

```sql
from car as c
asof left join loc as l
    on c.session_key = l.session_key and c.driver_number = l.driver_number and c.ts >= l.ts
...
asof left join laps as lp
    on w.session_key = lp.session_key and w.driver_number = lp.driver_number and w.ts >= lp.date_start
```

* each telemetry sample takes the car's latest **position** sample at or before it;
* and the **lap** that had started by then, kept only if that lap had not ended (start plus duration), so samples on the grid, in the pits after the flag or between timed laps get no lap;
* `distance_m`, the distance covered in the lap so far, is integrated from speed with the trapezoid rule.

An equality join cannot do this, since the timestamps never coincide. A range join on lap start and end can, and the benchmark below compares it with the as-of join.

## Per-lap features: `fct_lap_telemetry`

One row per lap with telemetry. Shares are time-weighted (each sample counts for the time since the previous one), since samples are not evenly spaced.

| Feature | Definition |
|---|---|
| `top_speed_kmh`, `min_speed_kmh`, `mean_speed_kmh` | Over the lap's samples, the mean time-weighted |
| `full_throttle_share` | Share of the lap's time at 98% throttle or more |
| `braking_share` | Share of the lap's time with the brake on |
| `braking_zones`, `braking_points_m` | Times the brake goes on, and the distance into the lap of each |
| `drs_open_share`, `drs_activations`, `drs_distance_m` | DRS open (codes 10, 12, 14): share of time, times opened, metres covered |
| `gear_changes` | Changes of gear |
| `lap_distance_m` | Integrated lap length |

Each row carries `lap_key` and `included` from `fact_lap`, so features can be filtered to the clean laps the pace comparisons use.

## Mini-sectors by distance: `fct_mini_sectors`

Each lap is cut into 25 pieces of equal distance. Distance is normalised by the lap's own integrated length, so boundary *k* sits at the same point of the track on every lap. The time a car crosses each boundary is interpolated between the samples either side of it, found with an as-of join on distance, so mini-sector times are not limited to the ~0.27 s spacing of the samples, and the 25 times add up to the lap time exactly. Each row also has the mini-sector's mean x and y.

`mini_sector_dominance` takes, per session and mini-sector, the driver with the fastest time through it on any clean lap, with its position: the data behind a track dominance map.

## Checked against known facts (2024 Bahrain race)

* **Lap length.** The integrated distance of clean laps has a median of 5,348 m against the official 5,412 m (1.2% short), from integrating whole-km/h speeds sampled at 3.7 Hz. Mini-sectors are cut on the normalised distance, so this does not move them.
* **Braking.** 8 braking zones a lap, at nearly the same distances every lap (Verstappen, laps 2 to 4: 573, 1,363, 1,768, 2,123, 2,534, 3,284, 3,941, 4,735 m, then 560, 1,373, ...).
* **DRS.** 26% of clean laps used DRS. Verstappen, who led from start to finish, never did; Gasly, in traffic all race, opened it 99 times in 46 laps.
* **Mini-sectors.** Every lap has 25, and they sum to the lap time to the microsecond.

## Partition pruning and performance

_Benchmarks on the full 2024 season are filled in once the backfill completes._

Bronze telemetry is partitioned `openf1/car_data/year=2024/session=9472/driver=1/`. Read with Hive partitioning, `session` and `driver` are columns, and a filter on them skips every file outside the partition before opening it. A filter on the data's own `session_key` column cannot do that: every file is opened to read its row-group statistics. `fact_telemetry` gets the pruning on incremental runs by reading the changed session keys at compile time and writing them into the query as constants (`changed_session_keys` in `macros/incremental.sql`), since DuckDB prunes partitions on constant filters, not on a subquery.

`benchmarks/telemetry_bench.py` measures both, each query in a fresh process: one session read three ways, a whole-season scan, and the dbt telemetry build from scratch and as an incremental no-op.
