# Data model

How the tables relate, what one row of each represents, and how drivers, teams and sessions are kept consistent across three sources and over time. The star schema below is built by the dbt project ([DBT.md](DBT.md)) from the bronze store ([INGESTION.md](INGESTION.md)).

## Star schema

```mermaid
erDiagram
    DIM_EVENT ||--o{ DIM_SESSION : has
    DIM_SESSION ||--o{ FACT_LAP : contains
    DIM_DRIVER ||--o{ FACT_LAP : drove
    DIM_DRIVER ||--o{ DIM_DRIVER_TEAM : "seat over time"
    DIM_TEAM ||--o{ DIM_DRIVER_TEAM : employs
    DIM_DRIVER_TEAM ||--o{ FACT_LAP : "seat when driven"
    FACT_LAP ||--|{ FACT_LAP_SECTOR : "split into"
    DIM_SESSION ||--o{ FACT_RESULT : classified
    DIM_DRIVER ||--o{ FACT_RESULT : finished
    DIM_DRIVER_TEAM ||--o{ FACT_RESULT : "seat when classified"
    DIM_SESSION ||--o{ FACT_TELEMETRY : recorded
    DIM_DRIVER ||--o{ FACT_TELEMETRY : "car of"

    DIM_EVENT {
        varchar event_key PK "hash of year, round"
        int year
        int round
        varchar event "Bahrain"
        varchar event_name "Bahrain Grand Prix"
        date event_date
        varchar circuit_id
        varchar event_format
        bigint openf1_meeting_key
    }
    DIM_SESSION {
        varchar session_key PK "hash of year, round, code"
        varchar event_key FK
        varchar session_id "2024_01_R"
        varchar session_code "FP1..FP3, SQ, S, Q, R"
        varchar session_type "practice, qualifying, race"
        timestamp start_utc
        timestamp end_utc
        bigint openf1_session_key
    }
    DIM_DRIVER {
        varchar driver_key PK "hash of driver_id"
        varchar driver_id "max_verstappen"
        varchar abbreviation
        int permanent_number
        varchar full_name
        date date_of_birth
    }
    DIM_TEAM {
        varchar team_key PK "hash of team_id"
        varchar team_id "red_bull"
        varchar team_name
        varchar_list fastf1_names
        varchar_list openf1_names
    }
    DIM_DRIVER_TEAM {
        varchar driver_team_key PK
        varchar driver_key FK
        varchar team_key FK
        int car_number
        varchar status "racing, not_entered"
        timestamp valid_from
        timestamp valid_to "null while current"
        boolean is_current
    }
    FACT_LAP {
        varchar lap_key PK
        varchar session_key FK
        varchar driver_key FK
        varchar driver_team_key FK
        int lap_number
        double stint
        varchar compound
        double lap_time
        varchar exclude_reason
        boolean included
    }
    FACT_LAP_SECTOR {
        varchar lap_key FK
        varchar sector PK
        double sector_time
        boolean is_imputed
    }
    FACT_RESULT {
        varchar session_key FK
        varchar driver_key FK
        varchar driver_team_key FK
        int position
        varchar status
        double points
        int laps_completed
        double official_best_s
    }
    FACT_TELEMETRY {
        varchar session_key FK
        varchar driver_key FK
        timestamp ts
        int lap_number
        double distance_m
        int speed
        int throttle
        boolean brake
        int drs
        double x
        double y
    }
```

| Table | Grain (one row is) | Key | Source |
|---|---|---|---|
| `dim_event` | one Grand Prix | (year, round) | Jolpica schedule, with FastF1 and OpenF1 names and ids |
| `dim_session` | one session of a weekend | (year, round, session code) | Jolpica schedule, OpenF1 session ids and end times |
| `dim_driver` | one driver, across seasons | Jolpica `driverId` | Jolpica classifications |
| `dim_team` | one team (constructor), across seasons | Jolpica `constructorId` | Jolpica, with the names FastF1 and OpenF1 use |
| `dim_driver_team` | one driver's seat for a stretch of time | (driver, valid_from) | dbt snapshot of the classifications, replayed round by round |
| `fact_lap` | one lap by one driver in one session | (session, driver, lap number) | FastF1 laps, cleaned |
| `fact_lap_sector` | one sector of one lap | (lap, sector) | FastF1 laps |
| `fact_result` | one driver's classification in one session | (session, driver) | Jolpica race, sprint and qualifying results |
| `fact_telemetry` | one telemetry sample | (session, driver, timestamp) | OpenF1 car data, as-of joined to position and lap ([TELEMETRY.md](TELEMETRY.md)) |
| `fct_cleaning_reasons` | one session and exclusion reason | (session, reason) | `fact_lap` |
| `fct_imputations` | one session and rebuilt column | (session, column) | `fact_lap` |

Every key in the table is tested (`unique`, `not_null`, or `unique_combination` for multi-column grains), and every foreign key has a `relationships` test.

## What the first model got wrong, and the fix

The first warehouse and the CSVs used wide tables joined on natural keys. Its weak points, and what replaced them:

1. **Team was stored on every lap.** A driver's team is a fact about the driver at a point in the season. Now it lives in `dim_driver_team`, and a lap points at the seat that was valid when it was driven.
2. **No dates or round numbers.** Events were identified by name, so `ORDER BY Event` was alphabetical. `dim_event` and `dim_session` carry year, round, dates and start times.
3. **Natural keys that change.** Event names change (Brazilian became São Paulo in 2021) and car numbers change (Verstappen raced as 33, then 1). Events are keyed on (year, round), drivers on Jolpica's `driverId`, teams on its `constructorId`; names and numbers are attributes.
4. **Mixed grain in `cleaning_log`.** Lap counts per exclusion reason and imputation counts shared a column, so summing it double counted. It is now two facts: `fct_cleaning_reasons` (sums to the session's lap count) and `fct_imputations` (laps rebuilt and laps used, per column). The old shape is still available as the `cleaning_log` view for the Tableau workbook and the parity check.

## Entity resolution across sources

Each source names a driver differently, and none of the names are stable:

| Source | Driver identifier | Stable? |
|---|---|---|
| Jolpica | `driverId` (`max_verstappen`) | Yes: the key everywhere |
| FastF1 | abbreviation (`VER`) | No: codes are reused across eras; FastF1's classification carries the Jolpica id, which is used |
| OpenF1 | car number (`1`) | No: numbers change with titles and are reused; a reserve can take another driver's car |

`int_driver_xref` maps every (session, source, identifier) to a `driver_id` and records how:

* Jolpica: identity.
* FastF1: the Jolpica id in FastF1's own classification.
* OpenF1: the **car number at that race weekend** in Jolpica's classification, never per season; for a car not classified that weekend, the acronym within the season.

Each match also keeps both sources' acronyms, and a warning-level test lists any that disagree. Teams resolve the same way: Jolpica's `constructorId` is the key, FastF1's classification carries it, and OpenF1's team names are tied to it through the resolved driver (`dim_team.openf1_names`: Jolpica's "RB F1 Team" is "RB" in OpenF1).

## Type 2 history of driver seats

`dim_driver_team` comes from a dbt snapshot, `snap_driver_team`, with the `check` strategy on (team, car number, status) and `updated_at` set to the start of the weekend's first session. So every row is dated by when the change happened on track, not when the snapshot ran, and every session of a weekend falls inside its row.

A snapshot records its input's state once per run, so history needs one run per round. `f1sector-dbt build` (and the Dagster pipeline) replays it: for each round not yet recorded, in order, it runs `dbt snapshot --vars '{as_of: yyyyrr}'`. The input is every driver seen so far: `racing` with that weekend's team and car if they took part, otherwise `not_entered` with their last team. The singular test `driver_team_snapshot_matches_rounds` recomputes every driver's seat at the start of every round from the classifications and compares it with the snapshot.

### Checked against the 2024 driver changes

| Driver | History in `dim_driver_team` | What happened |
|---|---|---|
| Bearman | Ferrari from Saudi Arabia until Australia; Haas at Azerbaijan, then at São Paulo; `not_entered` in between | Stood in for Sainz (appendicitis), then twice for Magnussen (first during his race ban at Baku) |
| Sainz | Ferrari; `not_entered` for Saudi Arabia only | Appendicitis |
| Sargeant | Williams; `not_entered` in Australia, back from Japan, `not_entered` from Italy | Gave his car to Albon in Australia; replaced from Monza |
| Colapinto | Williams from Italy | Replaced Sargeant |
| Ricciardo | RB until the United States GP | Replaced by Lawson |
| Lawson | RB from the United States GP | |
| Ocon | Alpine until Abu Dhabi | Released for the last race |
| Doohan | Alpine at Abu Dhabi | Replaced Ocon |

Every lap and result joins to the seat valid at its session's start, so Bearman's Saudi laps are Ferrari laps and his Baku laps are Haas laps, with no team stored on the lap.

## The same problem in People Analytics

| F1 | HR data |
|---|---|
| Driver | Employee |
| Team | Department, team or manager |
| `dim_driver_team` with `valid_from` / `valid_to` | Effective-dated job history: an employee's department, title, level and manager over time (Type 2) |
| Lap, result | Events and snapshots: hires, promotions, transfers, exits, monthly headcount |
| Deleted lap, found later | Backdated change, such as a termination entered two weeks after it took effect |
| Reconciling against the official classification | Reconciling HRIS headcount against payroll |
| Stable `driver_id`, not number or name | Stable employee id, not email or name, which change |
| Resolving car numbers per weekend, not per season | Resolving badge or login ids as of the event date, since they are reissued |

With history kept as Type 2 rows, questions like "what was attrition in Engineering last quarter" or "were promotion rates similar across groups" have one correct answer. If a transfer overwrites the department instead, those answers silently change.
