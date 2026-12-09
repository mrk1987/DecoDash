"""Tests for the log collector's datagram parser."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import deco_log_collector as collector


def test_listen_address_uses_the_management_interface(monkeypatch):
    monkeypatch.delenv("DECO_LOG_BIND", raising=False)
    monkeypatch.delenv("DECO_DASHBOARD_BIND", raising=False)
    assert collector.listen_address() == "127.0.0.1"

    monkeypatch.setenv("DECO_DASHBOARD_BIND", "192.0.2.10")
    assert collector.listen_address() == "192.0.2.10"

    monkeypatch.setenv("DECO_LOG_BIND", "192.0.2.11")
    assert collector.listen_address() == "192.0.2.11"

    monkeypatch.setenv("DECO_LOG_BIND", "0.0.0.0")
    with pytest.raises(ValueError):
        collector.listen_address()


def test_parse_datagram_with_hostname():
    record = collector.parse_datagram(
        b"<29>Deco(9440a2b1c3d4) awn[3418]: lxdebug uci get meshmode=1",
        "192.0.2.93")
    assert record["src"] == "192.0.2.93"
    assert record["host"] == "Deco(9440a2b1c3d4)"
    assert record["msg"] == "awn[3418]: lxdebug uci get meshmode=1"
    assert record["pri"] == 29
    assert record["facility"] == 3
    assert record["level"] == 5
    assert record["level_name"] == "notice"


def test_parse_datagram_without_hostname():
    record = collector.parse_datagram(
        b"<86>dropbear[123]: Exit before auth", "192.0.2.5")
    assert record["src"] == "192.0.2.5"
    assert record["host"] is None
    assert record["msg"] == "dropbear[123]: Exit before auth"
    assert record["facility"] == 10
    assert record["level_name"] == "info"


def test_parse_datagram_no_pri():
    record = collector.parse_datagram(b"plain text message", "1.2.3.4")
    assert record["pri"] is None
    assert record["msg"] == "plain text message"


def test_parse_datagram_hostname_with_spaces():
    record = collector.parse_datagram(
        b"<30>My Deco(9440a2b1c3d4) hello", "1.2.3.4")
    assert record["host"] == "My Deco(9440a2b1c3d4)"
    assert record["msg"] == "hello"


def test_parse_datagram_dashed_mac():
    # the vendor getfirm MAC format (measured 2026-12-08)
    record = collector.parse_datagram(
        b"<30>Deco(AA-BB-CC-DD-EE-FF) kernel: [ 5038.04] wlc_oce x",
        "192.0.2.93")
    assert record["host"] == "Deco(AA-BB-CC-DD-EE-FF)"
    assert record["msg"] == "kernel: [ 5038.04] wlc_oce x"


def test_safe_name():
    assert collector.safe_name("192.0.2.93") == "192.0.2.93"
    assert collector.safe_name("fe80::1") == "fe80::1"
    assert "/" not in collector.safe_name("a/b c")


def test_append_record_recovers_count_after_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(collector, "LOG_DIR", str(tmp_path))
    monkeypatch.setattr(collector, "MAX_LINES_PER_SOURCE", 4)
    record = {"src": "192.0.2.5"}
    counts = {}
    for number in range(3):
        collector.append_record({**record, "msg": str(number)}, counts)

    collector.append_record({**record, "msg": "3"}, {})
    lines = (tmp_path / "192.0.2.5.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["msg"] for line in lines] == ["2", "3"]


def test_prune_old_forgets_deleted_sources(tmp_path, monkeypatch):
    monkeypatch.setattr(collector, "LOG_DIR", str(tmp_path))
    counts = {}
    collector.append_record({"src": "192.0.2.5", "msg": "old"}, counts)
    path = tmp_path / "192.0.2.5.jsonl"
    os.utime(path, (1, 1))

    collector.prune_old(counts)

    assert not path.exists()
    assert counts == {}
