{#
  Incremental by session: a model rebuilds only the sessions whose input version (the latest
  fetch time of any bronze file feeding it) is newer than the version it last built. New
  sessions and late corrections, such as a re-published classification after a penalty, are
  both just a newer version. The models use delete+insert on session_id, so a rebuilt session
  replaces its old rows.
#}

{% macro _changed(versions) %}
    select v.session_id
    from (select session_id, max(_version) as _version from {{ versions }} group by all) as v
    left join (select session_id, max(_version) as _version from {{ this }} group by all) as t
        using (session_id)
    where t._version is null or v._version > t._version
{% endmacro %}

{# The filter in each model's select: only sessions that changed. #}
{% macro changed_sessions(versions) %}
    {%- if is_incremental() %}
    where session_id in ({{ _changed(versions) }})
    {%- endif %}
{% endmacro %}

{# Pre-hook: clear changed sessions first, so a session that now yields no rows (no imputed
   laps left, say) does not keep its old ones; delete+insert alone only replaces the keys it
   inserts. #}
{% macro delete_changed_sessions(versions) %}
    {%- if is_incremental() %}
    delete from {{ this }} where session_id in ({{ _changed(versions) }})
    {%- endif %}
{% endmacro %}

{# The OpenF1 session keys whose telemetry changed, read at compile time and returned as a
   list, so a model can filter its bronze scan with constants: DuckDB prunes Hive partitions
   on constant filters, not on a subquery. None on a full build (no filter). #}
{% macro changed_session_keys(versions) %}
    {%- if execute and is_incremental() -%}
        {%- set sql -%}
            select v.session_key
            from {{ versions }} as v
            left join (select session_id, max(_version) as _version from {{ this }} group by all) as t
                using (session_id)
            where t._version is null or v._version > t._version
        {%- endset -%}
        {{ return(run_query(sql).columns[0].values() | list) }}
    {%- endif -%}
    {{ return(none) }}
{% endmacro %}

{# where <column> in (<keys>), or nothing when keys is none (a full build). #}
{% macro session_filter(column, keys, keyword='where') -%}
    {%- if keys is not none %}{{ keyword }} {{ column }} in ({{ keys | join(', ') if keys else 'null' }}){% endif -%}
{%- endmacro %}

{% macro surrogate_key(columns) -%}
    md5(concat_ws('|', {% for c in columns %}coalesce(cast({{ c }} as varchar), '~'){% if not loop.last %}, {% endif %}{% endfor %}))
{%- endmacro %}

{# Schemas are used as named (staging, marts), not prefixed with the target schema. #}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {{ custom_schema_name if custom_schema_name else target.schema }}
{%- endmacro %}
