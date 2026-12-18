"""Each check against real PostgreSQL: what it finds, what it leaves alone,
and that its suggested fix makes the finding go away."""

import pytest
from sqlalchemy.exc import DBAPIError

from pytest_pghealth import CHECKS, run_checks


def test_foreign_key_without_index(schema):
    schema.sql(
        "create table parent (id bigint primary key)",
        "create table child (id bigint primary key, parent_id bigint references parent)",
        # covered: the index's leading columns are the key's, in any order
        "create table p2 (a int, b int, primary key (a, b))",
        "create table c2 (id int primary key, a int, b int, c int, foreign key (a, b) references p2)",
        "create index on c2 (b, a, c)",
        # not covered: partial index, key column second, key column only in INCLUDE
        "create table c3 (id int primary key, parent_id bigint references parent)",
        "create index on c3 (parent_id) where parent_id > 0",
        "create table c4 (id int primary key, x int, parent_id bigint references parent)",
        "create index on c4 (x, parent_id)",
        "create table c5 (id int primary key, x int, parent_id bigint references parent)",
        "create index on c5 (x) include (parent_id)",
    )
    assert schema.targets("foreign_key_without_index") == [
        "c3.c3_parent_id_fkey",
        "c4.c4_parent_id_fkey",
        "c5.c5_parent_id_fkey",
        "child.child_parent_id_fkey",
    ]
    fix = next(
        f.fix for f in schema.check("foreign_key_without_index") if f.table == "child"
    )
    assert fix == (f"CREATE INDEX CONCURRENTLY ON {schema.name}.child (parent_id);")
    schema.apply_all("foreign_key_without_index")


def test_foreign_key_with_an_is_not_null_partial_index(schema):
    schema.sql(
        "create table parent (id bigint primary key)",
        "create table p2 (a int, b int, primary key (a, b))",
        # covered: the predicate is IS NOT NULL on the key's columns
        "create table c1 (id int primary key, parent_id bigint references parent)",
        "create index c1_parent on c1 (parent_id) where parent_id is not null",
        "create table c2 (id int primary key, a int, b int, foreign key (a, b) references p2)",
        "create index on c2 (a, b) where a is not null and b is not null",
        "create table c3 (id int primary key, a int, b int, foreign key (a, b) references p2)",
        "create index on c3 (b, a) where b is not null",
        'create table "C 4" (id int primary key, "Parent Id" bigint references parent)',
        'create index on "C 4" ("Parent Id") where "Parent Id" is not null',
        # not covered: another column's IS NOT NULL, OR, or another condition
        "create table c5 (id int primary key, x int, parent_id bigint references parent)",
        "create index on c5 (parent_id) where x is not null",
        "create table c6 (id int primary key, a int, b int, foreign key (a, b) references p2)",
        "create index on c6 (a, b) where a is not null or b is not null",
        "create table c7 (id int primary key, x int, parent_id bigint references parent)",
        "create index on c7 (parent_id) where parent_id is not null and x > 0",
    )
    assert schema.targets("foreign_key_without_index") == [
        "c5.c5_parent_id_fkey",
        "c6.c6_a_b_fkey",
        "c7.c7_parent_id_fkey",
    ]
    # the planner uses such an index for the lookup a delete in parent makes
    plan = schema.sql(
        "set enable_seqscan = off",
        "explain select 1 from only c1 x where 42 operator(pg_catalog.=) parent_id"
        " for key share of x",
    )
    assert "c1_parent" in "\n".join(str(row[0]) for row in plan)


def test_foreign_key_on_partitioned_table(schema):
    schema.sql(
        "create table sensor (id bigint primary key)",
        "create table reading (sensor_id bigint references sensor, ts date not null)"
        " partition by range (ts)",
        "create table reading_2026 partition of reading"
        " for values from ('2026-01-01') to ('2027-01-01')",
    )
    # reported once, on the partitioned table, not on each partition
    assert schema.targets("foreign_key_without_index") == [
        "reading.reading_sensor_id_fkey"
    ]
    schema.apply_all("foreign_key_without_index")


def test_quoted_identifiers(schema):
    schema.sql(
        'create table "Parent" (id int primary key)',
        'create table "Order Items" (id int primary key, "Parent Id" int references "Parent")',
        'create table "user" (name text)',
    )
    assert schema.targets("foreign_key_without_index") == [
        "Order Items.Order Items_Parent Id_fkey"
    ]
    (finding,) = schema.check("foreign_key_without_index")
    assert f'ON {schema.name}."Order Items" ("Parent Id");' in finding.fix
    schema.apply_all("foreign_key_without_index")
    schema.apply_all("table_without_primary_key")


def test_duplicate_index(schema):
    schema.sql(
        "create table t (id int primary key, a int, b int, c text)",
        "create index t_a_1 on t (a)",
        "create index t_a_2 on t (a)",
        # a plain index next to a unique constraint's: the plain one goes
        "alter table t add constraint t_b_key unique (b)",
        "create index t_b_idx on t (b)",
        # not duplicates: other predicate, other operator class, other order
        "create index t_c_1 on t (c)",
        "create index t_c_2 on t (c) where c is not null",
        "create index t_c_3 on t (c text_pattern_ops)",
        "create index t_c_4 on t (c desc)",
    )
    assert schema.targets("duplicate_index") == ["t.t_a_2", "t.t_b_idx"]
    messages = {f.object: f.message for f in schema.check("duplicate_index")}
    assert "identical to t_a_1" in messages["t_a_2"]
    assert "identical to t_b_key" in messages["t_b_idx"]
    schema.apply_all("duplicate_index")


def test_duplicate_unique_constraints(schema):
    schema.sql(
        "create table u (id int primary key, a int)",
        "alter table u add constraint u_a_key1 unique (a)",
        "alter table u add constraint u_a_key2 unique (a)",
    )
    (finding,) = schema.check("duplicate_index")
    assert finding.object == "u_a_key2"
    assert finding.fix == f"ALTER TABLE {schema.name}.u DROP CONSTRAINT u_a_key2;"
    schema.apply_all("duplicate_index")


def test_overlapping_index(schema):
    schema.sql(
        "create table o (id int primary key, a int, b int, c text)",
        "create index o_a on o (a)",
        "create index o_a_b on o (a, b)",
        # a unique index is never the redundant one
        "create unique index o_b_u on o (b)",
        "create index o_b_c on o (b, c)",
        # different sort order or predicate
        "create index o_c_desc on o (c desc)",
        "create index o_c_a on o (c, a)",
        "create index o_b_partial on o (b) where a > 0",
        # the primary key's index next to (id, a)
        "create index o_id_a on o (id, a)",
    )
    (finding,) = schema.check("overlapping_index")
    assert finding.object == "o_a"
    assert "prefix of o_a_b" in finding.message
    assert "foreign key" not in finding.message
    schema.apply_all("overlapping_index")


def test_invalid_index(schema):
    schema.sql(
        "create table inv (id int primary key, v int)",
        "insert into inv values (1, 1), (2, 1)",
    )
    with pytest.raises(DBAPIError):
        schema.sql("create unique index concurrently inv_v_key on inv (v)")
    (finding,) = schema.check("invalid_index")
    assert finding.object == "inv_v_key"
    assert finding.fix == f"REINDEX INDEX CONCURRENTLY {schema.name}.inv_v_key;"
    schema.sql("delete from inv where id = 2")
    schema.apply_all("invalid_index")


def test_table_without_primary_key(schema):
    schema.sql(
        "create table nopk (a int)",
        "create table nopk_u (code text not null)",
        "create unique index nopk_u_code on nopk_u (code)",
        "create table withpk (id int primary key)",
        "create table part (id int, ts date not null) partition by range (ts)",
        "create table part_1 partition of part for values from ('2026-01-01') to ('2027-01-01')",
    )
    assert schema.targets("table_without_primary_key") == ["nopk", "nopk_u", "part"]
    fixes = {f.table: f.fix for f in schema.check("table_without_primary_key")}
    assert fixes["nopk_u"] == (
        f"ALTER TABLE {schema.name}.nopk_u ADD PRIMARY KEY USING INDEX nopk_u_code;"
    )
    assert "RANGE (ts)" in fixes["part"]
    for finding in schema.check("table_without_primary_key"):
        if finding.table != "part":
            schema.apply(finding)
    assert schema.targets("table_without_primary_key") == ["part"]


def test_int4_primary_key(schema):
    schema.sql(
        "create table s1 (id serial primary key)",
        "create table s2 (id int generated always as identity primary key)",
        "create table s3 (id bigserial primary key)",
        "create table s4 (id int primary key)",
        "create table s5 (id smallserial primary key)",
    )
    assert schema.targets("int4_primary_key") == ["s1.id", "s2.id", "s5.id"]
    schema.apply_all("int4_primary_key")
    # the fixes widen the sequences too, identity ones included
    types = schema.sql(
        "select format_type(seqtypid, null) from pg_sequence"
        " where seqrelid in ('s1_id_seq'::regclass, 's2_id_seq'::regclass, 's5_id_seq'::regclass)"
    )
    assert types == [("bigint",)] * 3


def test_sequence_near_overflow(schema):
    schema.sql(
        "create table so (id serial primary key)",
        "select setval('so_id_seq', 2000000000)",
        "create sequence standalone as smallint",
        "select setval('standalone', 30000)",
        "create sequence fine_seq",
        "create sequence used_seq",
        "select setval('used_seq', 1000)",
    )
    assert schema.targets("sequence_near_overflow") == ["so.so_id_seq", "standalone"]
    messages = {f.target: f.message for f in schema.check("sequence_near_overflow")}
    assert "6.87% of its range left" in messages[f"{schema.name}.so.so_id_seq"]
    assert schema.targets("sequence_near_overflow", sequence_remaining_percent=5) == []
    schema.apply_all("sequence_near_overflow")


def test_foreign_key_type_mismatch(schema):
    schema.sql(
        "create table fp (id bigint primary key, code varchar(10) unique)",
        "create table fc (id int primary key, fp_id int references fp (id),"
        " code varchar(20) references fp (code))",
        "create table ok (id int primary key, fp_id bigint references fp (id))",
    )
    assert schema.targets("foreign_key_type_mismatch") == [
        "fc.fc_code_fkey.code",
        "fc.fc_fp_id_fkey.fp_id",
    ]
    fixes = sorted(f.fix for f in schema.check("foreign_key_type_mismatch"))
    assert fixes[0].endswith("ALTER COLUMN code TYPE character varying(10);")
    assert fixes[1].endswith("ALTER COLUMN fp_id TYPE bigint;")
    schema.apply_all("foreign_key_type_mismatch")


def test_nullable_unique_column(schema):
    schema.sql(
        "create table nu (id int primary key, tenant_id int, email text not null,"
        " code text, unique (tenant_id, email))",
        # single-column: an optional unique value, not reported
        "create unique index nu_code on nu (code)",
        # the predicate excludes the NULLs
        "create unique index nu_partial on nu (tenant_id, code)"
        " where tenant_id is not null and code is not null",
    )
    if schema.server_version_num() >= 150000:
        schema.sql("create table nn (a int, b int, unique nulls not distinct (a, b))")
    (finding,) = schema.check("nullable_unique_column")
    assert finding.object == "nu_tenant_id_email_key"
    assert "tenant_id" in finding.message
    schema.apply_all("nullable_unique_column")


def test_nullable_unique_column_with_a_unique_index_for_the_nulls(schema):
    schema.sql(
        # the usual fix before NULLS NOT DISTINCT: a second, partial unique
        # index for the rows where the nullable column is NULL
        "create table rate (id int primary key, country text not null, tax_class int,"
        " constraint rate_uniq unique (country, tax_class))",
        "create unique index rate_null on rate (country) where tax_class is null",
        # two nullable columns, each with its own index for its NULLs
        "create table two (id int primary key, a text not null, b int, c int,"
        " constraint two_uniq unique (a, b, c))",
        "create unique index two_b on two (a) where b is null",
        # not enough: the index for NULLs is not unique, has a nullable key
        # column, or covers another column
        "create table nu1 (id int primary key, x text not null, y int, constraint nu1_uniq unique (x, y))",
        "create index nu1_null on nu1 (x) where y is null",
        "create table nu2 (id int primary key, x text, y int, constraint nu2_uniq unique (x, y))",
        "create unique index nu2_null on nu2 (x) where y is null",
        "create table nu3 (id int primary key, x text not null, y int, z int not null,"
        " constraint nu3_uniq unique (x, y))",
        "create unique index nu3_null on nu3 (z) where y is null",
    )
    findings = {f.object: f for f in schema.check("nullable_unique_column")}
    assert sorted(findings) == ["nu1_uniq", "nu2_uniq", "nu3_uniq", "two_uniq"]
    # two_b has the NULLs of b; those of c are still let in
    assert "column(s) c:" in findings["two_uniq"].message
    assert "column(s) x, y:" in findings["nu2_uniq"].message
    # the index for the NULLs works: a duplicate is refused
    with pytest.raises(DBAPIError, match="rate_null"):
        schema.sql(
            "insert into rate values (1, 'PL', null)",
            "insert into rate values (2, 'PL', null)",
        )


def test_not_valid_constraint(schema):
    schema.sql(
        "create table nv (id int primary key, n int)",
        "alter table nv add constraint nv_n_positive check (n > 0) not valid",
        "create table nvp (id int primary key)",
        "create table nvc (id int primary key, p int)",
        "alter table nvc add constraint nvc_p_fkey foreign key (p) references nvp not valid",
        "alter table nvp add constraint nvp_id_positive check (id > 0)",
    )
    assert schema.targets("not_valid_constraint") == [
        "nv.nv_n_positive",
        "nvc.nvc_p_fkey",
    ]
    schema.apply_all("not_valid_constraint")


def test_duplicate_foreign_key(schema):
    schema.sql(
        "create table dp (id int primary key, code int unique)",
        "create table dc (id int primary key, p int,"
        " constraint dc_a foreign key (p) references dp,"
        " constraint dc_b foreign key (p) references dp,"
        " constraint dc_c foreign key (p) references dp,"
        " constraint dc_d foreign key (p) references dp (code))",
    )
    assert schema.targets("duplicate_foreign_key") == ["dc.dc_b", "dc.dc_c"]
    assert all(
        "repeats dc_a" in f.message for f in schema.check("duplicate_foreign_key")
    )
    schema.apply_all("duplicate_foreign_key")


def test_btree_index_on_array(schema):
    schema.sql(
        "create table ar (id int primary key, tags text[], n int)",
        "create index ar_tags on ar (tags)",
        "create index ar_tags_gin on ar using gin (tags)",
        "create index ar_n on ar (n)",
    )
    assert schema.targets("btree_index_on_array") == ["ar.ar_tags"]
    schema.apply_all("btree_index_on_array")


def test_a_clean_schema_has_no_findings(schema):
    schema.sql(
        "create table customer (id bigint generated always as identity primary key,"
        " email text not null unique)",
        "create table orders (id bigint generated always as identity primary key,"
        " customer_id bigint not null references customer, total numeric not null)",
        "create index on orders (customer_id)",
    )
    assert schema.check(*CHECKS) == []


def test_schemas_are_isolated(schema, make_schema):
    other = make_schema()
    other.sql("create table nopk (a int)")
    assert schema.check("table_without_primary_key") == []
    assert other.targets("table_without_primary_key") == ["nopk"]


def test_default_schemas_are_all_user_schemas(schema, engine):
    schema.sql("create table nopk (a int)")
    report = run_checks(engine, disable=["all"], enable=["table_without_primary_key"])
    assert report.schemas is None
    assert f"{schema.name}.nopk" in [f.target for f in report.findings]
    assert not any(f.schema.startswith("pg_") for f in report.findings)


def test_duplicate_index_keeps_the_primary_key(schema):
    schema.sql(
        "create table pk (id int not null unique)",
        "alter table pk add primary key (id)",
    )
    (finding,) = schema.check("duplicate_index")
    assert finding.object == "pk_id_key"
    assert finding.fix == f"ALTER TABLE {schema.name}.pk DROP CONSTRAINT pk_id_key;"
    schema.apply_all("duplicate_index")
    assert schema.sql(
        f"select count(*) from pg_constraint where conrelid = '{schema.name}.pk'::regclass"
        " and contype = 'p'"
    ) == [(1,)]


def test_indexes_on_a_partitioned_table(schema):
    schema.sql(
        "create table pm (id int, a int, b int, ts date not null) partition by range (ts)",
        "create table pm_2026 partition of pm for values from ('2026-01-01') to ('2027-01-01')",
        "create index pm_a_1 on pm (a)",
        "create index pm_a_2 on pm (a)",
        "create index pm_b on pm (b)",
        "create index pm_b_a on pm (b, a)",
    )
    # reported on the partitioned table only, with fixes PostgreSQL accepts there
    assert schema.targets("duplicate_index") == ["pm.pm_a_2"]
    assert schema.targets("overlapping_index") == ["pm.pm_b"]
    schema.apply_all("duplicate_index")
    schema.apply_all("overlapping_index")


def test_foreign_keys_with_other_actions_are_not_duplicates(schema):
    schema.sql(
        "create table dp (id int primary key)",
        "create table dc (id int primary key, p int,"
        " constraint dc_a foreign key (p) references dp on delete restrict,"
        " constraint dc_b foreign key (p) references dp on delete cascade,"
        " constraint dc_c foreign key (p) references dp deferrable)",
    )
    assert schema.check("duplicate_foreign_key") == []


def test_nullable_unique_column_matches_whole_names(schema):
    schema.sql(
        "create table nw (id int primary key, a int, x int, ba int)",
        # "a" is not named by the predicate, even though "ba" contains it
        "create unique index nw_a_x on nw (a, x) where ba is not null",
    )
    (finding,) = schema.check("nullable_unique_column")
    assert "a, x" in finding.message


def test_btree_index_on_array_keeps_multicolumn_indexes(schema):
    schema.sql(
        "create table am (id int primary key, n int, tags text[])",
        "create index am_n_tags on am (n, tags)",
    )
    (finding,) = schema.check("btree_index_on_array")
    assert "DROP INDEX" not in finding.fix
    schema.apply(finding)
    assert schema.sql(
        "select count(*) from pg_indexes where tablename = 'am' and position('gin' in indexdef) > 0"
    ) == [(1,)]


def test_a_failing_check_leaves_the_callers_transaction_usable(schema, monkeypatch):
    from sqlalchemy import create_engine

    from pytest_pghealth.checks import Check

    original = Check.sql

    def broken(self):
        return (
            "-- pghealth: x\nselect 1 / 0"
            if self.name == "invalid_index"
            else original(self)
        )

    monkeypatch.setattr(Check, "sql", broken)
    schema.sql(
        "create table parent (id bigint primary key)",
        "create table child (id bigint primary key, parent_id bigint references parent)",
    )
    engine = create_engine(schema.engine.url)
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("select 1")  # the caller's transaction is open
            report = run_checks(connection, schemas=[schema.name])
            assert [e.check for e in report.errors] == ["invalid_index"]
            assert [f.check for f in report.findings] == ["foreign_key_without_index"]
            assert connection.exec_driver_sql("select 2").scalar() == 2
    finally:
        engine.dispose()


def test_overlapping_index_of_a_foreign_key(schema):
    # what Django creates for a ForeignKey next to a unique_together
    schema.sql(
        "create table grp (id int primary key)",
        "create table member (id int primary key, grp_id int references grp, name text,"
        " constraint member_grp_name_uniq unique (grp_id, name))",
        "create index member_grp_id_idx on member (grp_id)",
    )
    (finding,) = schema.check("overlapping_index")
    assert finding.object == "member_grp_id_idx"
    assert (
        "those of foreign key member_grp_id_fkey, which member_grp_name_uniq covers"
        in finding.message
    )
    schema.apply_all("overlapping_index")
    # dropping it leaves the foreign key indexed
    assert schema.check("foreign_key_without_index") == []


def test_overlapping_partial_indexes_say_nothing_about_foreign_keys(schema):
    schema.sql(
        "create table grp (id int primary key)",
        "create table member (id int primary key, grp_id int references grp, name text,"
        " deleted_at timestamptz)",
        "create index member_grp on member (grp_id) where deleted_at is null",
        "create index member_grp_name on member (grp_id, name) where deleted_at is null",
    )
    (finding,) = schema.check("overlapping_index")
    assert finding.object == "member_grp"
    assert "foreign key" not in finding.message
    # neither partial index serves the foreign key
    assert schema.targets("foreign_key_without_index") == ["member.member_grp_id_fkey"]


def test_json_column(schema):
    schema.sql(
        "create table js (id int primary key, a json, b jsonb, c json not null)",
        "insert into js values (1, '{\"k\": 1}', '{}', '[]')",
        "create table jp (id int, doc json) partition by range (id)",
        "create table jp_1 partition of jp for values from (0) to (10)",
    )
    # a partition's column is reported on the partitioned table only
    assert schema.targets("json_column") == ["jp.doc", "js.a", "js.c"]
    schema.apply_all("json_column")
    assert schema.sql("select a from js")[0][0] == {"k": 1}


def test_unlogged_table(schema):
    schema.sql(
        "create unlogged table cache (k text primary key, v text)",
        "create table logged (id int primary key)",
    )
    assert schema.targets("unlogged_table") == ["cache"]
    schema.apply_all("unlogged_table")


def test_timestamp_without_time_zone(schema):
    schema.sql(
        "create table ts (id int primary key, a timestamp, b timestamp(3),"
        " c timestamptz, d timetz(0), e time, f date)",
        "insert into ts values (1, '2026-03-29 01:30', '2026-03-29 01:30:00.123',"
        " now(), '10:00+02', '10:00', '2026-01-01')",
    )
    assert schema.targets("timestamp_without_time_zone") == ["ts.a", "ts.b", "ts.d"]
    schema.apply_all("timestamp_without_time_zone")
    assert schema.sql(
        "select format_type(atttypid, atttypmod) from pg_attribute"
        " where attrelid = 'ts'::regclass and attname in ('a', 'b', 'd') order by attname"
    ) == [
        ("timestamp with time zone",),
        ("timestamp(3) with time zone",),
        ("time(0) without time zone",),
    ]
    assert not CHECKS["timestamp_without_time_zone"].default


def test_nullable_foreign_key_column(schema):
    schema.sql(
        "create table acct (tenant_id int, id int, primary key (tenant_id, id))",
        "create table inv (id int primary key, tenant_id int, acct_id int,"
        " constraint inv_acct foreign key (tenant_id, acct_id) references acct)",
        # MATCH FULL, NOT NULL columns and single-column keys are fine
        "create table full_ (id int primary key, tenant_id int, acct_id int,"
        " constraint full_acct foreign key (tenant_id, acct_id) references acct match full)",
        "create table nn (id int primary key, tenant_id int not null, acct_id int not null,"
        " constraint nn_acct foreign key (tenant_id, acct_id) references acct)",
        "create table one (id int primary key, inv_id int references inv)",
        # an optional reference scoped by a NOT NULL column: NULL means "none"
        "create table opt (id int primary key, tenant_id int not null, acct_id int,"
        " constraint opt_acct foreign key (tenant_id, acct_id) references acct)",
        # on a partitioned table: reported once, on the parent
        "create table pinv (id int, tenant_id int, acct_id int, d date not null,"
        " constraint pinv_acct foreign key (tenant_id, acct_id) references acct)"
        " partition by range (d)",
        "create table pinv_2026 partition of pinv"
        " for values from ('2026-01-01') to ('2027-01-01')",
    )
    # the problem: a row with a NULL in one column escapes the foreign key
    schema.sql(
        "insert into inv values (1, 42, null)",
        "delete from inv",
    )
    assert schema.targets("nullable_foreign_key_column") == [
        "inv.inv_acct",
        "pinv.pinv_acct",
    ]
    finding = next(
        f for f in schema.check("nullable_foreign_key_column") if f.table == "inv"
    )
    assert "nullable column(s) tenant_id, acct_id:" in finding.message
    assert finding.fix.endswith("recreate the foreign key with MATCH FULL")
    schema.apply_all("nullable_foreign_key_column")
    with pytest.raises(DBAPIError):
        schema.sql("insert into inv values (1, 42, null)")


def test_nullable_foreign_key_column_with_a_not_null_column(schema):
    schema.sql(
        "create table acct (tenant_id int, region int, id int,"
        " primary key (tenant_id, region, id))",
        "create table inv (id int primary key, tenant_id int not null, region int,"
        " acct_id int, constraint inv_acct foreign key (tenant_id, region, acct_id)"
        " references acct)",
    )
    (finding,) = schema.check("nullable_foreign_key_column")
    check = finding.fix.splitlines()[-1].split("add ", 1)[1].split(" so that")[0]
    assert check == "CHECK (num_nulls(region, acct_id) in (0, 2))"
    # the suggested CHECK is valid SQL and closes the gap
    schema.sql(f"alter table inv add {check}")
    with pytest.raises(DBAPIError):
        schema.sql("insert into inv values (1, 42, 1, null)")
    schema.sql("insert into inv values (2, 42, null, null)")


def test_char_column(schema):
    schema.sql(
        "create table cc (id int primary key, a char(2), b character(3) not null,"
        ' c bpchar, d varchar(2), e text, f "char")',
        "insert into cc values (1, 'x', 'y ', 'z', 'w', 'v', 'u')",
        "create table cp (id int, code char(4)) partition by range (id)",
        "create table cp_1 partition of cp for values from (0) to (10)",
    )
    # bpchar without a length, varchar, text and the one-byte "char" are fine
    assert schema.targets("char_column") == ["cc.a", "cc.b", "cp.code"]
    finding = next(f for f in schema.check("char_column") if f.object == "b")
    assert "character(3)" in finding.message
    assert finding.fix.startswith(
        f"ALTER TABLE {schema.name}.cc ALTER COLUMN b TYPE varchar(3);"
    )
    schema.apply_all("char_column")
    # the padding is gone, the length limit stays
    assert schema.sql("select a, b from cc") == [("x", "y")]
    with pytest.raises(DBAPIError):
        schema.sql("update cc set b = 'four'")


def test_money_column(schema):
    schema.sql(
        "create table mc (id int primary key, total money, net numeric(12, 2))",
        "insert into mc values (1, '12.34', 10)",
    )
    assert schema.targets("money_column") == ["mc.total"]
    schema.apply_all("money_column")
    assert str(schema.sql("select total from mc")[0][0]) == "12.34"


def test_framework_tables_are_skipped_but_not_their_state(schema):
    schema.sql(
        # Django's tables are recognised next to django_migrations
        "create table django_migrations (id bigint generated always as identity primary key)",
        "create table auth_permission (id serial primary key, name text)",
        "create table alembic_version (version_num varchar(32) not null)",
        "insert into auth_permission (name) values ('a'), ('a')",
    )
    with pytest.raises(DBAPIError):
        schema.sql("create unique index concurrently ap_name on auth_permission (name)")
    names = ("int4_primary_key", "table_without_primary_key", "invalid_index")
    assert schema.targets(*names) == ["auth_permission.ap_name"]
    assert schema.targets(*names, ignore_framework_tables=False) == [
        "alembic_version",
        "auth_permission.ap_name",
        "auth_permission.id",
    ]
