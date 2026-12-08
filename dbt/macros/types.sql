{# OpenF1 sends UTC times with a +00:00 suffix; as a naive TIMESTAMP they sort and ASOF-join
   without a time zone extension. #}
{% macro utc_ts(col) -%}
    cast(replace({{ col }}, '+00:00', '') as timestamp)
{%- endmacro %}

{# Jolpica times are text: "1:29.179" (lap or qualifying time) or "29.179". #}
{% macro lap_seconds(col) -%}
    case
        when {{ col }} is null or {{ col }} = '' then null
        when {{ col }} like '%:%' then round(cast(split_part({{ col }}, ':', 1) as double) * 60
                                             + cast(split_part({{ col }}, ':', 2) as double), 3)
        else cast({{ col }} as double)
    end
{%- endmacro %}

{# OpenF1 and Jolpica session names to the codes used everywhere else. #}
{% macro session_code(col) -%}
    case {{ col }}
        when 'Practice 1' then 'FP1' when 'Practice 2' then 'FP2' when 'Practice 3' then 'FP3'
        when 'Qualifying' then 'Q' when 'Sprint' then 'S' when 'Race' then 'R'
        when 'Sprint Qualifying' then 'SQ' when 'Sprint Shootout' then 'SQ'
    end
{%- endmacro %}
