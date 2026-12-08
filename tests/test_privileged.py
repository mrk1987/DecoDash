"""Validate the privileged snapshot contract and its merge into the dashboard."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import deco_monitor_web as web  # noqa: E402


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


def privileged():
    return {
        "version": 1,
        "collected_at": 1000.0,
        "source": "root",
        "nodes": {
            "main": {
                "address": "192.0.2.10",
                "model": "XE75",
                "board": "Broadcom BCM96756",
                "firmware": "1.5.1 Build 26090212",
                "hardware": "1.0",
                "uptime_s": 2519.5,
                "system": {"load1": 4.21, "mem_total_kb": 508008,
                           "mem_available_kb": 291884},
                "bands": {
                    "5": {"bssid": "02:AA:BB:CC:DD:01", "ssid": "ExampleNet",
                          "channel": 36, "width": 160, "chanspec": "36/160",
                          "htmode": "HT160", "power": "high", "country": "DE",
                          "key_mgmt": "WPA-PSK SAE", "wpa": "2",
                          "txpwr_dbm": 31.75, "noise_dbm": -85, "util_pct": 16,
                          "clients": 4, "counters": {"txop": 52, "obss": 22},
                          "knobs": {"isolate": "0", "beacon_int": "100"},
                          "dfs": "In-Service Monitoring(ISM)",
                          "widths": [20, 40, 80, 160],
                          "supported": [[36, 20], [36, 40], [36, 80], [36, 160]],
                          "blocks160": ["36-64"]},
                    "6": {"bssid": "02:AA:BB:CC:DD:02", "ssid": "ExampleNet",
                          "channel": 69, "width": 160, "chanspec": "6g69/160",
                          "htmode": "HT160", "power": "high", "country": "DE",
                          "key_mgmt": "SAE", "wpa": "2",
                          "txpwr_dbm": 31.75, "noise_dbm": -85, "util_pct": 20,
                          "clients": 0, "counters": {},
                          "dfs": None, "widths": [20, 40, 80, 160],
                          "blocks160": ["1-29", "33-61", "65-93"]},
                },
                "clients": [
                    {"mac": "AA:BB:CC:DD:EE:01", "ip": "192.0.2.20", "band": "5",
                     "rssi": -45, "phy_mbps": 1201.0, "chanspec": "36/160",
                     "online_s": 1234, "tx_bytes": 100, "rx_bytes": 200},
                ],
                "backhaul": {
                    "parent": None, "band": "5", "parent_band": None,
                    "links": {
                        "5": {"bssid": "02:AA:BB:CC:DD:01", "channel": "36/160",
                              "rssi": -64, "snr": 18, "noise": -85,
                              "rate": "1152.5 Mbps", "rx_bps": 8000,
                              "tx_bps": 16000, "share_pct": 100.0},
                    },
                    "aps": {"5": "02:AA:BB:CC:DD:01"},
                },
                "backhaul_policy": {"daisy_chain": "0", "enable_son": "1"},
                "network": {"lan_ip": "192.168.68.1", "lan_mask": "255.255.252.0",
                            "dns": "192.0.2.1", "leases": "0",
                            "portforwards": "0"},
                "networks": [
                    {"band": "5", "role": "main", "vap": "wl02", "ssid": "ExampleNet",
                     "key_mgmt": "WPA-PSK SAE", "wpa": "2", "state": "ENABLED",
                     "enabled": True},
                    {"band": "6", "role": "guest", "vap": "wl12",
                     "ssid": "ExampleNet_Guest_6GHz", "key_mgmt": "OWE", "wpa": "2",
                     "state": "ENABLED", "enabled": False},
                ],
                "pending_changes": [],
                "leds": {
                    "states": {"green": {"brightness": 255, "max_brightness": 255},
                               "red": {"brightness": 0, "max_brightness": 255}},
                    "config": {"enable": "off", "night": "on"},
                    "daemon": True,
                },
                "vpn": {"module": True, "tun": True, "tool": True, "show": None,
                        "show_rc": 0},
            },
            "ghost": {"error": "not in the reachability snapshot"},
        },
    }


class PrivilegedTests(unittest.TestCase):
    def test_publish_keeps_recorded_ethernet_with_an_empty_live_backhaul(self):
        inventory = {"main": {"parent": None},
                     "satellite-1": {"parent": "main", "medium": "ethernet"}}
        data = privileged()
        data["nodes"]["satellite-1"] = {**data["nodes"]["main"], "backhaul": {"links": {}}}
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "published.json"
            web.publish(_file(reachability()), destination, None, _file(inventory), _file(data))
            merged = json.loads(destination.read_text(encoding="utf-8"))
        self.assertEqual(merged["inventory"], inventory)
        backhaul = merged["privileged"]["nodes"]["satellite-1"]["backhaul"]
        self.assertIsNone(backhaul["parent"])
        self.assertEqual(backhaul["links"], {})

    def test_inventory_validates_the_medium_and_requires_a_parent(self):
        for parent, medium in (("main", "fibre"), (None, "ethernet"), ("main", None)):
            with self.subTest(parent=parent, medium=medium), self.assertRaises(ValueError):
                web.inventory_data(_file({"satellite-1": {"parent": parent, "medium": medium}}), reachability())

    def test_known_nodes_merge_and_unknown_nodes_drop(self):
        data = web.privileged_data(_file(privileged()), reachability())
        self.assertEqual(set(data["nodes"]), {"main"})
        node = data["nodes"]["main"]
        self.assertEqual(node["firmware"], "1.5.1 Build 26090212")
        self.assertEqual(node["bands"]["5"]["channel"], 36)
        self.assertEqual(node["bands"]["5"]["supported"],
                         [[36, 20], [36, 40], [36, 80], [36, 160]])
        self.assertEqual(node["bands"]["6"]["blocks160"],
                         ["1-29", "33-61", "65-93"])
        self.assertEqual(node["clients"][0]["rssi"], -45)
        self.assertEqual(node["backhaul"]["aps"]["5"], "02:AA:BB:CC:DD:01")
        self.assertEqual(node["backhaul"]["links"]["5"]["share_pct"], 100.0)
        self.assertEqual(node["backhaul_policy"]["daisy_chain"], "0")
        self.assertEqual(node["network"]["lan_ip"], "192.168.68.1")
        self.assertEqual(node["networks"][1]["ssid"], "ExampleNet_Guest_6GHz")
        self.assertEqual(node["networks"][1]["key_mgmt"], "OWE")
        self.assertEqual(node["networks"][1]["wpa"], "2")
        self.assertIs(node["networks"][0]["enabled"], True)
        self.assertIs(node["networks"][1]["enabled"], False)

    def test_leds_pass_through_the_merge(self):
        merged = web.privileged_data(_file(privileged()), reachability())
        leds = merged["nodes"]["main"]["leds"]
        self.assertEqual(leds["states"]["green"],
                         {"brightness": 255, "max_brightness": 255})
        self.assertEqual(leds["states"]["red"]["brightness"], 0)
        self.assertNotIn("blue", leds["states"])  # absent LEDs are dropped
        self.assertEqual(leds["config"], {"enable": "off", "night": "on"})
        self.assertIs(leds["daemon"], True)

    def test_leds_absent_is_none(self):
        data = privileged()
        data["nodes"]["main"].pop("leds")
        merged = web.privileged_data(_file(data), reachability())
        self.assertIsNone(merged["nodes"]["main"]["leds"])

    def test_knobs_and_vpn_pass_through_the_merge(self):
        merged = web.privileged_data(_file(privileged()), reachability())
        node = merged["nodes"]["main"]
        self.assertEqual(node["bands"]["5"]["knobs"],
                         {"isolate": "0", "beacon_int": "100"})
        self.assertEqual(node["bands"]["6"]["knobs"], {})
        self.assertEqual(node["vpn"], {"module": True, "tun": True,
                                       "tool": True, "show": None,
                                       "show_rc": 0})

    def test_vpn_show_rc_is_lenient(self):
        data = privileged()
        data["nodes"]["main"]["vpn"]["show_rc"] = "oops"
        merged = web.privileged_data(_file(data), reachability())
        self.assertIsNone(merged["nodes"]["main"]["vpn"]["show_rc"])
        data = privileged()
        data["nodes"]["main"]["vpn"]["show_rc"] = 124
        merged = web.privileged_data(_file(data), reachability())
        self.assertEqual(merged["nodes"]["main"]["vpn"]["show_rc"], 124)

    def test_unknown_knob_keys_drop_and_absent_vpn_is_none(self):
        data = privileged()
        data["nodes"]["main"]["bands"]["5"]["knobs"]["turbo"] = "1"
        data["nodes"]["main"].pop("vpn")
        merged = web.privileged_data(_file(data), reachability())
        node = merged["nodes"]["main"]
        self.assertEqual(node["bands"]["5"]["knobs"],
                         {"isolate": "0", "beacon_int": "100"})
        self.assertIsNone(node["vpn"])

    def test_supported_pairs_drop_invalid_and_duplicate_values(self):
        self.assertEqual(
            web.supported_pairs([[36, 80], [36, 80], ["36", 80], [36, 90],
                                 [0, 20], [601, 20], [100, 160], [36, 80, 1], None]),
            [[36, 80], [100, 160]])

    def test_client_band_outside_the_three_bands_becomes_unknown(self):
        data = privileged()
        data["nodes"]["main"]["clients"][0]["band"] = "7"
        merged = web.privileged_data(_file(data), reachability())
        self.assertIsNone(merged["nodes"]["main"]["clients"][0]["band"])

    def test_rejected_snapshots_raise(self):
        for mutate in (
            lambda data: data.update(version=2),
            lambda data: data.pop("collected_at"),
            lambda data: data.update(nodes=[]),
            lambda data: data["nodes"]["main"].update(uptime_s="soon"),
            lambda data: data["nodes"]["main"]["bands"]["5"].update(util_pct=250),
        ):
            data = privileged()
            mutate(data)
            with self.assertRaises(ValueError):
                web.privileged_data(_file(data), reachability())

    def test_publish_merges_privileged_and_survives_a_bad_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "latest.json"
            source.write_text(json.dumps(reachability()), encoding="utf-8")
            destination = root / "published.json"
            web.publish(source, destination, None, None, _file(privileged()))
            merged = json.loads(destination.read_text(encoding="utf-8"))
            self.assertEqual(merged["privileged"]["nodes"]["main"]["model"], "XE75")
            bad = root / "bad.json"
            bad.write_text('{"version": 9}', encoding="utf-8")
            web.publish(source, destination, None, None, bad)
            merged = json.loads(destination.read_text(encoding="utf-8"))
            self.assertNotIn("privileged", merged)
            self.assertIn("privileged_error", merged)

    def test_radio_history_accumulates_across_publishes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "history.sqlite"
            destination = root / "published.json"
            for offset in (0, 30):
                snapshot = reachability()
                snapshot["collected_at"] = 1000.0 + offset
                data = privileged()
                data["collected_at"] = 1000.0 + offset
                web.publish(_file(snapshot), destination, database, None, _file(data))
            published = json.loads(destination.read_text(encoding="utf-8"))
            radio = published["radio_history"]["main"]["5"]
            self.assertEqual(len(radio), 2)
            self.assertEqual(radio[0][1:], [16, -85, 4])

    def test_radio_history_sampling_keeps_newest_reading(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "history.sqlite"
            data = {"nodes": {"main": {"bands": {"5": {
                "util_pct": 16, "noise_dbm": -85, "clients": 4,
            }}}}}
            first = 1000
            last = first + web.RADIO_POINTS * 30
            for at in range(first, last + 1, 30):
                history = web.retained_radio_history(
                    database, {"collected_at": at, "privileged": data},
                )
            samples = history["main"]["5"]
            self.assertEqual(len(samples), web.RADIO_POINTS)
            self.assertEqual(samples[0][0], first)
            self.assertEqual(samples[-1][0], last)

    def test_metrics_ignore_privileged_data(self):
        payload = json.dumps(reachability()).encode()
        metrics = web.metrics_snapshot(payload)
        self.assertEqual(metrics["nodes"]["main"]["up"], 1)
        self.assertNotIn("privileged", payload.decode())


def _file(data):
    handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                         encoding="utf-8")
    json.dump(data, handle)
    handle.close()
    temporary = Path(handle.name)
    _cleanup.append(temporary)
    return temporary


_cleanup = []


def tearDownModule():
    for path in _cleanup:
        path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
