-- pghealth: foreign_key_without_index
-- Ported from pg-index-health-sql, sql/foreign_keys_without_index.sql
-- (https://github.com/mfvanek/pg-index-health-sql, commit 8d8b71f).
-- Copyright (c) 2019-2026. Ivan Vakhrushev and others.
-- Licensed under the Apache License 2.0 (LICENSES/Apache-2.0.txt).
-- Modified for pytest-pghealth: several schemas, quoted identifiers
-- in the output, extension objects skipped, an index counts only when the
-- foreign key's columns are its leading key columns (in any order), and a
-- partial index counts only when its predicate is IS NOT NULL on them.

-- Foreign keys with no index on the referencing columns. Deleting or updating
-- a row of the referenced table then scans the whole referencing table.
-- Invalid indexes do not count, nor do partial indexes, except one whose
-- predicate is IS NOT NULL on some of the foreign key's columns
-- (WHERE parent_id IS NOT NULL): the lookups a foreign key makes compare
-- every one of its columns with =, which implies that they are not NULL, so
-- the planner can use that index for each of them.
select
    nsp.nspname::text as schema_name,
    tbl.relname::text as table_name,
    quote_ident(nsp.nspname) || '.' || quote_ident(tbl.relname) as table_ident,
    tbl.relkind::text as table_kind,
    c.conname::text as constraint_name,
    c.confrelid::regclass::text as referenced_table,
    array_agg(col.attname::text order by u.attposition) as columns,
    array_agg(quote_ident(col.attname) order by u.attposition) as column_idents
from
    pg_catalog.pg_constraint c
    inner join pg_catalog.pg_class tbl on tbl.oid = c.conrelid
    inner join pg_catalog.pg_namespace nsp on nsp.oid = tbl.relnamespace
    inner join lateral unnest(c.conkey) with ordinality u(attnum, attposition) on true
    inner join pg_catalog.pg_attribute col on col.attrelid = c.conrelid and col.attnum = u.attnum
where
    c.contype = 'f' and
    c.conparentid = 0 and c.coninhcount = 0 and /* not a constraint inherited by a partition */
    {schema_filter} and
    not exists (
        select 1 from pg_catalog.pg_depend d
        where d.classid = 'pg_catalog.pg_class'::regclass and d.objid = tbl.oid and d.deptype = 'e'
    ) and
    not exists (
        select 1
        from pg_catalog.pg_index pi
        where
            pi.indrelid = c.conrelid and
            pi.indisvalid and
            (
                pi.indpred is null or
                /* WHERE (a IS NOT NULL) or ((a IS NOT NULL) AND (b IS NOT NULL)),
                   as pg_get_expr prints it, on the foreign key's columns;
                   anything else does not count */
                not exists (
                    select 1
                    from regexp_split_to_table(
                        regexp_replace(pg_get_expr(pi.indpred, pi.indrelid), '^\((\(.*\))\)$', '\1'),
                        ' AND '
                    ) as part
                    where part not in (
                        select '(' || quote_ident(fk_col.attname) || ' IS NOT NULL)'
                        from pg_catalog.pg_attribute fk_col
                        where fk_col.attrelid = c.conrelid and fk_col.attnum = any(c.conkey)
                    )
                )
            ) and
            pi.indnkeyatts >= cardinality(c.conkey) and
            /* the foreign key's columns are the index's leading key columns */
            (string_to_array(pi.indkey::text, ' ')::int2[])[1:cardinality(c.conkey)] @> c.conkey and
            (string_to_array(pi.indkey::text, ' ')::int2[])[1:cardinality(c.conkey)] <@ c.conkey
    )
group by nsp.nspname, tbl.relname, tbl.relkind, c.conname, c.confrelid, c.oid
order by schema_name, table_name, constraint_name;
