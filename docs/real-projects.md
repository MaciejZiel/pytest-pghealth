# Real projects

Before each release since 0.2.0, every check ran against the migrated
schemas of open-source projects: four from 0.2.0 (two built on SQLAlchemy
and Alembic, two on Django), and since 0.4.0 also Airflow and MLflow
(SQLAlchemy and Alembic) and Saleor (Django).
Each project's own migrations built its schema in PostgreSQL 18, the same
schema its PostgreSQL test suite runs against. Then `run_checks` ran with
every check turned on (`enable = ["all"]`), with the default skip of
[framework-owned tables](configuration.md#framework-owned-tables). The
[Real projects workflow](../.github/workflows/realworld.yml) does this in
GitHub Actions with each project pinned to the version below, and
`scripts/realworld.py` writes each report as text and JSON; the same
database is then checked again through the read-only `pghealth` command,
which gave identical results on all seven. The workflow also keeps each
schema (`pg_dump --schema-only`), which every finding was read against.

Every finding was then read and put into one of three classes:

- **true**: the schema has the problem the check describes, and the fix
  makes sense for the project;
- **debatable**: the catalog fact is right, but the project may well want it
  that way (a NULL that means "not applicable", a lookup table that will
  never reach two billion rows);
- **false positive**: the check misread the schema.

## Results

Results with 0.4.0 (16 default checks plus the two that are off by
default; framework-owned tables skipped), on PostgreSQL 18.7:

| Project | Version | Stack | Findings | True | Debatable | False positive | Skipped (framework-owned) |
|---|---|---|---|---|---|---|---|
| [full-stack-fastapi-template](https://github.com/fastapi/full-stack-fastapi-template) | `aabb901` | SQLModel, Alembic | 1 | 1 | 0 | 0 | 0 |
| [Prefect](https://github.com/PrefectHQ/prefect) | 3.9.3 | SQLAlchemy, Alembic | 31 | 27 | 4 | 0 | 0 |
| [Airflow](https://github.com/apache/airflow) | 3.4.0 | SQLAlchemy, Alembic | 67 | 50 | 17 | 0 | 0 |
| [MLflow](https://github.com/mlflow/mlflow) (tracking store) | 3.18.0 | SQLAlchemy, Alembic | 46 | 44 | 2 | 0 | 0 |
| [NetBox](https://github.com/netbox-community/netbox) | `2ac39b5` | Django | 208 | 164 | 44 | 0 | 9 |
| [Wagtail](https://github.com/wagtail/wagtail) (a new site from `wagtail start`) | 8.1 | Django | 0 | 0 | 0 | 0 | 69 |
| [Saleor](https://github.com/saleor/saleor) | 3.23.51 | Django | 198 | 91 | 107 | 0 | 8 |

0.4.0 found nothing new in the four projects of 0.3.0: the three checks
added since (`nullable_foreign_key_column`, `char_column`,
`money_column`) report nothing in any of the seven. Before the fixes of
0.4.0, Saleor had 202 findings, of which four were false positives, the
first in these trials; 0.4.0 fixes both causes (see [below](#what-changed-in-pytest-pghealth)).
With 0.2.0, which reported framework-owned tables, the counts of the first
four were 1, 26, 217 and 69.

Nothing reported by `invalid_index`, `table_without_primary_key`,
`sequence_near_overflow`, `foreign_key_type_mismatch`,
`nullable_foreign_key_column`, `not_valid_constraint`,
`duplicate_foreign_key`, `char_column`, `money_column`, `unlogged_table`,
`timestamp_without_time_zone` or `btree_index_on_array`: these schemas are
built by migration tools from scratch, which is where those problems are
rare. They show up in long-lived databases, after a failed `CREATE INDEX
CONCURRENTLY` or a hand-written migration; that is what the
[`pghealth` command](cli.md) is for. All seven projects store timestamps
as `timestamptz`.

A first run with 200 findings is what an established project should
expect. That is what the [baseline](configuration.md#baseline) is for:
write the findings to a file once, and fail only on new ones.

## By project

### full-stack-fastapi-template

One finding, true: `item.owner_id` references `user` with
`ON DELETE CASCADE` and has no index, so deleting a user scans the whole
`item` table. This is the template many FastAPI projects start from, so
the missing index is copied into each of them.

```text
foreign_key_without_index: public.item.item_owner_id_fkey
  fix: CREATE INDEX CONCURRENTLY ON public.item (owner_id);
```

### Prefect

- `foreign_key_without_index`, 9, true. Examples:
  `deployment.storage_document_id` and
  `deployment.infrastructure_document_id` (deleting a block document scans
  `deployment`), `block_document_reference.parent_block_document_id`, and
  `work_pool.default_queue_id`.
- `duplicate_index`, 1, true: `ix_configuration__key` is identical to
  the unique index `uq_configuration__key`.
- `overlapping_index`, 12, true. Examples: `ix_log__flow_run_id` next to
  `ix_log__flow_run_id_timestamp`; `ix_task_run__state_type` next to
  `ix_task_run__state_type_start_time`. Four of the longer indexes are
  unique indexes, which serve the same lookups.
- `json_column`, 5, true (new in 0.3.0): `artifact.data`,
  `artifact.metadata_`, `artifact_collection.data`,
  `artifact_collection.metadata_` and `event_resources.resource` are `json`,
  while Prefect's other document columns are `jsonb`. Nothing in Prefect
  relies on key order or duplicate keys there, and `jsonb` would allow
  indexing artifact metadata and resource labels.
- `nullable_unique_column`, 4, debatable. `flow_run(flow_id,
  idempotency_key)` with a nullable `idempotency_key` is an optional key by
  design. `task_run(flow_run_id, task_key, dynamic_key)` with a nullable
  `flow_run_id` means the uniqueness is not enforced for tasks that run
  outside a flow, which may or may not be intended.

### Airflow

- `foreign_key_without_index`, 14, true. Among them
  `dag_run.log_template_id` (deleting a log template scans `dag_run`, the
  biggest table of a busy deployment), `dag_run.backfill_id`,
  `deadline.dagrun_id`, `asset_dag_run_queue.asset_event_id`, and the
  `team_name` keys of `connection`, `variable` and `slot_pool`.
- `json_column`, 26: 22 true, 4 debatable. Airflow declares its document
  columns as SQLAlchemy `JSON`, which is `json` on PostgreSQL. `jsonb`
  would make `dag.asset_expression`, `asset.extra` or the
  human-in-the-loop `hitl_detail` columns indexable and comparable. The
  four debatable ones are the rendered template fields (`rtif_v1`,
  `rtif_v2`: `rendered_fields`, `k8s_pod_yaml`), stored for display, where
  `json` keeps the key order.
- `int4_primary_key`, 18: 9 true, 9 debatable. True for tables that grow
  with every run or event: `dag_run`, `job`, `log` (the audit log),
  `task_reschedule`, `trigger`, `asset_event`, `asset_partition_dag_run`,
  `backfill_dag_run` and `partitioned_asset_key_log`. Debatable for
  configuration-sized tables: `connection`, `variable`, `slot_pool`,
  `log_template`, `import_error`, `asset`, `asset_alias`, `backfill`,
  `task_state_store`.
- `overlapping_index`, 5, true: `idx_dag_run_dag_id` next to
  `dag_id_state (dag_id, state)`, and four single-column indexes on the
  leading column of the table's composite primary key.
- `nullable_unique_column`, 4, debatable. `dag_run (dag_id, logical_date)`:
  Airflow 3 runs without a logical date on purpose, and those are not
  meant to be unique. `task_instance (..., working_set)`,
  `backfill_dag_run (backfill_id, dag_run_id)` and
  `asset_partition_dag_run (target_dag_id, pending_partition_key)` use
  NULL in the same way.

### MLflow

The schema of the tracking and model registry store, as `mlflow server`
creates it.

- `foreign_key_without_index`, 11, true. The notable one is
  `runs.experiment_id`: no index starts with it, so listing the runs of an
  experiment (`search_runs`) reads the whole `runs` table, and deleting an
  experiment scans it too. `experiment_tags` has the key
  `(key, experiment_id)`, so its foreign key on `experiment_id` is not
  covered either. The rest are on the newer tables (`logged_models`,
  `logged_model_*`, `online_scoring_configs`, `endpoints`, `guardrails`).
- `overlapping_index`, 20, true: an index per foreign key next to a primary
  key or unique constraint that starts with the same column
  (`index_scorer_versions_scorer_id` and `scorer_version_pk`, for example),
  and five `workspace` indexes next to a longer index that starts with
  `workspace`.
- `json_column`, 13, true: `evaluation_dataset_records` (`inputs`,
  `outputs`, `expectations`, `tags`, `source`), `jobs`, `mcp_servers`,
  `mcp_server_versions` and `skills`.
- `int4_primary_key`, 1, debatable: `experiments.experiment_id`. Two
  billion experiments are not a realistic limit.
- `nullable_unique_column`, 1, debatable: `endpoints (workspace, name)`
  with a nullable `name`.

### Saleor

- `int4_primary_key`, 123: 29 true, 94 debatable. Saleor moved orders,
  order lines and checkouts to `uuid` keys, but the tables that grow with
  them still have `integer` keys: `order_orderevent`, `order_fulfillment`,
  `order_fulfillmentline`, the `payment_transaction*` tables,
  `core_eventdelivery`, `core_eventdeliveryattempt` and `core_eventpayload`
  (one row per webhook delivery), `warehouse_allocation` and
  `warehouse_reservation`, `account_address`, `account_customerevent`, and
  the gift card and invoice events. On a busy shop the webhook tables are
  the first to reach two billion. The 94 debatable ones are catalogue,
  configuration and permission tables (`product_*`, `attribute_*`,
  `shipping_*`, `menu_*`, `tax_*`, ...).
- `overlapping_index`, 58, true: Django's index per `ForeignKey` next to a
  unique constraint that starts with the same column, as in NetBox.
- `nullable_unique_column`, 13, debatable: translation tables with an
  optional `slug` (`UNIQUE (language_code, slug)`), optional idempotency
  keys and app identifiers, `shipping_shippingmethodpostalcoderule` with an
  open-ended `end`.
- `duplicate_index`, 3, true: `user_email_idx` repeats the unique
  constraint on `account_user.email`, `page_slug_btree_idx` the one on
  `page_page.slug`, and the index Django made for the `assigned_to`
  foreign key of `giftcard_giftcard` repeats `giftcard_assigned_to_idx`.
- `foreign_key_without_index`, 1, true: `order_order_gift_cards.order_id`.
  The many-to-many table has an index on `giftcard_id` only, so deleting an
  order scans it.
- Skipped as framework-owned, 8: `integer` keys of `django_migrations`,
  `django_content_type`, `django_site` and five django-celery-beat tables.

Before 0.4.0, four more findings were false positives:

- `foreign_key_without_index`, 3: `reason_reference_id` in
  `order_fulfillment`, `order_fulfillmentline` and
  `order_ordergrantedrefundline` each has an index
  `WHERE reason_reference_id IS NOT NULL`. 0.3.0 counted no partial index,
  but every lookup a foreign key makes compares the column with `=`, which
  implies `IS NOT NULL`, so the planner uses that index.
- `nullable_unique_column`, 1: `tax_taxclasscountryrate` has
  `UNIQUE (country, tax_class_id)` with a nullable `tax_class_id`, and a
  unique index on `(country) WHERE tax_class_id IS NULL` for the rows the
  constraint lets through: the usual way to do it before
  `NULLS NOT DISTINCT`.

### NetBox

- `overlapping_index`, 164, true (168 before 0.3.0; the other four are on
  `django.contrib.auth` and django-taggit tables, now skipped). 161 of them are the index Django creates
  for each `ForeignKey`, next to a unique constraint or a composite index
  that starts with the same column. The longer index serves every lookup by that column, including
  the foreign key's checks. In Django the fix is `db_index=False` on the
  `ForeignKey`; the report now names the foreign key (see below).
- `nullable_unique_column`, 44, debatable. NetBox uses NULL as "not
  applicable": a component template belongs to a device type *or* a module
  type, with one unique constraint for each; a device may have no rack
  position. Those constraints do let duplicates in where the column is
  NULL, which NetBox handles in its own validation.
- Skipped as framework-owned, 9: the five `int4_primary_key` findings on
  `auth_group`, `auth_permission`, `django_content_type` and two
  django-taggit tables (debatable in 0.2.0: true of the catalog, but these
  tables come from other packages and will not reach two billion rows), and
  four `overlapping_index` findings on `django.contrib.auth` and
  django-taggit tables.

### Wagtail

With 0.3.0 and 0.4.0 nothing is reported: the new site's own app (`home`) has no
problem, and all 69 findings of 0.2.0 are on tables of Wagtail,
`django.contrib` and django-taggit, now skipped as framework-owned. They
were, with 0.2.0:

- `int4_primary_key`, 41, debatable. Wagtail's models use `AutoField`
  (`integer`), so every Wagtail table has an `integer` key. That matters
  for revision and log tables on a big site, much less for locales and
  sites.
- `overlapping_index`, 27, true; 23 are Django's per-`ForeignKey` indexes,
  as in NetBox, including those of `django.contrib.auth`.
- `nullable_unique_column`, 1, debatable: in
  `wagtailredirects_redirect(old_path, site_id)` a NULL `site_id` means "all
  sites".

## What changed in pytest-pghealth

In 0.4.0:

- `foreign_key_without_index` counts a partial index whose predicate is
  `IS NOT NULL` on the foreign key's columns, and `nullable_unique_column`
  skips a column whose NULL rows another unique index keeps unique: the
  four false positives in Saleor.
- The [baseline](configuration.md#baseline): Saleor, NetBox, Airflow and
  MLflow each start with dozens or hundreds of findings.
- Airflow, MLflow and Saleor joined the trials, and the workflow keeps
  each schema as an artifact.

In 0.3.0:

- Findings on [framework-owned tables](configuration.md#framework-owned-tables)
  are skipped by default: on these projects, 78 findings that the project
  could not act on (9 in NetBox, all 69 in Wagtail). The Django packages'
  tables are recognised only next to `django_migrations`.
- `json_column` (5 true findings in Prefect), `unlogged_table` and
  `timestamp_without_time_zone` were added.

In 0.2.0:

- `overlapping_index` now says when the redundant index has exactly the
  columns of a foreign key, and that the longer index still covers that
  foreign key. On
  the Django projects this is most of the findings, and without it the
  natural worry is "if I drop this, is my foreign key unindexed?" (it is
  not: `foreign_key_without_index` accepts any index whose leading columns
  are the key's).
- [Django advice](configuration.md#ignores) for tables that belong to
  other packages: a narrow ignore per check and table pattern, for example
  `check = "int4_primary_key"`, `object = "public.auth_*"`.

## Reproduce

Push to a `realworld/*` branch or run the workflow by hand
(`gh workflow run "Real projects"`). Each job uploads `<project>.json`,
`<project>.txt` and the schema, `<project>.schema.sql`. It takes two to
seven minutes per project, most of it installing the project and running
its migrations.
