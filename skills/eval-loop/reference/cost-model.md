# The cost model

What a day of queries and builds costs, where each table is priced, and what
the tables saved. `scripts/costmodel.py` holds the rules; `simulate` and the
history model use the same ones.

## What a day costs

`[performance] warehouse_billing` says how the source
warehouse bills, and `simulate` prices each option to match:

| Billing | Warehouses | What it costs | Set |
|---|---|---|---|
| `bytes` | BigQuery on demand | Bytes scanned, at least 10 MiB a query; a cached run is free; a query that reports no bytes leaves the day's cost unknown, never $0 | `usd_per_tib_scanned` (6.25), `min_bytes_per_query`. `usd_per_tb_scanned` is per 10^12 bytes; set one, not both |
| `time` | BigQuery editions, MotherDuck Pulse | Seconds each query and build runs | `usd_per_compute_hour` |
| `uptime` | Snowflake, Databricks SQL, a MotherDuck instance | Seconds the warehouse runs: each resume bills at least a minute, and it stays up until it suspends | `usd_per_compute_hour` (credits an hour times the credit price), `auto_suspend_seconds`, `min_resume_seconds`, `active_hours_per_day` |
| `fixed` | Postgres, MySQL, SQL Server, self-hosted Trino | Nothing a query; report the load it takes off, in ms | nothing |

On a warehouse billed by `uptime`, a table saves money only when it lets the
warehouse stay suspended: moving one query out of a busy hour saves nothing,
and moving the only query in an idle hour saves the whole wake-up. An
always-on warehouse saves nothing until someone shrinks it. Credible bills
`credible_usd_per_compute_hour` while it answers from or writes a table it
stores, and `credible_usd_per_gb_month` for storage; a query the warehouse
answers costs nothing on Credible. Each table is priced where it lives: a
rollup in the warehouse, a stored copy in the lake when `table_storage`
allows it. `cache_hit_rate = { dashboard = 0.2 }`
says what share of a tag's runs the warehouse's result cache answers: free,
in `cache_ms`.

## What the tables saved

`prod_queries.engine` says where a query ran
(`warehouse` or `credible`), read from the tier that answered: an extract, or
a `storage=` table on an older server, ran in the lake (`credible`); a rollup
or any other table in the warehouse ran on the warehouse. Empty means an
extract ran in the lake and anything else on the warehouse. The history model prices each where it ran
(`usd_per_compute_hour` or `usd_per_tib_scanned` with `bytes_scanned` on the
warehouse, `credible_usd_per_compute_hour` on Credible) and estimates what each
table-served query would have cost live, from the same query's live runs or
its source's. Saved is that live cost, less what serving cost, less the
warehouse cost of the builds and the cost of storing the tables
(`credible_usd_per_gb_month`). `simulate` prices an option the same way.

## Bytes before a query runs: a dry run

A query that ran reports the bytes it scanned (`queryCostBytes`). One that
did not report them, or a build that has not run, has no number. A null is
unknown, never 0: an older host behind a proxy reports none.

`simulate --dry-run-bytes` asks BigQuery instead. For each workload query and
each candidate table's build, Publisher compiles the Malloy to SQL (nothing
runs) and `bq query --dry_run` returns the bytes it would scan. A dry run
reads no data and is free.

- Each number keeps where it came from (`bytes_basis` on each prediction and
  build): `reported` when the query ran, `dry_run`, a table's size, or a
  guess for a build. A reported number always wins; a dry run fills only an
  unknown one.
- A build's bytes, best first: a real build's (a check measured it), the dry
  run of its own query, the server's `buildCost` fact, `source_bytes`, the
  largest query on the source. A dry run of the build's query reads only the
  columns it selects, so it is the best number before a build.
- Where a query has both, the report compares them: the dry run's bytes over
  the reported bytes, as a median and a range.
- It needs direct BigQuery access: a `bigquery` connection on the
  environment, a project to bill the dry run to (the connection's, or
  `--bq-project`), and the `bq` command. Through a proxy it skips, and the
  report says why. Then unknown bytes stay unknown.

## Extracts

`simulate --extracts` also proposes an extract of each source the live queries read. An extract is a copy of a source's columns in the lake, read in place of the warehouse. `#(extract)` is unreleased, so every rule below comes from `docs/extracts.md` and is provisional until an extract is built and read.

- The copy holds the columns the workload's queries read: the fields they group, filter and aggregate by, traced through the model to the columns underneath, plus the columns joins match on.
- A query the extract cannot answer fails. It never falls back to live. A missing column is `EXTRACT_MISSING_COLUMN`. A join from an extract to a source that is not extracted is `EXTRACT_JOIN_LIVE`.
- A rollup over an extracted source is refused.
- Builds a day come from `freshness.window`, which is set to `max_staleness_hours`. `freshness.max` is not a schedule: past it, queries fail.
- An extract is a change to the model: the source is rewritten into query form. Each proposed extract carries the `annotation` a person would write.

Each option reports `queries_failing` and `queries_served_live`, BigQuery bytes a day for queries and builds (`live_bytes_per_day`, `build_bytes_per_day`), `lake_compute_seconds_per_day`, and `scan_ratio`: the bytes scanned a day over the baseline's.
