-- One row per driver, keyed by Jolpica's driverId, which stays the same across seasons while
-- car numbers and teams change.
select
    {{ surrogate_key(['driver_id']) }} as driver_key,
    driver_id,
    arg_max(driver_code, year * 100 + round) as abbreviation,
    arg_max(permanent_number, year * 100 + round) as permanent_number,
    any_value(given_name) as given_name,
    any_value(family_name) as family_name,
    any_value(given_name) || ' ' || any_value(family_name) as full_name,
    any_value(date_of_birth) as date_of_birth,
    any_value(nationality) as nationality,
    min(year) as first_season,
    max(year) as last_season
from {{ ref('stg_jolpica__results') }}
group by driver_id
