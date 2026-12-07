"""demo_data.py: the fake history is written strictly, every row says it is a
demo, and each scenario comes out as its scenario file says."""
import csv
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import demo_data  # noqa: E402
import eval as eval_py  # noqa: E402
import record  # noqa: E402


def rows(d: pathlib.Path, table: str) -> list[dict]:
    out = []
    for f in sorted(d.glob(f"{record.PREFIX}{table}__*.csv")):
        with f.open() as fh:
            out += list(csv.DictReader(fh))
    return out


class DemoData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = pathlib.Path(cls.tmp.name) / "demo"
        assert eval_py.main(["demo-data", "--days", "30", "--targets", "3", "--seed", "1",
                             "--out", str(cls.out)]) == 0

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_every_row_has_every_column_and_names_its_scenario(self):
        for table in ("target", "workflow", "measurement", "answer", "timing", "option", "option_query",
                      "build", "source_size", "price_card", "domain_result"):
            got = rows(self.out, table)
            self.assertTrue(got, table)
            self.assertEqual(list(got[0]), record.columns(table), table)
            self.assertTrue(all(r["demo"] for r in got), table)

    def test_the_same_seed_writes_the_same_rows(self):
        again = pathlib.Path(self.tmp.name) / "again"
        demo_data.main(["--days", "30", "--seed", "1", "--out", str(again)])
        for f in sorted(self.out.glob("*.csv")):
            self.assertEqual(f.read_bytes(), (again / f.name).read_bytes(), f.name)

    def picked(self, target):
        """The decision's chosen option per domain, forecast and replay."""
        sims = sorted({r["simulation_id"] for r in rows(self.out, "domain_result")
                       if r["target"] == target and "-d01-" not in r["simulation_id"]
                       and r["simulation_id"].endswith(("-credible", "-warehouse"))})
        return {(r["domain"], r["recorded_from"]): r for r in rows(self.out, "domain_result")
                if r["simulation_id"] == sims[-1] and r["chosen"] == "true"}

    def test_a_dashboard_misses_on_concurrency_alone_until_a_rollup(self):
        base = next(r for r in rows(self.out, "domain_result") if r["target"] == "shop-analytics"
                    and r["option"] == "baseline" and r["domain"] == "orders")
        self.assertLess(float(base["slowest_tile_ms"]), 1000)
        self.assertGreater(float(base["report_load_ms"]), 1000)
        self.assertIn("20 tiles loading together; an estimate", base["why_not"])
        got = self.picked("shop-analytics")[("orders", "forecast")]
        self.assertEqual((got["option"], got["meets"]), ("cheapest", "true"))

    def test_a_big_table_cold_in_storage_loses_to_a_rollup(self):
        copy = next(r for r in rows(self.out, "domain_result") if r["target"] == "shop-analytics"
                    and r["option"] == "materialized-order_items-all" and r["domain"] == "order_items")
        self.assertGreater(float(copy["p95_ms"]), 16_000)
        chosen = next(r for r in rows(self.out, "option") if r["target"] == "shop-analytics"
                      and r["option"] == "cheapest")
        self.assertIn("rollup", chosen["kind"])

    def test_a_domain_no_option_meets_shows_the_closest_and_what_misses(self):
        got = self.picked("support-desk")
        self.assertEqual(got[("tickets", "forecast")]["option"], "closest")
        self.assertEqual(got[("tickets", "forecast")]["closest"], "true")
        self.assertIn("domain tickets: its slowest 5% of runs", got[("tickets", "forecast")]["why_not"])
        # Its queries filter on strings, so every option leaves them live.
        why = {r["why_not"] for r in rows(self.out, "option_query")
               if r["target"] == "support-desk" and r["source_name"] == "tickets" and r["why_not"]}
        self.assertTrue(why and all("COLLATION_PROBE" in w for w in why), why)

    def test_a_forecast_a_replay_proved_wrong_sits_beside_it(self):
        got = self.picked("support-desk")
        f, m = got[("agent_activity", "forecast")], got[("agent_activity", "replay")]
        self.assertEqual((f["meets"], f["p95_basis"]), ("true", "forecast"))
        self.assertEqual((m["meets"], m["p95_basis"]), ("false", "measured"))
        self.assertGreater(float(m["p95_ms"]), 2000)

    def test_a_stricter_freshness_costs_more_and_the_two_servings_price_apart(self):
        dr = [r for r in rows(self.out, "domain_result") if r["target"] == "fleet-ops"
              and r["chosen"] == "true" and r["domain"] == "trips" and r["recorded_from"] == "forecast"]
        by = {r["simulation_id"].split("-d18-")[-1]: r for r in dr if "-d18-" in r["simulation_id"]}
        self.assertEqual((by["warehouse"]["refreshes_per_day"], by["freshness-refresh-cost"]["refreshes_per_day"]),
                         ("12.0", "1.0"))
        self.assertGreater(float(by["warehouse"]["option_usd_per_day"]),
                           float(by["freshness-refresh-cost"]["option_usd_per_day"]))
        self.assertEqual((by["warehouse"]["serving"], by["warehouse-vs-credible"]["serving"]),
                         ("warehouse", "credible"))
        self.assertNotEqual(by["warehouse"]["option_usd_per_day"], by["warehouse-vs-credible"]["option_usd_per_day"])

    def test_prices_list_card_and_unknown_bytes(self):
        basis = {r["target"]: r["price_basis"] for r in rows(self.out, "price_card")}
        self.assertEqual(basis, {"shop-analytics": "price_card", "fleet-ops": "list_price",
                                 "support-desk": "list_price"})
        support = {r["option_usd_per_day"] for r in rows(self.out, "domain_result") if r["target"] == "support-desk"}
        self.assertEqual(support, {""})
        self.assertTrue(any(r["bytes"] == "" for r in rows(self.out, "timing") if r["target"] == "support-desk"))

    def test_retrieval_improves_after_the_doc_edit(self):
        by_run: dict[str, list[str]] = {}
        when = {m["run_id"]: m["started_at"] for m in rows(self.out, "measurement") if m["kind"] == "quality"}
        for a in rows(self.out, "answer"):
            by_run.setdefault(a["run_id"], []).append(a["retrieval"])
        share = [sum(x == "complete" for x in v) / len(v) for _, v in sorted(by_run.items(), key=lambda kv: when[kv[0]])]
        self.assertLess(sum(share[:4]) / 4, sum(share[-4:]) / 4)


if __name__ == "__main__":
    unittest.main()
