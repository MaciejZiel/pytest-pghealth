-- pghealth: nullable_unique_column
-- Written for pytest-pghealth; the partial-index test follows
-- indexes_with_null_values.sql of pg-index-health-sql
-- (https://github.com/mfvanek/pg-index-health-sql).

-- Multi-column unique indexes and constraints with a nullable key column.
-- NULL never equals NULL, so (tenant_id, email) with a NULL tenant_id accepts
-- any number of identical rows. Single-column unique indexes are skipped: an
-- optional unique value (many NULLs, no repeated non-NULL values) is usually
-- intended. Indexes created with NULLS NOT DISTINCT (PostgreSQL 15+) and
-- partial indexes whose predicate names the column are skipped as well.
-- So is a column whose NULLs another unique index takes care of: with
-- UNIQUE (country, tax_class_id), a unique index on (country)
-- WHERE tax_class_id IS NULL keeps the rows with NULL there unique too
-- (the usual way to do it before NULLS NOT DISTINCT). That index must have
-- only NOT NULL key columns, or be NULLS NOT DISTINCT.
select
    nsp.nspname::text as schema_name,
    tbl.relname::text as table_name,
    quote_ident(nsp.nspname) || '.' || quote_ident(tbl.relname) as table_ident,
    ic.relname::text as index_name,
    con.conname::text as constraint_name,
    array_agg(a.attname::text order by a.attnum) as nullable_columns,
    array_agg(quote_ident(a.attname) order by a.attnum) as nullable_column_idents
from
    pg_catalog.pg_index pi
    inner join pg_catalog.pg_class ic on ic.oid = pi.indexrelid
    inner join pg_catalog.pg_class tbl on tbl.oid = pi.indrelid
    inner join pg_catalog.pg_namespace nsp on nsp.oid = ic.relnamespace
    inner join pg_catalog.pg_attribute a
        on a.attrelid = pi.indrelid and
        a.attnum = any((string_to_array(pi.indkey::text, ' ')::int2[])[1:pi.indnkeyatts])
    left join pg_catalog.pg_constraint con on con.conindid = pi.indexrelid and con.contype = 'u'
where
    pi.indisunique and
    not pi.indisprimary and
    pi.indisvalid and
    pi.indnkeyatts > 1 and
    not {nulls_not_distinct} and
    not ic.relispartition and
    not a.attnotnull and
    (
        pi.indpred is null or
        /* the column name as a whole word: "id" does not match "tenant_id" */
        pg_get_expr(pi.indpred, pi.indrelid) !~
            ('\m' || regexp_replace(a.attname, '([^[:alnum:]_])', '\\\1', 'g') || '\M')
    ) and
    not exists (
        /* a unique index on some of the other columns, for the rows where
           this one is NULL */
        select 1
        from pg_catalog.pg_index other
        where
            other.indrelid = pi.indrelid and
            other.indexrelid <> pi.indexrelid and
            other.indisunique and
            other.indisvalid and
            other.indexprs is null and
            pg_get_expr(other.indpred, other.indrelid) = '(' || quote_ident(a.attname) || ' IS NULL)' and
            (string_to_array(other.indkey::text, ' ')::int2[])[1:other.indnkeyatts] <@
                (string_to_array(pi.indkey::text, ' ')::int2[])[1:pi.indnkeyatts] and
            not a.attnum = any((string_to_array(other.indkey::text, ' ')::int2[])[1:other.indnkeyatts]) and
            (
                {other_nulls_not_distinct} or
                not exists (
                    select 1 from pg_catalog.pg_attribute oa
                    where
                        oa.attrelid = other.indrelid and
                        oa.attnum = any((string_to_array(other.indkey::text, ' ')::int2[])[1:other.indnkeyatts]) and
                        not oa.attnotnull
                )
            )
    ) and
    {schema_filter} and
    not exists (
        select 1 from pg_catalog.pg_depend d
        where d.classid = 'pg_catalog.pg_class'::regclass and d.objid = tbl.oid and d.deptype = 'e'
    )
group by nsp.nspname, tbl.relname, ic.relname, con.conname
order by schema_name, table_name, index_name;
