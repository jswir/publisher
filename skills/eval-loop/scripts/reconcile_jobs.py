#!/usr/bin/env python3
"""Compare the bytes a replay's queries reported with what BigQuery's own
job log says they scanned and billed. Read-only and optional: used by
`simulate --check ... --reconcile-jobs`. Stdlib only.

Publisher labels each BigQuery job it runs with `query_id`, the
`queryCorrelationId` the query's answer carries, and a replay keeps one id
per timed call (`correlation_ids`). This reads
`region-<region>.INFORMATION_SCHEMA.JOBS` for those labels, adds up each
query's jobs, and sets them beside the bytes the calls reported
(`cost_bytes_calls`).

It needs direct BigQuery access, as a dry run does
(dry_run_bytes.bigquery_access). Without it, it skips and says why.
Reading the job log is a real query: BigQuery bills it at its minimum.
"""
from __future__ import annotations

import json
import re
import subprocess
from typing import Any, Callable

import dry_run_bytes

# An id is written into the SQL as a string, so only these characters pass.
SAFE_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
SAFE_REGION = re.compile(r"^[a-z0-9-]{2,40}$")
SAFE_PROJECT = re.compile(r"^[a-z0-9.:-]{4,64}$")


def correlation_ids(rows: list[dict[str, Any]]) -> dict[str, str]:
    """Each timed call's correlation id, to the query it belongs to. The
    warm-up call is left out: the replay does not count its bytes."""
    out: dict[str, str] = {}
    for r in rows:
        for cid in r.get("correlation_ids") or []:
            if isinstance(cid, str) and SAFE_ID.match(cid):
                out[cid] = r["qid"]
    return out


def jobs_sql(project: str, region: str, ids: list[str], since: str | None = None) -> str:
    """The read of the job log: one row per job labelled with one of `ids`."""
    if not SAFE_PROJECT.match(project) or not SAFE_REGION.match(region):
        raise ValueError(f"Invalid BigQuery project or region: {project!r}, {region!r}")
    quoted = ", ".join(f"'{i}'" for i in ids if SAFE_ID.match(i))
    when = ""
    if since and re.match(r"^\d{4}-\d{2}-\d{2}([T ][\d:.]+)?(Z|[+-]\d{2}:?\d{2})?$", since):
        # A job starts after the replay does; the day before allows for clocks.
        when = f"\n  AND creation_time >= TIMESTAMP_SUB(TIMESTAMP('{since}'), INTERVAL 1 DAY)"
    return (f"SELECT l.value AS query_id, job_id, total_bytes_processed, total_bytes_billed, cache_hit\n"
            f"FROM `{project}`.`region-{region}`.INFORMATION_SCHEMA.JOBS AS j, UNNEST(j.labels) AS l\n"
            f"WHERE l.key = 'query_id' AND l.value IN ({quoted}){when}")


def fetch(sql: str, project: str, run: Callable[..., Any] = subprocess.run) -> tuple[list[dict[str, Any]] | None, str | None]:
    """(the job rows, None), or (None, why not)."""
    try:
        p = run(["bq", f"--project_id={project}", "--format=json", "query", "--use_legacy_sql=false",
                 "--max_rows=100000", sql], capture_output=True, text=True, timeout=300)
    except Exception as e:                                  # noqa: BLE001
        return None, f"bq did not run: {str(e)[:200]}"
    if p.returncode != 0:
        return None, f"the job log read failed: {(p.stderr or p.stdout or '').strip()[-300:]}"
    for line in reversed((p.stdout or "").splitlines()):
        try:
            got = json.loads(line)
        except ValueError:
            continue
        if isinstance(got, list):
            return got, None
    return [], None


def num(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def pct_diff(reported: float | None, logged: float | None) -> float | None:
    """How far the reported bytes are from the job log's, as a percentage of
    the log's. None when either is unknown or the log says 0."""
    if reported is None or not logged:
        return None
    return round((reported - logged) / logged * 100, 2)


def reconcile(rows: list[dict[str, Any]], jobs: list[dict[str, Any]]) -> dict[str, Any]:
    """Per query and in total: the bytes its calls reported, and what the job
    log says its jobs processed and billed. A call no job matched is counted,
    never read as 0 bytes."""
    owner = correlation_ids(rows)
    by_id: dict[str, list[dict[str, Any]]] = {}
    for j in jobs:
        by_id.setdefault(str(j.get("query_id")), []).append(j)
    queries = []
    for r in rows:
        ids = [c for c in r.get("correlation_ids") or [] if c in owner]
        if not ids:
            continue
        found = [j for c in ids for j in by_id.get(c, [])]
        calls = r.get("cost_bytes_calls") or []
        known = [b for b in calls if isinstance(b, (int, float))]
        reported = sum(known) if known and len(known) == len(calls) else None
        processed = job_total(found, "total_bytes_processed")
        billed = job_total(found, "total_bytes_billed")
        queries.append({"qid": r["qid"], "calls": len(ids),
                        "calls_matched": sum(1 for c in ids if c in by_id), "jobs": len(found),
                        "reported_bytes": reported, "processed_bytes": processed, "billed_bytes": billed,
                        "pct_diff_processed": pct_diff(reported, processed),
                        "pct_diff_billed": pct_diff(reported, billed)})
    whole = [q for q in queries if q["calls_matched"] == q["calls"] and q["reported_bytes"] is not None
             and q["processed_bytes"] is not None and q["billed_bytes"] is not None]
    # With no query compared, every total is unknown, not 0.
    rep = sum(q["reported_bytes"] for q in whole) if whole else None
    proc = sum(q["processed_bytes"] for q in whole) if whole else None
    bill = sum(q["billed_bytes"] for q in whole) if whole else None
    return {"calls": len(owner), "calls_matched": sum(q["calls_matched"] for q in queries),
            "queries": queries, "compared": len(whole),
            "total": {"reported_bytes": rep, "processed_bytes": proc, "billed_bytes": bill,
                      # Timed calls that reported no bytes: what they read is unknown.
                      "calls_unreported": calls_unreported(rows),
                      "pct_diff_processed": pct_diff(rep, proc),
                      "pct_diff_billed": pct_diff(rep, bill)}}


def calls_unreported(rows: list[dict[str, Any]]) -> int:
    """How many timed calls reported no bytes."""
    return sum(1 for r in rows for b in r.get("cost_bytes_calls") or []
               if not isinstance(b, (int, float)))


def job_total(found: list[dict[str, Any]], key: str) -> int | None:
    """The jobs' bytes added up. None when there are no jobs, or when a job
    gives no number for `key`: one unknown makes the sum unknown."""
    got = [num(j.get(key)) for j in found]
    if not got or any(n is None for n in got):
        return None
    return sum(got)  # type: ignore[arg-type]


def run(base: str, environment: str, package: str, rows: list[dict[str, Any]], region: str,
        project: str | None = None, since: str | None = None,
        runner: Callable[..., Any] = subprocess.run) -> dict[str, Any]:
    """Reconcile a replay against the job log, or `{"skipped": why}`."""
    ids = sorted(correlation_ids(rows))
    if not ids:
        return {"skipped": "the replay recorded no correlation ids (a server too old to send them, "
                           "or a replay from before they were kept)"}
    proj, why = dry_run_bytes.bigquery_access(base, environment, package, project)
    if proj is None:
        return {"skipped": why}
    try:
        sql = jobs_sql(proj, region, ids, since)
    except ValueError as e:
        return {"skipped": str(e)}
    jobs, err = fetch(sql, proj, runner)
    if jobs is None:
        return {"skipped": err}
    return {"project": proj, "region": region, **reconcile(rows, jobs)}


def lines(got: dict[str, Any] | None) -> list[str]:
    """The confirm report's lines for a reconcile."""
    if not got:
        return []
    if got.get("skipped"):
        return [f"job log: skipped: {got['skipped']}"]
    t = got["total"]
    out = [f"job log ({got['project']}, region-{got['region']}): {got['calls_matched']} of "
           f"{got['calls']} timed calls matched a job by its query_id label"]
    if got["compared"]:
        out.append(f"  {got['compared']} queries compared: reported {t['reported_bytes']:,} bytes; the log "
                   f"says {t['processed_bytes']:,} processed ({t['pct_diff_processed']:+g}%) and "
                   f"{t['billed_bytes']:,} billed ({t['pct_diff_billed']:+g}%)"
                   if t["pct_diff_processed"] is not None and t["pct_diff_billed"] is not None else
                   f"  {got['compared']} queries compared: the log says 0 bytes processed")
    else:
        out.append("  no query compared: reported bytes unknown")
    if t.get("calls_unreported"):
        out.append(f"  {t['calls_unreported']} of {got['calls']} timed calls reported no bytes "
                   "(unknown, not 0)")
    return out
