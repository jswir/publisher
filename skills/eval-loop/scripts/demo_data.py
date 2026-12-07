#!/usr/bin/env python3
"""Fake optimize history for building the optimization data app without
running the loop. Stdlib only.

  python3 eval.py demo-data --days 30 --targets 3 --seed 1 --out <dir>

Writes record.py's tables as CSVs into <dir>, through record.write with every
column checked (R_REFUSE_UNKNOWN_COLUMNS=1, strict), so a column the schema
does not have is refused here as it would be in a real run. Every row names
the scenario that wrote it in its `demo` column. Read them with

  python3 history_model.py --csv <dir> --package <copy of the history package>

What it writes, per target (demo_scenarios.py: made-up packages, domains,
reports and queries, with real measured ranges):

- one latency replay a day (`measurement`, `timing`): each domain's queries,
  live until the target's build day, then answered by the tables the
  simulation picked;
- two simulations, on day 1 and two days before the build, scored by
  simulate.options itself against the target's domain targets (`option`,
  `option_query`, `domain_result`, `price_card`, `source_size`), so the demo
  shows what the real scorer says of that data;
- the build of the picked tables (`build`), and, for a forecast a build
  proved wrong, the measured result beside it (`domain_result`,
  `recorded_from` replay);
- a quality run every third day, for a target with a quality scenario
  (`measurement`, `answer`), whose retrieval split improves after a doc edit.

Same seed, same rows.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import io
import math
import os
import pathlib
import random
import sys
from typing import Any

sys.dont_write_bytecode = True
HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / "eval-answer" / "scripts"))

import config  # noqa: E402
import demo_scenarios as S  # noqa: E402
import record  # noqa: E402
import rules  # noqa: E402
import simulate as sim  # noqa: E402

START = datetime.datetime(2026, 11, 1, 6, 0, tzinfo=datetime.timezone.utc)
ENVIRONMENT = "demo"
HOST = "localhost:4891"
FIELDS = ["region", "category", "channel", "month"]
MEASURE = "total"


def row(table: str, **vals: Any) -> dict[str, Any]:
    """A row with every column of `table`, null where not given. A name the
    table lacks is refused here, before record.write refuses it."""
    cols = record.columns(table)[1:]
    extra = sorted(set(vals) - set(cols))
    if extra:
        raise SystemExit(f"demo_data: {table} has no column {', '.join(extra)}")
    return {**dict.fromkeys(cols), **vals}


def iso(t: datetime.datetime) -> str:
    return t.isoformat(timespec="seconds")


def wf_id(rng: random.Random, at: datetime.datetime) -> str:
    return at.strftime("%y%m%d%H%M%S") + "_" + "%06x" % rng.getrandbits(24)


class FakeCfg:
    """`[performance]` as a set's eval.toml would say it, for simulate.objective."""

    def __init__(self, perf: dict[str, Any]):
        self.perf = perf

    def get(self, section: str, key: str) -> Any:
        return self.perf[key] if key in self.perf else config.BUILTIN.get((section, key))


# ------------------------------------------------------------------ one target

def queries(spec: dict[str, Any], rng: random.Random) -> list[dict[str, Any]]:
    """Every query of the target: each domain's report tiles and other
    queries, each with its live time, its slowest repeat and its bytes."""
    out = []
    for d, ds in spec["domains"].items():
        lo, hi = ds["live_ms"]
        report, n_tiles = ds.get("report") or (None, 0)
        for i in range(n_tiles + ds["queries"]):
            tile = i < n_tiles
            ms = round(rng.uniform(lo, hi), 1)
            grain = sorted(rng.sample(FIELDS, rng.choice((1, 2))))
            qid = f"{d}-{'tile' if tile else 'q'}{i if tile else i - n_tiles:02}"
            q = {"qid": qid, "source": d, "domain": d, "median_ms": ms,
                 # The slowest repeat: within the 4% to 18% over the median a
                 # replay's noise band shows.
                 "max_ms": round(ms * rng.uniform(1.04, 1.18), 1),
                 "min_ms": round(ms * rng.uniform(0.86, 0.97), 1),
                 # A tile runs each time its report opens; a query of its own
                 # a few to a few dozen times a day.
                 "count": rng.randint(30, 60) if tile else rng.randint(2, 30),
                 "modelPath": report if tile else "model.malloy",
                 "served_by": {"kind": "live"}, "served_from": ["none"],
                 "query_cost_bytes": (None if ds["bytes"] is None
                                      else round(ds["bytes"] * rng.uniform(0.02, 0.25))),
                 "query": f"run: {d} -> {{ group_by: {', '.join(grain)}; aggregate: {MEASURE} }}",
                 "shape": {"sourceName": d, "groupedBy": grain, "filteredBy": [], "measures": [MEASURE]},
                 "tags": ["dashboard"] if tile else []}
            if tile:
                q["report"] = report
            if ds.get("string_filters"):
                # It filters on a string a stored table may compare differently.
                q["shape"]["filteredBy"] = ["status"]
                q["compares"] = ["status"]
                q["query"] = q["query"].replace("aggregate:", "where: status = 'open'; aggregate:")
            out.append(q)
    return out


def tables(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """The tables a simulation may pick from: per domain a rollup at the
    grain of its queries, and a stored copy of the source."""
    out = []
    for d, ds in spec["domains"].items():
        if ds.get("rollup"):
            grain = [*FIELDS, *(["status"] if ds.get("string_filters") else [])]
            out.append({"kind": "rollup", "source": d, "grain": grain, "measures": [MEASURE],
                        "rows": 4_800, "name": f"{d}_rollup", "build_ms": S.BUILD_MS_PER_TABLE})
        out.append({"kind": "materialized", "source": d, "rows": ds["rows"], "name": f"{d}_copy",
                    "build_ms": S.BUILD_MS_PER_TABLE})
    return out


def objective(spec: dict[str, Any], serving: str, qs: list[dict[str, Any]],
              freshness: dict[str, float] | None = None) -> dict[str, Any]:
    """The objective a set with this target's eval.toml would give simulate;
    `freshness` replaces some domains' freshness_hours."""
    perf: dict[str, Any] = {"serving": serving, "tail_ms": spec["tail_ms"],
                            "freshness_hours": spec["freshness_hours"],
                            "table_read_ms": S.STORED_MS[1], "max_build_ms_per_day": 4 * 3_600_000.0,
                            **S.CREDIBLE_PRICES,
                            "source_bytes": {d: ds["bytes"] for d, ds in spec["domains"].items() if ds["bytes"]},
                            "domain": {d: {k: ds[k] for k in ("tail_ms", "freshness_hours") if k in ds}
                                       for d, ds in spec["domains"].items()
                                       if "tail_ms" in ds or "freshness_hours" in ds} or None}
    for d, h in (freshness or {}).items():
        perf["domain"] = {**(perf["domain"] or {}), d: {**(perf["domain"] or {}).get(d, {}), "freshness_hours": h}}
    if spec["prices"] == "card":
        perf.update(usd_per_tib_scanned=6.25, min_bytes_per_query=10 * 2 ** 20, usd_per_gb_month=0.02,
                    warehouse_billing="bytes")
    obj = sim.objective(FakeCfg(perf))
    obj.update(joins={}, declared={}, extends={}, join_aliases={}, stored_reads={},
               reports=sorted({q["report"] for q in qs if q.get("report")}),
               probe_gaps={d: "the collation probe of its strings failed"
                           for d, ds in spec["domains"].items() if ds.get("string_filters")})
    # A stored copy a replay already timed: the cold read of a large one.
    measured: dict[str, list[dict[str, Any]]] = {}
    rng = random.Random(spec["target"])
    for q in qs:
        cold = spec["domains"][q["domain"]].get("copy_measured_ms")
        if cold:
            measured[q["qid"]] = [{"warm_ms": round(rng.uniform(*cold)), "kind": "materialized",
                                   "source": q["domain"], "query": q["query"], "run": "demo-cold-read"}]
    obj["measured"] = measured
    return obj


def simulate(spec, qs, serving, freshness=None):
    """simulate.options over the day's replay: the options and their forecasts."""
    obj = objective(spec, serving, qs, freshness)
    opts, preds = sim.options(qs, tables(spec), obj, candidate=False)
    return obj, {"objective": obj, "options": opts, "predictions": preds}


def target_rows(spec: dict[str, Any], days: int, rng: random.Random) -> dict[str, list[dict[str, Any]]]:
    t = spec["target"]
    out: dict[str, list[dict[str, Any]]] = {k: [] for k in (
        "target", "workflow", "step", "measurement", "answer", "timing", "option", "option_query", "build",
        "source_size", "price_card", "domain_result")}
    out["target"].append(row("target", environment=ENVIRONMENT, target=t, revision=1, at=iso(START),
                             quality=bool(spec.get("quality")), latency=True, removed=False,
                             changed_by="demo-data", demo="targets"))
    qs = queries(spec, rng)
    build_day = min(spec["build_day"], days - 1)
    decide_day = max(1, build_day - 2)
    picked: dict[str, Any] | None = None

    def workflow(at: datetime.datetime, demo: str, task: str) -> str:
        """A workflow run of one task, its one step started and done, so
        the app counts it by its kind of work."""
        w = wf_id(rng, at)
        out["workflow"].append(row("workflow", workflow_run_id=w, target=t, origin="local", started_at=iso(at),
                                   base_version="0.1.0", request="demo data", demo=demo))
        for seq, event, when in ((1, "started", at), (2, "ended", at + datetime.timedelta(minutes=20))):
            out["step"].append(row("step", workflow_run_id=w, target=t, seq=seq, task=task,
                                   kind=record.TASK_KIND[task], event=event, at=iso(when),
                                   status="done" if event == "ended" else "", command=False, demo=demo))
        return w

    def record_sim(day: int, serving: str, demo: str, minute: int = 0,
                   freshness: dict[str, float] | None = None, tag: str = "") -> dict[str, Any]:
        at = START + datetime.timedelta(days=day, hours=2, minutes=minute)
        w = workflow(at, demo, "improve-latency")
        replay = f"l-{w}-1"
        obj, s = simulate(spec, qs, serving, freshness)
        sid = f"sim-{t}-d{day:02}-{tag or serving}"
        base = {"workflow_run_id": w, "target": t, "run_id": replay, "simulation_id": sid}
        for o in s["options"]:
            out["option"].append(row("option", **base, **{k: _cell(o.get(k)) for k in record.columns("option")
                                                          if k in o and k not in base and k != "key"},
                                     demo=demo))
        for p in s["predictions"]:
            if p["option"] not in [o["option"] for o in s["options"]]:
                continue
            out["option_query"].append(row(
                "option_query", **base, option=p["option"], query_id=p["qid"], source_name=p["source"],
                times_run=p["count"], before_ms=p["before_ms"], predicted_ms=p["predicted_ms"],
                covered=p["covered"], stored_table=p.get("table"), why_not=p.get("why_not"),
                bytes=p.get("bytes"), demo=demo))
        for d in sim.domain_rows(s):
            out["domain_result"].append(row(
                "domain_result", **base, recorded_from="forecast",
                **{k: d[k] for k in sim.DOMAIN_COLUMNS},
                # A variant's rows are the variant's; the set's own, its domain's scenario.
                demo=demo if tag else d_demo(spec, d["domain"], demo)))
        out["price_card"].append(row("price_card", workflow_run_id=w, target=t, at=iso(at),
                                     **{c: obj.get(c) for c, _, _ in sim.costmodel.PRICE_CARD},
                                     demo=demo))
        for d, ds in spec["domains"].items():
            out["source_size"].append(row("source_size", workflow_run_id=w, target=t, run_id=replay,
                                          simulation_id=sid, source=d, kind="source", grain=record.ALL_ROWS,
                                          measured_at=iso(at), rows=ds["rows"],
                                          bytes=None if ds["bytes"] is None else int(ds["bytes"]),
                                          method="replay_count", demo=demo))
        return {**s, "workflow_run_id": w, "simulation_id": sid, "replay": replay, "at": at}

    for day in range(days):
        at = START + datetime.timedelta(days=day)
        if day in (1, decide_day):
            s = record_sim(day, spec["serving"], "simulation")
            for i, c in enumerate(spec.get("compare") or [] if day == decide_day else []):
                record_sim(day, c.get("serving") or spec["serving"], c["demo"], minute=-30 * (i + 1),
                           freshness=c.get("freshness"), tag=c["demo"])
            if day == decide_day:
                picked = s
        built = picked is not None and day >= build_day
        chosen = sim.pick(picked) if built else None
        answered = {p["qid"]: p for p in (picked or {}).get("predictions", [])
                    if chosen and p["option"] == chosen["option"] and p["covered"]}
        w = workflow(at, "daily-replay", "measure-latency")
        run_id = f"l-{w}-1"
        out["measurement"].append(row(
            "measurement", run_id=run_id, workflow_run_id=w, target=t, seq=1, kind="latency", role="baseline",
            base_version="0.1.0", started_at=iso(at), ended_at=iso(at + datetime.timedelta(minutes=4)),
            status="done", selection="all", package=t, host=HOST, environment=ENVIRONMENT, published=True,
            workload_sha=hashlib.sha256(t.encode()).hexdigest()[:16], demo="daily-replay"))
        for q in qs:
            noise = rng.uniform(0.92, 1.08)
            p = answered.get(q["qid"])
            ds = spec["domains"][q["domain"]]
            if p:
                wrong = ds.get("measured_after_build_ms")
                ms = rng.uniform(*wrong) if wrong else p["predicted_ms"] * noise
                lake = p.get("ran_on") == sim.LAKE
                served, engine, table, by = ("extract" if lake else "database", rules.LAKE if lake
                                             else rules.WAREHOUSE, p.get("table"), 0)
            else:
                ms, served, engine, table, by = q["median_ms"] * noise, "none", rules.WAREHOUSE, None, \
                    q["query_cost_bytes"]
            demo = ds["demo"]
            out["timing"].append(row(
                "timing", run_id=run_id, workflow_run_id=w, target=t, query_id=q["qid"], source_name=q["source"],
                median_ms=round(ms, 1), max_ms=round(ms * q["max_ms"] / q["median_ms"], 1),
                min_ms=round(ms * q["min_ms"] / q["median_ms"], 1), served_from=served, bytes=by,
                rows_sha=hashlib.sha256(q["qid"].encode()).hexdigest()[:16], stable=True, error=None,
                query_text=q["query"], times_run=q["count"], table_id=table, engine=engine,
                tags=",".join(q["tags"]) or None, demo=demo))
        if built and day == build_day:
            for i, b in enumerate(chosen.get("builds") or []):
                ms = b["ms"] * rng.uniform(0.9, 1.1) if b["ms"] is not None else None
                out["build"].append(row(
                    "build", build_id=f"{w}-b{i}", workflow_run_id=w, target=t, recorded_from="replay",
                    run_id=run_id, simulation_id=picked["simulation_id"], option=chosen["option"],
                    source=b["source"], kind=b["kind"], grain=b["grain"] or None, table_id=b["table"],
                    physical_table=f"{b['table']}_v1", storage_destination=None if b["location"] != sim.LAKE
                    else "credible_storage", started_at=iso(at), ended_at=iso(at + datetime.timedelta(
                        milliseconds=ms or 0)), build_ms=None if ms is None else round(ms),
                    rows=4_800 if b["kind"] == "rollup" else None, scanned_bytes=b["bytes"] and int(b["bytes"]),
                    stored_bytes=None, status="built", refresh=f"every {24 / b['per_day']:g} h",
                    serving_state="serves", data_as_of=iso(at), demo=spec["domains"][b["source"]]["demo"]))
            # What a replay of the built option measured, per domain, beside
            # its forecast: the scorer run over the measured times.
            measured = [{**q, "median_ms": x["median_ms"], "max_ms": x["max_ms"], "served_by": {
                "kind": "rollup" if x["table_id"] else "live", "tableId": x["table_id"]}}
                for q, x in zip(qs, out["timing"][-len(qs):])]
            obj = objective(spec, spec["serving"], qs)
            o, _ = sim.score(measured, [], obj, "replay")
            for d in o["domains"]:
                fr = next(r for r in out["domain_result"] if r["simulation_id"] == picked["simulation_id"]
                          and r["option"] == chosen["option"] and r["domain"] == d["domain"])
                out["domain_result"].append(row(
                    "domain_result", **{k: fr[k] for k in ("workflow_run_id", "target", "simulation_id",
                                                           "option", "serving", "freshness_hours", "tail_ms",
                                                           "staleness_hours", "refreshes_per_day",
                                                           "option_usd_per_day", "price_basis", "closest",
                                                           "chosen")},
                    run_id=run_id, domain=d["domain"], recorded_from="replay", p95_ms=d["p95_ms"],
                    p95_basis="measured", queries=d["queries"], runs_per_day=d["runs_per_day"],
                    slowest_tile=d["slowest_tile"], slowest_tile_ms=d["slowest_tile_ms"],
                    slowest_report=d["slowest_report"], report_load_ms=d["report_load_ms"],
                    report_tiles=d["report_tiles"], report_load_basis=d["report_load_basis"],
                    meets=d["meets"], why_not=d["why_not"], demo=d_demo(spec, d["domain"], "measured-after-build")))
        if spec.get("quality") and day % 3 == 0:
            quality(spec, day, out, workflow, rng)
    return out


def d_demo(spec: dict[str, Any], domain: str, fallback: str) -> str:
    return (spec["domains"].get(domain) or {}).get("demo") or fallback


def _cell(v: Any) -> Any:
    return None if isinstance(v, (list, dict)) else v


def quality(spec, day, out, workflow, rng) -> None:
    """One quality run: each question answered once, search finding every
    entity its key needs at the rate before or after the doc edit."""
    t, qspec = spec["target"], spec["quality"]
    at = START + datetime.timedelta(days=day, hours=1)
    w = workflow(at, qspec["demo"], "measure-quality")
    run_id = f"q-{w}-1a"
    out["measurement"].append(row(
        "measurement", run_id=run_id, workflow_run_id=w, target=t, seq=1, kind="quality", role="baseline",
        check_n=1, side="a", base_version="0.1.0", started_at=iso(at),
        ended_at=iso(at + datetime.timedelta(minutes=18)), status="done", selection="all",
        selection_requested="all", answerer_model="demo-answerer", judge_model="demo-judge", package=t,
        host=HOST, environment=ENVIRONMENT, published=True, demo=qspec["demo"]))
    found = qspec["found_after"] if day >= qspec["edit_day"] else qspec["found_before"]
    for i in range(qspec["questions"]):
        complete = rng.random() < found
        passed = rng.random() < (0.88 if complete else 0.3)
        outcome = "pass" if passed else "fail"
        out["answer"].append(row(
            "answer", run_id=run_id, workflow_run_id=w, target=t, qid=f"demo-q{i:02}", attempt=1,
            split=("dev", "holdout", "test")[i % 3], verdict="match" if passed else "no_match", passed=passed,
            outcome=outcome, retrieval="complete" if complete else "short",
            retrieval_recall=1.0 if complete else round(rng.uniform(0.3, 0.8), 2),
            seconds=round(rng.uniform(20, 90), 1), turns=rng.randint(3, 9), tool_calls=rng.randint(2, 8),
            scorer="llm", judge_votes="match" if passed else "no_match", demo=qspec["demo"]))


# ------------------------------------------------------------------ main

def generate(days: int, targets: int, seed: int) -> dict[str, dict[str, list[dict[str, Any]]]]:
    rng = random.Random(seed)
    return {spec["target"]: target_rows(spec, days, rng) for spec in S.TARGETS[:targets]}


def write(out_dir: pathlib.Path, got: dict[str, dict[str, list[dict[str, Any]]]]) -> dict[str, int]:
    """Every table through record.write, strict, one batch per target."""
    os.environ[record.REFUSE_UNKNOWN_COLUMNS] = "1"
    counts: dict[str, int] = {}
    with contextlib.redirect_stdout(io.StringIO()):
        for t, tables_ in got.items():
            for table, rows_ in tables_.items():
                record.write(out_dir, table, f"demo_{record.slug(t)}", rows_, strict=True)
                counts[table] = counts.get(table, 0) + len(rows_)
    return counts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--targets", type=int, default=3, help=f"how many targets, 1 to {len(S.TARGETS)}")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out", type=pathlib.Path, required=True)
    a = ap.parse_args(argv)
    if not 1 <= a.targets <= len(S.TARGETS):
        ap.error(f"Invalid --targets {a.targets}: expected 1 to {len(S.TARGETS)}. Fix: --targets 3")
    if a.days < 4:
        ap.error(f"Invalid --days {a.days}: expected at least 4, for a simulation, a build and a replay "
                 f"after it. Fix: --days 30")
    counts = write(a.out, generate(a.days, a.targets, a.seed))
    print(f"demo data: {sum(counts.values()):,} rows in {a.out}: "
          + ", ".join(f"{t} {n:,}" for t, n in sorted(counts.items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
