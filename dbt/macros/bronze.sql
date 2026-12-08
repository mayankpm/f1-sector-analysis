{#
  Reading the bronze Parquet store.

  Every file is joined to the manifest (bronze/_meta/files.parquet) to get its partition keys
  and fetch time. Snapshot endpoints keep only each partition's latest file; append endpoints
  keep every file, since a partition is the union of its appends.
#}

{% macro bronze_root() %}{{ env_var('F1_BRONZE', '../bronze') }}{% endmacro %}

{# Every column a model reads is in the endpoint's data contract, which f1sector-ingest writes
   into every file (as a typed null when the source left it out), so no file lacks one. #}
{% macro bronze_files(src, endpoint, latest_only) %}
    {%- set relation = source(src, endpoint) -%}
    select
        f.* exclude (filename),
        m.year as _year,
        m.session as _session,
        m.driver as _driver,
        m.fetched_at as _fetched_at
    from {{ relation }} as f
    join (
        select path, year, session, driver, fetched_at
        from {{ source('bronze_meta', 'files') }}
        where source = '{{ src }}' and endpoint = '{{ endpoint }}'
        {%- if latest_only %}
        qualify row_number() over (partition by year, session, driver order by fetched_at desc) = 1
        {%- endif %}
    ) as m
        on regexp_extract(replace(f.filename, '\', '/'), '{{ src }}/{{ endpoint }}/.*$') = m.path
{% endmacro %}

{% macro bronze_snapshot(src, endpoint) %}{{ bronze_files(src, endpoint, true) }}{% endmacro %}
{% macro bronze_append(src, endpoint) %}{{ bronze_files(src, endpoint, false) }}{% endmacro %}
