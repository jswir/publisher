"""The demo data's scenarios: made-up packages, domains, reports and queries,
with every time and size taken from a real measurement. Read by
demo_data.py (`eval.py demo-data`); nothing else.

No name, value or table here belongs to anyone: the packages, sources,
reports and queries are invented. Only the ranges are real, and each one
names where it was measured:

- STORED: agent_analytics_latency_test 0.2.4 on staging, with its tables
  stored, against the untouched package on the same data: p50 399 -> 67 ms,
  p95 1,206 -> 696 ms (optimize-notes RUNLOG.md, "Platform improve-latency
  end to end").
- LIVE: about 430 to 800 ms for the same kind of query live (the brief for
  this generator; RUNLOG.md has 390 to 800 ms live on FeederWatch's sites
  table, "Stored read speeds").
- COLD: FeederWatch 0.2.3 with its 44.9M-row observations stored in
  Credible: whole-table aggregates went from about 1 to 5 s live to 16 to
  84 s stored (RUNLOG.md, "MEASURED REGRESSION on 0.2.3").
- BUILD: a scheduled build of agent_analytics_latency_test 0.2.4 on staging,
  3 sources (and 230 search indexes), took 9 min 5 s: about 3 min a table
  (RUNLOG.md, the staging build notes).
- Prices: BigQuery on demand's public list prices (costmodel.LIST_PRICES).
  Credible's prices have no public list: CREDIBLE_PRICES below are made up
  for the demo, like every row's `demo` column says the row is.
"""

STORED_MS = (40.0, 67.0, 120.0)         # low, p50, high of a stored read (STORED)
LIVE_MS = (430.0, 800.0)                # a live query on the same data (LIVE)
COLD_MS = (16_000.0, 84_000.0)          # a cold read of a 45M-row stored copy (COLD)
COLD_ROWS = 44_920_641                  # FeederWatch observations' rows (COLD)
BUILD_MS_PER_TABLE = 181_667.0          # 9 min 5 s for 3 tables (BUILD)
# Made up for the demo: Credible publishes no price list.
CREDIBLE_PRICES = {"credible_usd_per_compute_hour": 0.40, "credible_usd_per_gb_month": 0.023}

# Each target is one package. `serving` is its one choice of where stored
# tables live. Each domain is a source its index.malloy exposes, with its
# own targets where it differs from the package's. Each report lists its
# tiles' domain; `queries` are the domain's queries that are not tiles.
TARGETS = [
    {
        "target": "shop-analytics",
        "serving": "credible",
        "prices": "card",           # a price card the set gave: price_basis price_card
        "tail_ms": 1000.0, "freshness_hours": 24.0,
        "domains": {
            # A dashboard of 20 tiles, each fast enough alone (LIVE), that
            # misses tail_ms on concurrency: 20 tiles on 8 warehouse slots
            # load in 3 waves. A rollup reads each in about STORED.
            "orders": {"report": ("sales_overview.malloy", 20), "queries": 4, "live_ms": LIVE_MS,
                       "rows": 2_400_000, "bytes": 3.1e9, "rollup": True,
                       "demo": "dashboard-concurrency"},
            # A big table: a stored copy in Credible is slow cold (COLD), so
            # the rollup wins over the copy.
            "order_items": {"queries": 8, "live_ms": (1_800.0, 4_200.0), "rows": COLD_ROWS,
                            "bytes": 52e9, "rollup": True, "copy_measured_ms": COLD_MS,
                            "demo": "big-table-cold"},
            "customers": {"queries": 5, "live_ms": LIVE_MS, "rows": 310_000, "bytes": 0.4e9,
                          "rollup": True, "demo": "small-domain"},
        },
        # Retrieval found every entity for 55% of answers before a doc edit
        # on day 12, and 85% after it.
        "quality": {"edit_day": 12, "found_before": 0.55, "found_after": 0.85, "questions": 24,
                    "demo": "retrieval-after-doc-edit"},
        "build_day": 16,
    },
    {
        "target": "fleet-ops",
        "serving": "warehouse",     # compared with serving from Credible below
        "prices": "list",           # no card: BigQuery list prices, price_basis list_price
        "tail_ms": 1500.0, "freshness_hours": 24.0,
        "domains": {
            # Data at most 2 h old: 12 builds a day of about BUILD, where
            # 24 h needs one. More refreshes, more cost.
            "trips": {"report": ("dispatch_board.malloy", 8), "queries": 6, "live_ms": (900.0, 2_600.0),
                      "rows": 8_000_000, "bytes": 11e9, "rollup": True, "freshness_hours": 2.0,
                      "demo": "freshness-refresh-cost"},
            # Needs a stored copy (no rollup fits it) to get under 600 ms:
            # where that copy lives is what the two servings price apart.
            "vehicles": {"queries": 4, "live_ms": LIVE_MS, "rows": 12_000, "bytes": 0.02e9,
                         "rollup": False, "tail_ms": 600.0, "demo": "warehouse-vs-credible"},
        },
        # The decision's simulation again with one thing changed, written
        # beside it (earlier the same day, so the set's own stays newest).
        "compare": [{"serving": "credible", "demo": "warehouse-vs-credible"},
                    {"freshness": {"trips": 24.0}, "demo": "freshness-refresh-cost"}],
        "build_day": 20,
    },
    {
        "target": "support-desk",
        "serving": "credible",
        "prices": "unknown-bytes",  # list prices, but the warehouse reports no bytes
        "tail_ms": 1000.0, "freshness_hours": 24.0,
        "domains": {
            # Every query compares strings a stored table may not compare as
            # the warehouse does, so each stays live (a collation probe
            # failed), and tail_ms 300 is below its live time: no option
            # meets it, and the closest is shown.
            "tickets": {"queries": 7, "live_ms": (450.0, 760.0), "rows": 1_900_000, "bytes": None,
                        "rollup": True, "string_filters": True, "tail_ms": 300.0,
                        "demo": "no-option-meets"},
            # Forecast as a small stored copy (about STORED), measured after
            # the build at 2 to 3 s: the forecast was wrong.
            "agent_activity": {"report": ("team_load.malloy", 6), "queries": 3, "live_ms": (700.0, 1_400.0),
                               "rows": 900_000, "bytes": None, "rollup": True,
                               "measured_after_build_ms": (2_100.0, 3_000.0),
                               "demo": "forecast-proved-wrong"},
        },
        "build_day": 18,
    },
]
