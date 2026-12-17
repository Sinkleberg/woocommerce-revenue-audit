"""Independent fixture truth, boundary, validation, and repeat-run checks."""
from copy import deepcopy
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from audit import HERE, InputError, read_inputs, reconcile, run
from report import render_html


class AuditTest(unittest.TestCase):
    def setUp(self):
        self.window, self.orders, self.refunds, self.events = read_inputs(HERE / "fixtures")

    def audit(self):
        return reconcile(self.window, self.orders, self.refunds, self.events)

    def pick(self, order_id, reason, result=None):
        report = self.audit() if result is None else result
        return next(row for row in report["details"] if row["order_id"] == order_id and row["reason"] == reason)

    def test_fixture_matches_manual_control_totals_and_bridge(self):
        report = self.audit()
        self.assertEqual(report["totals"], {
            "store_gross_net_cents": 73872, "store_merchandise_net_cents": 63000,
            "analytics_raw_net_cents": 80800, "raw_gap_cents": -6928, "merchandise_gap_cents": -17800,
            "shipping_and_tax_basis_cents": 10872, "unallocated_cents": 0, "store_paid_orders": 6,
            "store_refunds": 3, "analytics_events": 12, "review_rows": 6,
        })
        self.assertEqual({row["reason"]: (row["rows"], row["adjustment_cents"]) for row in report["bridge"]}, {
            "duplicate_purchase": (1, -12000), "period_boundary": (3, -4000), "missing_purchase": (1, 20000),
            "missing_items": (1, 500), "conflicting_events": (1, -14500), "unpaid_purchase": (1, -4000),
            "missing_store": (1, -4500), "unlinked_event": (1, 700),
        })

    def test_exact_period_boundaries_and_out_of_window_evidence(self):
        report = self.audit()
        self.assertEqual(report["period"]["start_utc"], "2026-01-01T05:00:00Z")
        self.assertEqual(report["period"]["end_utc_exclusive"], "2026-02-01T05:00:00Z")
        start = self.pick("5106", "period_boundary", report)
        self.assertEqual(start["store_source"]["timestamp_utc"], report["period"]["start_utc"])
        self.assertTrue(start["store_source"]["in_window"])
        self.assertEqual(start["outside_events"][0]["event_id"], "EV-106")
        self.assertEqual(start["adjustment_cents"], 5000)
        end = self.pick("5105", "period_boundary", report)
        self.assertEqual(end["store_source"]["timestamp_utc"], report["period"]["end_utc_exclusive"])
        self.assertFalse(end["store_source"]["in_window"])
        self.assertEqual(end["included_events"][0]["event_id"], "EV-105")
        self.assertEqual(end["adjustment_cents"], -6000)
        refund = self.pick("5101", "period_boundary", report)
        self.assertEqual(refund["refund_id"], "8101")
        self.assertEqual(refund["outside_events"][0]["timestamp_utc"], report["period"]["end_utc_exclusive"])
        self.assertEqual(refund["adjustment_cents"], -3000)

    def test_refund_amounts_stay_signed_and_keep_relationships(self):
        report = self.audit()
        prior_order_refund = self.pick("5100", "matched", report)
        self.assertEqual(prior_order_refund["refund_id"], "8103")
        self.assertEqual(prior_order_refund["store_source"]["gross_cents"], -2160)
        self.assertEqual(prior_order_refund["store_merchandise_cents"], -2000)
        self.assertEqual(prior_order_refund["included_events"][0]["amount_cents"], -2000)
        self.assertFalse(any(row["order_id"] == "5100" and row["refund_id"] is None for row in report["details"]))
        unresolved = self.pick("5102", "unlinked_event", report)
        self.assertEqual(unresolved["included_events"][0]["event_id"], "EV-114")
        self.assertIsNone(unresolved["refund_id"])
        self.assertEqual(unresolved["adjustment_cents"], 700)
        self.assertEqual(unresolved["state"], "review")

    def test_duplicate_evidence_and_uncertain_cases_are_distinct(self):
        report = self.audit()
        repeated = self.pick("5101", "duplicate_purchase", report)
        self.assertEqual([event["event_id"] for event in repeated["included_events"]], ["EV-102"])
        self.assertEqual(self.pick("5101", "matched", report)["included_events"][0]["event_id"], "EV-101")
        conflict = self.pick("5107", "conflicting_events", report)
        self.assertEqual([e["event_id"] for e in conflict["included_events"]], ["EV-107", "EV-108"])
        self.assertEqual(conflict["adjustment_cents"], -14500)
        self.assertEqual(conflict["state"], "review")
        missing = self.pick("5104", "missing_items", report)
        self.assertEqual(missing["included_events"][0]["items_cents"], {})
        self.assertEqual(missing["adjustment_cents"], 500)
        self.assertEqual(missing["state"], "review")

    def test_same_total_wrong_transactions_still_trigger_review(self):
        original = self.audit()
        events = {event["event_id"]: event for event in self.events}
        events["EV-103"]["value"] = events["EV-103"]["items"][0]["line_value"] = "90.00"
        events["EV-104"]["value"] = "80.00"
        result = self.audit()
        self.assertEqual(original["totals"]["raw_gap_cents"], result["totals"]["raw_gap_cents"])
        self.assertEqual(result["totals"]["unallocated_cents"], 0)
        self.assertEqual(self.pick("5102", "item_discrepancy", result)["adjustment_cents"], -1000)
        self.assertEqual(self.pick("5104", "missing_items", result)["adjustment_cents"], 1500)
        self.assertEqual(result["totals"]["review_rows"], 7)

    def test_repeated_run_and_input_order_produce_identical_files(self):
        fixture_dir = HERE / "fixtures"
        with TemporaryDirectory(prefix=".audit-test-", dir=HERE) as temp:
            out = Path(temp)
            first = run(fixture_dir, out)
            before = {item.name: item.read_bytes() for item in out.iterdir()}
            self.assertEqual(run(fixture_dir, out), first)
            self.assertEqual({item.name: item.read_bytes() for item in out.iterdir()}, before)
        self.assertEqual(reconcile(self.window, self.orders[::-1], self.refunds[::-1], self.events[::-1]), first)

    def test_rejects_invalid_mixed_currency_and_incomplete_store_exports(self):
        cases = [
            ("orders", "currency", "CAD", "currency"),
            ("events", "currency", "EUR", "currency"),
            ("events", "value", 12.30, "decimal currency string"),
            ("events", "value", "-12.30", "decimal currency string"),
            ("events", "event_timestamp", "2026-01-01T00:00:00", "timezone"),
            ("events", "event_timestamp", "2026-01-01T00:00:00+00:99", "timezone"),
            ("orders", "date_paid_gmt", "2026-02-30T00:00:00", "invalid date"),
            ("orders", "total", "65.29", "does not reconcile"),
        ]
        for source, field, value, expected in cases:
            with self.subTest(source=source, field=field, value=value):
                orders, events = deepcopy(self.orders), deepcopy(self.events)
                (orders if source == "orders" else events)[0][field] = value
                with self.assertRaisesRegex(InputError, expected):
                    reconcile(self.window, orders, self.refunds, events)
        bad_refunds = deepcopy(self.refunds)
        bad_refunds[0]["response"]["amount"] = "21.61"
        with self.assertRaisesRegex(InputError, "does not tie"):
            reconcile(self.window, self.orders, bad_refunds, self.events)
        with self.assertRaisesRegex(InputError, "Missing detailed"):
            reconcile(self.window, self.orders, self.refunds[1:], self.events)
        with self.assertRaisesRegex(InputError, "Duplicate analytics event ID"):
            reconcile(self.window, self.orders, self.refunds, self.events + self.events[:1])

    def test_report_escapes_export_content_and_needs_no_external_assets(self):
        self.events[0]["event_id"] = "<script>alert(1)</script>"
        markup = render_html(self.audit())
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", markup)
        self.assertNotIn("<script", markup.lower())
        self.assertIn("default-src 'none'", markup)
        self.assertIn("Shipping and tax", markup)
        self.assertIn("6 rows need review", markup)
        tags = []

        class Inspector(HTMLParser):
            def handle_starttag(self, tag, attrs):
                tags.append(tag)
                for name, _ in attrs:
                    self_test.assertNotIn(name, ("src", "srcset", "href"))

        self_test = self
        Inspector().feed(markup)
        self.assertGreater(tags.count("details"), 10)
        self.assertEqual(tags.count("table"), 2)


if __name__ == "__main__":
    unittest.main()
