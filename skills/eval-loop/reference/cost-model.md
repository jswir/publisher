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
