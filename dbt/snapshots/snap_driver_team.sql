{% snapshot snap_driver_team %}
{{ config(
    unique_key='driver_id',
    strategy='check',
    check_cols=['team_id', 'car_number', 'status'],
    updated_at='updated_at',
) }}
-- Type 2 history of each driver's seat: a new row whenever their team, car number or racing
-- status changes, dated by the start of that weekend (see int_driver_team_as_of).
select * from {{ ref('int_driver_team_as_of') }}
{% endsnapshot %}
