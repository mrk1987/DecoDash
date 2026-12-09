import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import deco_plan  # noqa: E402

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "floors"


def write_plan(tmp_path, layout, floors=None):
    (tmp_path / "plan.json").write_text(json.dumps(layout), encoding="utf-8")
    (tmp_path / "floors.json").write_text(json.dumps({
        "version": 1,
        "layouts": {"main": {"file": "plan.json"}},
        "floors": floors or [{"id": "f1", "name": "Ground", "level": 0, "layout": "main"}],
    }), encoding="utf-8")
    return deco_plan.load_plan(tmp_path)


def test_example_plan_loads_with_shared_layout():
    plan = deco_plan.load_plan(EXAMPLE)
    assert [floor["id"] for floor in plan["floors"]] == ["ground", "upstairs"]
    assert {floor["layout"] for floor in plan["floors"]} == {"house"}
    walls = plan["layouts"]["house"]["walls"]
    assert {wall["material"] for wall in walls} == {"drywall", "brick"}


def test_missing_floors_file_means_no_plan(tmp_path):
    assert deco_plan.load_plan(tmp_path) is None


def test_home_assistant_layout_extra_keys_are_ignored(tmp_path):
    plan = write_plan(tmp_path, {
        "size": [852, 650], "geometry_note": "schematic",
        "fixtures": [{"name": "Pipe", "path": "M1 1H2Z", "fill": "#000000"}],
        "rooms": [{"name": "Living room", "path": "M20 30H350V330H20Z", "fill": "#e8e2cf", "label": [185, 120]}],
        "walls": ["M20 330H275"],
    })
    layout = plan["layouts"]["main"]
    assert "fixtures" not in layout
    assert layout["rooms"][0]["label"] == [185.0, 120.0]


@pytest.mark.parametrize("path", [
    "M0 0 C 1 1 2 2 3 3",            # curves are refused
    "M0 0 L1 1\" onload=\"alert(1)",  # markup injection
    "",
])
def test_unsafe_or_empty_paths_are_rejected(tmp_path, path):
    with pytest.raises(deco_plan.PlanError):
        write_plan(tmp_path, {"size": [100, 100], "walls": [path]})


def test_layout_file_must_stay_in_the_floors_directory(tmp_path):
    (tmp_path / "floors.json").write_text(json.dumps({
        "version": 1, "layouts": {"x": {"file": "../secret.json"}},
        "floors": [{"id": "f", "name": "F", "layout": "x"}],
    }), encoding="utf-8")
    with pytest.raises(deco_plan.PlanError):
        deco_plan.load_plan(tmp_path)


def test_image_is_served_only_when_a_layout_names_it(tmp_path):
    (tmp_path / "plan.png").write_bytes(b"\x89PNG\r\n")
    (tmp_path / "other.png").write_bytes(b"\x89PNG\r\n")
    plan = write_plan(tmp_path, {"size": [100, 100], "image": "plan.png"})
    assert deco_plan.image_file(tmp_path, plan, "plan.png")[1] == "image/png"
    assert deco_plan.image_file(tmp_path, plan, "other.png") is None
    assert deco_plan.image_file(tmp_path, plan, "../plan.png") is None


def test_image_link_target_must_stay_in_the_floors_directory(tmp_path):
    floors = tmp_path / "floors"
    floors.mkdir()
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"synthetic")
    image = floors / "plan.png"
    try:
        image.symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")
    plan = write_plan(floors, {"size": [100, 100], "image": "plan.png"})
    assert deco_plan.image_file(floors, plan, image.name) is None


def test_placement_is_validated_against_the_plan():
    plan = deco_plan.load_plan(EXAMPLE)
    clean = deco_plan.validate_placement({
        "version": 1, "scales": {"house": 60},
        "nodes": {"node-a": {"floor": "ground", "x": 100.123, "y": 200}},
        "virtual": [{"id": "test-1", "label": "Hall", "floor": "upstairs", "x": 1, "y": 2}],
    }, plan)
    assert clean["nodes"]["node-a"] == {"floor": "ground", "x": 100.12, "y": 200.0}
    assert clean["virtual"][0]["label"] == "Hall"
    for bad in (
        {"version": 1, "nodes": {"a": {"floor": "attic", "x": 1, "y": 1}}},
        {"version": 1, "nodes": {"a": {"floor": "ground", "x": 9999, "y": 1}}},
        {"version": 1, "scales": {"nope": 5}},
        {"version": 1, "nodes": {"../x": {"floor": "ground", "x": 1, "y": 1}}},
        {"version": 1, "virtual": [{"id": "v", "floor": "ground", "x": 1, "y": 1}] * 2},
        {"version": 2},
    ):
        with pytest.raises(deco_plan.PlanError):
            deco_plan.validate_placement(bad, plan)


def test_save_is_atomic_and_private(tmp_path):
    target = tmp_path / "state" / "placement.json"
    deco_plan.save_placement(target, deco_plan.empty_placement())
    assert json.loads(target.read_text()) == deco_plan.empty_placement()
    assert [p.name for p in target.parent.iterdir()] == ["placement.json"]
    if os.name == "posix":
        assert target.stat().st_mode & 0o777 == 0o600


def test_home_assistant_fixtures_become_masonry_obstacles(tmp_path):
    plan = write_plan(tmp_path, {
        "size": [852, 650],
        "fixtures": [{"name": "Pipe", "path": "M605 255H650V300H605Z", "fill": "#a8aaa3"}],
    })
    assert plan["layouts"]["main"]["obstacles"] == [
        {"name": "Pipe", "path": "M605 255H650V300H605Z", "material": "masonry"}]
    assert plan["floors"][0]["slab"] == "concrete"


def test_unknown_slab_or_obstacle_material_is_rejected(tmp_path):
    with pytest.raises(deco_plan.PlanError):
        write_plan(tmp_path, {"size": [100, 100]},
                   floors=[{"id": "f", "name": "F", "layout": "main", "slab": "cardboard"}])
    with pytest.raises(deco_plan.PlanError):
        write_plan(tmp_path, {"size": [100, 100],
                              "obstacles": [{"name": "X", "path": "M1 1H5V5Z", "material": "lava"}]})


def test_material_overrides_and_drawn_walls_are_checked():
    plan = deco_plan.load_plan(EXAMPLE)
    clean = deco_plan.validate_placement({
        "version": 1, "walls": {"ground": {"1": "concrete", "0": "none"}},
        "added_walls": {"upstairs": [{"path": "M10 10L90 10", "material": "glass"}]},
        "slabs": {"upstairs": "wood"},
    }, plan)
    # Overrides are per floor even though both floors share the "house" layout.
    assert clean["walls"] == {"ground": {"1": "concrete", "0": "none"}}
    assert list(clean["added_walls"]) == ["upstairs"]
    assert clean["slabs"] == {"upstairs": "wood"}
    for bad in (
        {"version": 1, "walls": {"ground": {"7": "brick"}}},         # no such wall
        {"version": 1, "walls": {"ground": {"0": "lava"}}},
        {"version": 1, "walls": {"house": {"0": "brick"}}},          # layout id, not a floor
        {"version": 1, "added_walls": {"ground": [{"path": "M1 1L2 2", "material": "chimney"}]}},
        {"version": 1, "added_walls": {"ground": [{"path": "M1 1 C2 2 3 3 4 4", "material": "glass"}]}},
        {"version": 1, "slabs": {"basement": "wood"}},
    ):
        with pytest.raises(deco_plan.PlanError):
            deco_plan.validate_placement(bad, plan)


def test_doors_are_validated_per_floor():
    plan = deco_plan.load_plan(EXAMPLE)
    clean = deco_plan.validate_placement({"version": 1, "doors": {"ground": [
        {"path": "M420 120L420 200", "material": "solid_wood", "open": False},
        {"path": "M200 300L280 300"},
    ]}}, plan)
    assert clean["doors"]["ground"][1] == {"path": "M200 300L280 300", "material": "interior", "open": False}
    for bad in (
        {"version": 1, "doors": {"ground": [{"path": "M1 1L2 2", "material": "curtain"}]}},
        {"version": 1, "doors": {"ground": [{"path": "M1 1L2 2", "open": "yes"}]}},
        {"version": 1, "doors": {"attic": [{"path": "M1 1L2 2"}]}},
    ):
        with pytest.raises(deco_plan.PlanError):
            deco_plan.validate_placement(bad, plan)


def test_stale_placement_is_dropped_not_half_applied(tmp_path):
    plan = deco_plan.load_plan(EXAMPLE)
    state = tmp_path / "placement.json"
    state.write_text(json.dumps({"version": 1, "nodes": {"a": {"floor": "removed", "x": 1, "y": 1}}}))
    assert deco_plan.load_placement(state, plan) == deco_plan.empty_placement()


def test_rooms_added_to_shared_imported_layout_are_floor_specific(tmp_path):
    edit = {"action": "add_room", "floor": "upstairs", "name": "Office",
            "points": [[10, 10], [100, 10], [100, 100], [10, 100]]}
    editor = tmp_path / "placement.editor"
    plan = deco_plan.change_layout(EXAMPLE, editor, edit)
    ground, upstairs = plan["floors"]
    assert ground["layout"] == upstairs["layout"] == "house"
    assert ground["added_rooms"] == []
    assert upstairs["added_rooms"][0]["name"] == "Office"
    assert plan["layouts"]["house"] == deco_plan.load_plan(EXAMPLE)["layouts"]["house"]
    assert deco_plan.editable_plan(EXAMPLE, editor) == plan
