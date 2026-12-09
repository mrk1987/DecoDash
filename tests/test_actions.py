"""Tests for authenticated dashboard write routes."""
import base64
import json
import sys
import threading
import time
from collections import deque
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import deco_monitor_web


def make_server(tmp_path, control_socket=None):
    server = ThreadingHTTPServer(("127.0.0.1", 0), deco_monitor_web.SignInDashboard)
    server.snapshot = tmp_path / "latest.json"
    server.allowed = deco_monitor_web.IPv4Network("127.0.0.0/8")
    server.export_only = False
    server.floors = tmp_path / "floors"
    server.plan_state = tmp_path / "placement.json"
    server.plan_lock = threading.Lock()
    server.credential = {"salt": b"\x01" * 32, "digest": b"\x02" * 32}
    server.sessions = {"token": time.monotonic() + 60}
    server.failures = {}
    server.control_socket = control_socket or str(tmp_path / "control.sock")
    server.actions = deque(maxlen=10)
    server.action_lock = threading.Lock()
    server.host_headers = {"127.0.0.1:%d" % server.server_port}
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


@pytest.fixture
def dashboard(tmp_path, monkeypatch):
    calls = []

    def fake_forward(_self, request):
        calls.append(request)
        return {"ok": True, "action": request["action"], "node": request["node"],
                "result": {"reboot": "requested"}}

    monkeypatch.setattr(deco_monitor_web.SignInDashboard, "forward_control", fake_forward)
    server = make_server(tmp_path)
    try:
        yield server, calls
    finally:
        server.shutdown()
        server.server_close()


def post(server, path, body, cookie="deco_session=token", origin=None,
         content_type="application/json"):
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    headers = {"Content-Type": content_type}
    if cookie:
        headers["Cookie"] = cookie
    headers["Origin"] = origin if origin is not None else (
        "http://127.0.0.1:%d" % server.server_port)
    connection.request("POST", path, body=body, headers=headers)
    response = connection.getresponse()
    data = response.read()
    connection.close()
    return response.status, data


def get(server, path, cookie="deco_session=token"):
    with_connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        with_connection.request("GET", path, headers={"Cookie": cookie})
        response = with_connection.getresponse()
        return response.status, response.headers, response.read()
    finally:
        with_connection.close()


def test_forwards_a_confirmed_action(dashboard):
    server, calls = dashboard
    status, body = post(server, "/api/action", json.dumps(
        {"action": "node_reboot", "node": "Attic", "confirm": True}).encode())
    assert status == 200
    assert json.loads(body)["ok"] is True
    assert calls == [{"action": "node_reboot", "node": "Attic", "confirm": True}]
    assert server.actions[0]["action"] == "node_reboot"
    assert server.actions[0]["ok"] is True


def test_requires_a_session_and_origin(dashboard):
    server, calls = dashboard
    body = json.dumps({"action": "node_reboot", "node": "Attic", "confirm": True}).encode()
    assert post(server, "/api/action", body, cookie="")[0] == 401
    assert post(server, "/api/action", body, origin="http://evil.example")[0] == 403
    assert calls == []


def test_rejects_unknown_actions_and_missing_confirmation(dashboard):
    server, calls = dashboard
    for payload in ({"action": "drop_tables", "node": "Attic", "confirm": True},
                    {"action": "node_reboot", "node": "Attic"}):
        status, _ = post(server, "/api/action", json.dumps(payload).encode())
        assert status == 400
    assert calls == []


def test_allows_the_experimental_actions(dashboard):
    server, calls = dashboard
    for action in ("radio_apply", "radio_country", "radio_knobs", "led_set"):
        status, _ = post(server, "/api/action", json.dumps(
            {"action": action, "node": "Attic", "confirm": True}).encode())
        assert status == 200
    assert [call["action"] for call in calls] == [
        "radio_apply", "radio_country", "radio_knobs", "led_set"]


def test_reports_an_unavailable_control_service(tmp_path, monkeypatch):
    def broken_forward(_self, _request):
        raise OSError("socket missing")

    monkeypatch.setattr(deco_monitor_web.SignInDashboard, "forward_control", broken_forward)
    server = make_server(tmp_path)
    try:
        status, body = post(server, "/api/action", json.dumps(
            {"action": "node_reboot", "node": "Attic", "confirm": True}).encode())
    finally:
        server.shutdown()
        server.server_close()
    assert status == 502
    assert "unavailable" in json.loads(body)["error"]
    assert server.actions[0]["ok"] is False


def test_build_and_reopen_a_floor_plan(dashboard):
    server, _ = dashboard
    route = "/api/plan/layout"
    add_floor = json.dumps({
        "action": "add_floor", "name": "Ground", "level": 0, "width": 800, "height": 500,
    }).encode()
    assert post(server, route, add_floor, cookie="")[0] == 401
    assert post(server, route, add_floor, origin="http://other.example")[0] == 403
    status, _, data = get(server, "/api/plan")
    assert status == 200 and json.loads(data)["plan"] is None
    status, data = post(server, route, add_floor)
    assert status == 200
    floor = json.loads(data)["plan"]["floors"][0]["id"]
    assert post(server, route, add_floor)[0] == 400

    room = {"action": "add_room", "floor": floor, "name": "Study",
            "points": [[10, 20], [125, 20], [125, 150], [10, 150]]}
    assert post(server, route, json.dumps({**room, "points": [[-10, 0], [0, 0], [0, 50]]}))[0] == 400
    assert post(server, route, json.dumps(room))[0] == 200
    placement = {"version": 1, "nodes": {"Deco": {"floor": floor, "x": 50, "y": 50}}}
    assert post(server, "/api/plan/placement", json.dumps(placement))[0] == 200

    image_route = "/api/plan/background/" + floor
    image = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAoAAAAHCAIAAAC+zks0AAAAEUlEQVR4nGNwDErGgxiGrDQAe4NDRUwHyhAAAAAASUVORK5CYII=")
    assert post(server, image_route, image, cookie="", content_type="image/png")[0] == 401
    assert post(server, image_route, image, origin="http://other.example", content_type="image/png")[0] == 403
    assert post(server, image_route, image, content_type="image/png")[0] == 200
    assert post(server, image_route, b"invalid image", content_type="image/png")[0] == 400
    assert get(server, image_route, cookie="")[0] == 401
    status, headers, saved_image = get(server, image_route)
    assert status == 200 and headers["Content-Type"] == "image/png" and saved_image == image

    plan = json.loads(get(server, "/api/plan")[2])
    saved_floor = plan["plan"]["floors"][0]
    assert saved_floor["background"] is True
    assert saved_floor["added_rooms"][0]["name"] == "Study"
    assert plan["placement"]["nodes"] == placement["nodes"]
    remove = {"action": "remove_room", "floor": floor, "room": saved_floor["added_rooms"][0]["id"]}
    assert post(server, route, json.dumps(remove))[0] == 200
    assert json.loads(get(server, "/api/plan")[2])["plan"]["floors"][0]["added_rooms"] == []


@pytest.mark.parametrize("action", ["wg_server", "openvpn"])
def test_vpn_replies_are_excluded_from_action_history(dashboard, monkeypatch, action):
    server, _ = dashboard
    result = {"config": "synthetic-client-config", "preshared_key": "synthetic-psk"}
    monkeypatch.setattr(deco_monitor_web.SignInDashboard, "forward_control",
                        lambda _self, _request: {"ok": True, "result": result})
    request = json.dumps({"action": action, "node": "Attic", "confirm": True})
    status, body = post(server, "/api/action", request)
    assert status == 200
    assert json.loads(body)["result"] == result

    status, _, body = get(server, "/api/actions")
    assert status == 200
    entry, = json.loads(body)["actions"]
    assert entry["action"] == action
    assert entry["ok"] is True
    assert "detail" not in entry
