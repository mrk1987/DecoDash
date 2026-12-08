"""Validate the site-survey snapshot contract and its merge into the dashboard."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import deco_monitor_web as web  # noqa: E402


def _file(data):
    handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8")
    json.dump(data, handle)
    handle.close()
    return Path(handle.name)


def reachability(nodes=("main", "satellite-1")):
    return {
        "version": 1,
        "collected_at": 1000.0,
        "nodes": [
            {"name": name, "address": "192.0.2.%d" % (index + 10),
             "up": True, "status": 200, "http_ms": 12.0, "tcp_ms": 3.0}
            for index, name in enumerate(nodes)
        ],
    }


def survey():
    return {
        "version": 1,
        "collected_at": 2000.0,
        "source": "root",
        "nodes": {
            "main": {
                "node": "main", "address": "192.0.2.10", "error": None,
                "self": {"5": "02:aa:bb:cc:dd:03"},
                "live": {"2.4": "4l (0x1806)", "5": "36/160 (0xe832)",
                         "6": "6g69/160 (0x694f)"},
                "bss_count": {"2.4": 1, "5": 1, "6": 1},
                "unparsed": 0,
                "bss": [
                    {"band": "2.4", "ssid": "NEIGHBOR-2G",
                     "bssid": "aa:bb:cc:dd:ee:ff", "rssi_dbm": -55,
                     "channel_raw": "6", "security": "WPA2-PSK",
                     "is_self": False, "node": "main",
                     "profile": {"band": "2.4", "primary_mhz": 2437,
                                 "center_mhz": 2437, "width_mhz": 20},
                     "approx": False},
                    {"band": "5", "ssid": "ExampleNet", "bssid": "02:aa:bb:cc:dd:03",
                     "rssi_dbm": -34, "channel_raw": "36/160",
                     "security": "WPA2+WPA3", "is_self": True, "node": "main",
                     "profile": {"band": "5", "primary_mhz": 5180,
                                 "center_mhz": 5250, "width_mhz": 160},
                     "approx": False},
                ],
            },
            "ghost": {"error": "not in the reachability snapshot",
                      "self": {}, "live": {}, "bss_count": {},
                      "unparsed": 0, "bss": []},
        },
        "survey": {
            "observed_bands": ["2.4", "5", "6"],
            "candidates": [{"band": "5", "primary_mhz": 5180,
                            "center_mhz": 5250, "width_mhz": 160}],
            "passes": [[{"band": "5", "primary_mhz": 5180,
                         "center_mhz": 5250, "width_mhz": 160,
                         "rssi_dbm": -34}]],
            "skipped": {"invalid_geometry": 0, "approx_observations": 1},
        },
        "ranked": {"passes": 1,
                   "ranked": [{"band": "5", "primary_mhz": 5180,
                               "center_mhz": 5250, "width_mhz": 160,
                               "median_exposure": 352060.7,
                               "worst_pass_exposure": 352060.7}]},
        "ranked_history": {
            "records": 3, "passes": 3, "window_hours": 24.0,
            "span_hours": 2.5, "node_coverage": "6/6",
            "ranked": [{"band": "5", "primary_mhz": 5180,
                        "center_mhz": 5250, "width_mhz": 160,
                        "median_exposure": 352060.7,
                        "worst_pass_exposure": 400000.0}]},
    }


class SurveyTests(unittest.TestCase):
    def test_known_nodes_merge_and_unknown_nodes_drop(self):
        data = web.survey_data(_file(survey()), reachability())
        self.assertEqual(set(data["nodes"]), {"main"})
        node = data["nodes"]["main"]
        self.assertIsNone(node["error"])
        self.assertEqual(node["live"]["5"], "36/160 (0xe832)")
        self.assertEqual(len(node["bss"]), 2)
        self.assertTrue(node["bss"][1]["is_self"])
        self.assertEqual(data["observed_bands"], ["2.4", "5", "6"])
        self.assertEqual(data["candidates"][0]["primary_mhz"], 5180)
        self.assertEqual(data["ranked"]["ranked"][0]["band"], "5")
        history = data["ranked_history"]
        self.assertEqual(history["records"], 3)
        self.assertEqual(history["span_hours"], 2.5)
        self.assertEqual(history["window_hours"], 24.0)
        self.assertEqual(history["node_coverage"], "6/6")
        self.assertEqual(history["ranked"][0]["band"], "5")
        self.assertEqual(history["ranked"][0]["worst_pass_exposure"], 400000.0)
        self.assertNotIn("passes", data)  # raw passes stay on disk

    def test_ranked_history_error_is_kept(self):
        data = survey()
        data["ranked_history"] = {"error": "history file unreadable: x"}
        merged = web.survey_data(_file(data), reachability())
        self.assertEqual(merged["ranked_history"],
                         {"error": "history file unreadable: x"})

    def test_ranked_history_absent_is_none(self):
        data = survey()
        data.pop("ranked_history")
        merged = web.survey_data(_file(data), reachability())
        self.assertIsNone(merged["ranked_history"])

    def test_missing_file_is_not_an_error(self):
        self.assertIsNone(web.survey_data(None, reachability()))

    def test_rejected_snapshots_raise(self):
        for mutate in (
            lambda data: data.update(version=2),
            lambda data: data.pop("collected_at"),
            lambda data: data.update(nodes=[]),
            lambda data: data["nodes"]["main"].update(bss="none"),
            lambda data: data["nodes"]["main"]["bss"][0].update(band="7"),
            lambda data: data.update(ranked_history="x"),
        ):
            data = survey()
            mutate(data)
            with self.assertRaises(ValueError):
                web.survey_data(_file(data), reachability())

    def test_bss_list_is_capped(self):
        data = survey()
        record = data["nodes"]["main"]["bss"][0]
        data["nodes"]["main"]["bss"] = [dict(record) for _ in range(
            web.SURVEY_MAX_BSS_PER_NODE + 10)]
        merged = web.survey_data(_file(data), reachability())
        self.assertEqual(len(merged["nodes"]["main"]["bss"]),
                         web.SURVEY_MAX_BSS_PER_NODE)

    def test_publish_merges_survey_and_survives_a_bad_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "latest.json"
            source.write_text(json.dumps(reachability()), encoding="utf-8")
            destination = root / "published.json"
            web.publish(source, destination, None, None, None, _file(survey()))
            merged = json.loads(destination.read_text(encoding="utf-8"))
            self.assertEqual(merged["survey"]["nodes"]["main"]["bss_count"],
                             {"2.4": 1, "5": 1, "6": 1})
            bad = root / "bad.json"
            bad.write_text('{"version": 9}', encoding="utf-8")
            web.publish(source, destination, None, None, None, bad)
            merged = json.loads(destination.read_text(encoding="utf-8"))
            self.assertNotIn("survey", merged)
            self.assertIn("survey_error", merged)


if __name__ == "__main__":
    unittest.main()