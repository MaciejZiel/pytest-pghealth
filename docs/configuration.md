# Configuration

pytest-pghealth reads the `[tool.pghealth]` table of the `pyproject.toml`
pytest uses (its config file when that is a `pyproject.toml`, otherwise the
one in the root directory). Command-line options override it. An unknown
key, an unknown check name or an ignore without a reason stops pytest with a
usage error.

## Keys

| Key | Type | Default | Command line |
|---|---|---|---|
| `session` | bool | `false` | `--pghealth`, `--no-pghealth` |
| `url` | string | `$PGHEALTH_URL` | `--pghealth-url URL` |
| `fixture` | string | none | |
| `django_alias` | string | `"default"` | |
| `schemas` | list of strings | every non-system schema | |
| `enable` | list of check names, or `"all"` | | `--pghealth-enable a,b` |
| `disable` | list of check names, or `"all"` | | `--pghealth-disable a,b` |
| `sequence_remaining_percent` | number, 0-100 | `20` | |
| `warn_only` | bool | `false` | `--pghealth-warn` |
| `json` | path | none | `--pghealth-json PATH` |
| `ignore` | array of tables | none | |
| `ignore_framework_tables` | bool, or list of package names | `true` | |
| `baseline` | path, relative to `pyproject.toml` | none | `--pghealth-baseline PATH`, `--pghealth-update-baseline` |

`--pghealth-enable` and `--pghealth-disable` add to the lists in the file.

## Which checks run

Every check runs except `timestamp_without_time_zone` and
`btree_index_on_array`, which are off by default. `enable` adds checks,
`disable` removes them, and a check named in both does not run. `"all"`
applies first: `disable = ["all"]` with `enable = ["invalid_index"]` runs
only `invalid_index`.

## Where the session check looks

With `session = true` (or `--pghealth`) the check runs once after the last
test, before the session-scoped fixtures are torn down, against the first of:

1. `--pghealth-url`, `url`, or the `PGHEALTH_URL` environment variable;
2. the targets registered with `pghealth_session.register(target)`;
3. the value of the session-scoped fixture named by `fixture`, if a test
   used it (a function-scoped fixture is gone by then);
4. with pytest-django, the test database of `django_alias`, if a test used
   the database.

When the session check finds nothing to check (no source configured, or
the fixture, registered target or Django database was not set up by any of
the selected tests), the run fails if `--pghealth` was typed on the command
line: that run asked for a check. Enabled by `session = true` or by
`--pghealth` in `addopts`, it only shows a warning, so `pytest tests/unit`
keeps passing. `--collect-only` never runs the check.

When the check cannot run (the database refuses the connection), the run
fails and the summary shows the error.

Under pytest-xdist, a URL is checked once, by the controller. Without one,
each worker runs the check against its own source (with pytest-django, its
own copy of the test database) and sends the report to the controller,
which reports each finding once, writes the JSON report and sets the exit
code. Each worker runs the checks, a few catalog queries, against its own
copy; that costs well under a second per worker. With `-x` or `--maxfail`
the workers' results are still reported.

`pytest --pghealth-list-checks` prints every check, `on` or `off` for the
current configuration, then the active ignores, each with the file and
position it comes from, and the built-in framework tables, and exits:

```text
pghealth checks (on: runs with this configuration)
  on   foreign_key_without_index    foreign keys with no index on the referencing columns
  ...
  off  btree_index_on_array         B-tree indexes on array columns (off by default)

ignores (1):
  check foreign_key_without_index, object public.audit_log: append-only; parents are never deleted
    from /home/me/app/pyproject.toml: ignore #1

framework-owned tables, skipped by every check except invalid_index and sequence_near_overflow
  from the built-in list (ignore_framework_tables = false to report them):
  django: django_migrations
  django.contrib.admin: django_admin_log
  ...
```

A URL without a driver (`postgresql://...`) connects with psycopg, then
psycopg2, then pg8000 through SQLAlchemy, whichever is installed. A URL with
one (`postgresql+pg8000://...`) goes through SQLAlchemy.

## Ignores

```toml
[[tool.pghealth.ignore]]
check = "foreign_key_without_index"
object = "public.audit_log"
reason = "append-only; parents are never deleted"
```

- `check` is a shell-style pattern over check names (`*`, `?`, `[ab]`);
  omitted, it matches every check.
- `object` is a pattern over the finding's target (`schema.table.object`) or
  its table (`schema.table`), so `public.audit_log` accepts every finding on
  that table and `public.*` every finding in the schema. Matching is
  case-sensitive, on the unquoted names.
- `reason` is required.

Ignored findings do not fail the run; the summary counts them and the JSON
report lists them with their reasons.

Keep ignores narrow: name the check, and the tables as exactly as you
can. `*` matches any characters, dots included, so `public.auth_*` also
matches a table of your own called `auth_tokens`.

An ignore in `pyproject.toml` is checked before the built-in framework
list, so its reason is the one reported.

## Baseline

A schema that has grown for years can have hundreds of findings on the
first run: Saleor has 202, NetBox 208 (see [real projects](real-projects.md)).
Rather than fix them all or write an ignore for each before turning the
checks on, write them to a baseline file and fail only on new findings:

```toml
[tool.pghealth]
session = true
baseline = "pghealth-baseline.json"   # relative to this pyproject.toml
```

```bash
pytest --pghealth-update-baseline       # runs the tests, writes every finding to the baseline
git add pghealth-baseline.json
```

From then on, a finding listed in the baseline is reported as ignored
(reason "in the baseline", source the file), and any other finding fails
the run as before. The file lists one finding per line, sorted, as its
check and target:

```json
{
  "format": 1,
  "tool": "pytest-pghealth",
  "findings": [
    {"check": "foreign_key_without_index", "target": "public.item.item_owner_id_fkey"},
    {"check": "overlapping_index", "target": "public.log.ix_log__flow_run_id"}
  ]
}
```

so a pull request that adds a finding to it shows that in review. When a
finding is fixed, its entry is stale: the run still passes, and the report
lists it (`1 stale baseline entry`) until the baseline is written again.
An entry is stale only if this run could have seen its finding: entries of
a check that is turned off or failed, or of a schema outside `schemas`, are
never stale.

`--pghealth-update-baseline` turns the session check on, runs it without
the baseline and writes its findings to the file instead of failing on
them; the findings your ignores and the [framework-owned
tables](#framework-owned-tables) skip are not written. Entries this run
could not check (a check turned off, a schema outside `schemas`) are kept
as they are. It does not write the file when a check failed to run, since
the next run would report all that check's findings as new. A test's own
`pghealth.assert_healthy` uses the baseline as it is, and the JSON report
of the run (`--pghealth-json`) lists every finding, baseline or not. The `pghealth`
command takes `--baseline PATH` and `--update-baseline` the same way. A
missing or broken baseline file, or one that names an unknown check, stops
pytest with a usage error.

The baseline is for findings you have not looked at yet. A finding you
have decided to keep belongs in an [ignore](#ignores), with the reason.

## Framework-owned tables

Frameworks and third-party packages bring tables your migrations do not
define: `django.contrib.auth` has `integer` keys and per-`ForeignKey`
indexes you cannot change from your code. Findings on those tables are
ignored by default; the report counts them as ignored, with the package as
the reason, and the JSON report lists them with
`"source": "built-in (ignore_framework_tables)"`.

Two checks still report them: `invalid_index` and `sequence_near_overflow`
describe the state of your database (a failed index build, a sequence
running out), which you fix whoever wrote the migration.

| Package | Tables (in any schema) |
|---|---|
| `django` | `django_migrations` |
| `django.contrib.admin` | `django_admin_log` |
| `django.contrib.auth` | `auth_group`, `auth_group_permissions`, `auth_permission`, `auth_user`, `auth_user_groups`, `auth_user_user_permissions` |
| `django.contrib.contenttypes` | `django_content_type` |
| `django.contrib.sessions` | `django_session` |
| `django.contrib.sites` | `django_site` |
| `django.contrib.flatpages` | `django_flatpage`, `django_flatpage_sites` |
| `django.contrib.redirects` | `django_redirect` |
| `django-taggit` | `taggit_tag`, `taggit_taggeditem` |
| `django-celery-beat` | `django_celery_beat_*` |
| `django-celery-results` | `django_celery_results_*` |
| `djangorestframework (authtoken)` | `authtoken_token` |
| `wagtail` | `wagtailadmin_*`, `wagtailcore_*`, `wagtaildocs_*`, `wagtailembeds_*`, `wagtailforms_*`, `wagtailimages_*`, `wagtailredirects_*`, `wagtailsearch_*`, `wagtailsearchpromotions_*`, `wagtailusers_*` |
| `alembic` | `alembic_version` |
| `celery (database result backend)` | `celery_taskmeta`, `celery_tasksetmeta` |
| `flyway` | `flyway_schema_history` |
| `liquibase` | `databasechangelog`, `databasechangeloglock` |

The patterns match the table name, so a finding on your own table that
references `auth_user` is still reported. The tables of every package from
`django.contrib.admin` to `wagtail` in this list are skipped only in a
schema that also has `django_migrations`: a Flask or FastAPI application
with its own `auth_user` table is checked as usual. A project that uses the default
`auth.User` model for millions of users may want `auth_user` checked:

```toml
[tool.pghealth]
ignore_framework_tables = false                 # report every table (an empty list is an error)
# or only some packages:
ignore_framework_tables = ["django.contrib.admin", "django.contrib.contenttypes", "alembic"]
```

`pytest --pghealth-list-checks` (and `pghealth --list-checks`) prints the
list that is in effect.

## JSON report

`--pghealth-json PATH` (or `json`) writes the session check's report, relative
to the directory pytest was started in; missing directories are created:

```json
{
  "format": 1,
  "tool": "pytest-pghealth",
  "tool_version": "0.3.0",
  "server_version": "18.1",
  "schemas": null,
  "checks": ["foreign_key_without_index", "..."],
  "ok": false,
  "findings": [
    {
      "check": "foreign_key_without_index",
      "schema": "public",
      "table": "order_items",
      "object": "order_items_order_id_fkey",
      "target": "public.order_items.order_items_order_id_fkey",
      "message": "Foreign key order_items_order_id_fkey (order_id) has no index: ...",
      "fix": "CREATE INDEX CONCURRENTLY ON public.order_items (order_id);"
    }
  ],
  "ignored": [],
  "errors": [],
  "stale_baseline": []
}
```

Each entry of `ignored` is a finding plus its `reason` and `source` (the
file and position of the ignore, the built-in framework list, or the
baseline). `stale_baseline` lists the baseline's entries that no finding
matched, as `check` and `target`.
`format` changes when a key changes meaning or disappears. From code,
`Report.to_json()` gives the same document.

## Python API

```python
from pytest_pghealth import run_checks, Settings

report = run_checks(engine, schemas=["public"], disable=["int4_primary_key"])
report.ok  # no findings and no failed checks
report.findings  # list of Finding(check, schema, table, object, message, fix)
report.ignored  # list of IgnoredFinding(finding, reason, source)
report.errors  # list of CheckError(check, error): a query that failed
print(report.format())
```

`run_checks` accepts a URL (a string or a SQLAlchemy `URL`), a SQLAlchemy
`Engine`, `Connection` or `Session`, a SQLAlchemy `AsyncEngine`,
`AsyncConnection` or `AsyncSession`, a Django connection, or any DB-API
connection. It only reads the catalog; on a connection you pass in, it runs
in whatever transaction that connection has open, and wraps each check in a
savepoint, so a check that fails (for example on a privilege) leaves that
transaction usable.

Async objects cannot be used from the synchronous checks, so for an
`AsyncEngine`, `AsyncConnection` or `AsyncSession` the checks open a
connection of their own to the same URL, through a synchronous driver
(psycopg, psycopg2, or pg8000 with SQLAlchemy). That connection sees what
is committed: a schema created inside the async connection's open
transaction is not there yet. Its `lock_timeout` is 10 seconds, so a check
that waits for a lock your own open transaction holds fails instead of
waiting forever for an event loop that cannot go on. A URL with an async
driver (`postgresql+asyncpg://`) is checked the same way; asyncpg's own URL
options (`prepared_statement_cache_size`, `command_timeout`, ...) are
dropped, and its `ssl` becomes libpq's `sslmode` for psycopg and psycopg2.
Options that SQLAlchemy takes as `connect_args` are not part of the URL and
do not carry over: pass a URL that works with the synchronous driver if
yours needs them.
