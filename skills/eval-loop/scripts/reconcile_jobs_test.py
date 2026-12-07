"""reconcile_jobs.py: a replay's reported bytes against BigQuery's job log."""
import json
import pathlib
import sys
import types
import unittest
import unittest.mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import reconcile_jobs as rj  # noqa: E402

ROWS = [{"qid": "a", "correlation_ids": ["c1", "c2"], "cost_bytes_calls": [100, 100]},
        {"qid": "b", "correlation_ids": ["c3"], "cost_bytes_calls": [None]},
        {"qid": "c", "correlation_ids": ["c4"], "cost_bytes_calls": [50]},
        {"qid": "d"}]
JOBS = [{"query_id": "c1", "job_id": "j1", "total_bytes_processed": "110", "total_bytes_billed": "10485760"},
        {"query_id": "c2", "job_id": "j2", "total_bytes_processed": "90", "total_bytes_billed": "10485760"},
        {"query_id": "c3", "job_id": "j3", "total_bytes_processed": "7", "total_bytes_billed": "10485760"}]


def bq(stdout="", code=0, stderr=""):
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return types.SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)
    run.calls = calls
    return run


class Reconcile(unittest.TestCase):
    def test_each_query_s_jobs_are_summed_and_set_beside_what_it_reported(self):
        got = rj.reconcile(ROWS, JOBS)
        by = {q["qid"]: q for q in got["queries"]}
        self.assertEqual((by["a"]["reported_bytes"], by["a"]["processed_bytes"], by["a"]["pct_diff_processed"]),
                         (200, 200, 0.0))
        # A call that reported nothing is unknown, never 0.
        self.assertIsNone(by["b"]["reported_bytes"])
        # A call no job matched is counted as unmatched; the log's bytes stay unknown.
        self.assertEqual((by["c"]["calls_matched"], by["c"]["processed_bytes"]), (0, None))
        self.assertEqual((got["calls"], got["calls_matched"], got["compared"]), (4, 3, 1))
        self.assertEqual(got["total"]["billed_bytes"], 2 * 10485760)
        self.assertEqual(got["total"]["pct_diff_billed"], -100.0)

    def test_with_every_call_s_bytes_null_the_total_is_unknown_not_0(self):
        # The live shape: a replay through a proxy whose host reports no
        # bytes, so every call's are null, and no job matched.
        rows = [{"qid": "a", "correlation_ids": ["c1", "c2", "c3"], "cost_bytes_calls": [None] * 3},
                {"qid": "b", "correlation_ids": ["c4", "c5", "c6"], "cost_bytes_calls": [None] * 3}]
        got = rj.reconcile(rows, [])
        self.assertEqual(got["total"], {"reported_bytes": None, "processed_bytes": None,
                                        "billed_bytes": None, "calls_unreported": 6,
                                        "pct_diff_processed": None, "pct_diff_billed": None})
        self.assertEqual(rj.lines({"project": "p", "region": "us", **got})[1:], [
            "  no query compared: reported bytes unknown",
            "  6 of 6 timed calls reported no bytes (unknown, not 0)"])

    def test_a_job_with_no_byte_count_makes_its_query_s_unknown(self):
        jobs = [{**JOBS[0]}, {**JOBS[1], "total_bytes_processed": None}]
        by = {q["qid"]: q for q in rj.reconcile(ROWS, jobs)["queries"]}
        self.assertEqual((by["a"]["processed_bytes"], by["a"]["billed_bytes"]), (None, 2 * 10485760))

    def test_the_sql_reads_the_label_and_refuses_an_unsafe_id(self):
        sql = rj.jobs_sql("my-proj", "us", ["c1", "x'; drop"], "2026-12-01T00:00:00Z")
        self.assertIn("`my-proj`.`region-us`.INFORMATION_SCHEMA.JOBS", sql)
        self.assertIn("l.key = 'query_id' AND l.value IN ('c1')", sql)
        self.assertIn("TIMESTAMP('2026-12-01T00:00:00Z')", sql)
        with self.assertRaises(ValueError):
            rj.jobs_sql("p`x", "us", ["c1"])

    def test_the_job_rows_are_read_past_bq_s_warnings(self):
        run = bq("warning: something\n" + json.dumps(JOBS) + "\n")
        self.assertEqual(rj.fetch("SELECT 1", "p", run), (JOBS, None))
        self.assertNotIn("--dry_run", run.calls[0])
        self.assertEqual(rj.fetch("SELECT 1", "p", bq(code=1, stderr="Access Denied"))[0], None)


class Run(unittest.TestCase):
    def test_without_bigquery_access_it_skips_and_says_why(self):
        with unittest.mock.patch.object(rj.dry_run_bytes, "bigquery_access",
                                        return_value=(None, "through a proxy")):
            self.assertEqual(rj.run("http://x", "e", "p", ROWS, "us", runner=bq("[]")),
                             {"skipped": "through a proxy"})
        self.assertIn("no correlation ids", rj.run("http://x", "e", "p", [{"qid": "a"}], "us")["skipped"])

    def test_the_report_states_the_match_and_the_difference(self):
        with unittest.mock.patch.object(rj.dry_run_bytes, "bigquery_access", return_value=("proj", None)):
            got = rj.run("http://x", "e", "p", ROWS, "us", runner=bq(json.dumps(JOBS)))
        self.assertEqual(rj.lines(got), [
            "job log (proj, region-us): 3 of 4 timed calls matched a job by its query_id label",
            "  1 queries compared: reported 200 bytes; the log says 200 processed (+0%) and "
            "20,971,520 billed (-100%)",
            "  1 of 4 timed calls reported no bytes (unknown, not 0)"])
        self.assertEqual(rj.lines({"skipped": "no bq"}), ["job log: skipped: no bq"])

    def test_through_a_proxy_bq_project_reads_the_job_log_directly(self):
        drb = rj.dry_run_bytes
        proxy = [{"name": "bq", "type": "publisher"}]
        with unittest.mock.patch.object(drb.shutil, "which", return_value="/usr/bin/bq"), \
                unittest.mock.patch.object(drb.publisher_rest, "get_json", return_value=proxy):
            skipped = rj.run("http://x", "e", "p", ROWS, "us", runner=bq(json.dumps(JOBS)))
            run = bq(json.dumps(JOBS))
            got = rj.run("http://x", "e", "p", ROWS, "us", project="mine-1", runner=run)
        self.assertIn("through a proxy", skipped["skipped"])
        self.assertEqual((got["project"], got["calls_matched"]), ("mine-1", 3))
        self.assertIn("--project_id=mine-1", run.calls[0])
        self.assertIn("`mine-1`.`region-us`.INFORMATION_SCHEMA.JOBS", run.calls[0][-1])


if __name__ == "__main__":
    unittest.main()
