import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from moovit_next_browser_probe import (
    TARGET_STOPS,
    find_stop_records,
    summarize_stop_record,
)


class MoovitResponseParsingTests(unittest.TestCase):
    def test_nested_stop_lines_arrivals_are_counted_and_flattened(self):
        payload = {
            "stops": [{
                "stopId": 3854843,
                "lines": [{
                    "lineNumber": "8686-21",
                    "destination": "Mangalot",
                    "arrivals": [
                        {"etaUtc": 1798734876259, "status": "realtime-high"},
                        {"etaUtc": 1798735968534, "status": "realtime-high"},
                        {"etaUtc": 1798737407000, "status": "static"},
                    ],
                }],
            }]
        }
        found = {}
        find_stop_records(payload, found)
        summary = summarize_stop_record(found["3854843"], TARGET_STOPS["3854843"])

        self.assertTrue(summary["found"])
        self.assertEqual(summary["arrival_count"], 3)
        self.assertEqual(summary["observed_routes"], ["8686-21"])
        self.assertEqual(summary["expected_routes_found"], [])
        self.assertEqual(summary["expected_routes_missing"], ["8043-10", "8686-10"])
        self.assertEqual(summary["arrivals"][0]["line_number"], "8686-21")
        self.assertEqual(summary["arrivals"][0]["destination"], "Mangalot")

    def test_second_target_counts_both_routes_and_arrivals(self):
        record = {
            "stopId": 3854823,
            "lines": [
                {
                    "lineNumber": "917H-10",
                    "destination": "Metrô Vl. Mariana",
                    "arrivals": [{"etaUtc": 1798734992000, "status": "static"}],
                },
                {
                    "lineNumber": "8004-10",
                    "destination": "Term. Lapa",
                    "arrivals": [
                        {"etaUtc": 1798735043038, "status": "realtime-high"},
                        {"etaUtc": 1798736319000, "status": "static"},
                    ],
                },
            ],
        }
        summary = summarize_stop_record(record, TARGET_STOPS["3854823"])

        self.assertEqual(summary["arrival_count"], 3)
        self.assertEqual(summary["observed_routes"], ["8004-10", "917H-10"])
        self.assertEqual(summary["expected_routes_found"], ["917H-10", "8004-10"])
        self.assertEqual(summary["expected_routes_missing"], [])

    def test_wrong_direction_stop_is_not_selected_as_target(self):
        payload = {
            "stops": [
                {"stopId": 3854822, "lines": [{"lineNumber": "917H-10", "destination": "Term. Pirituba"}]},
                {"stopId": 3854823, "lines": [{"lineNumber": "917H-10", "destination": "Metrô Vl. Mariana"}]},
            ]
        }
        found = {}
        find_stop_records(payload, found)

        self.assertNotIn("3854822", found)
        self.assertIn("3854823", found)

    def test_legacy_direct_arrivals_shape_remains_supported(self):
        record = {
            "stopId": 3854823,
            "arrivals": [{"etaUtc": 123, "status": "static"}],
        }
        summary = summarize_stop_record(record, TARGET_STOPS["3854823"])
        self.assertEqual(summary["arrival_count"], 1)


if __name__ == "__main__":
    unittest.main()
