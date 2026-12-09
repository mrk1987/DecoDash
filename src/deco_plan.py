"""Floor plans and node placement for the DecoDash coverage planner.

Floor plans are operator-supplied files in a read-only directory:

    floors.json      {"version": 1,
                      "layouts": {"<id>": {"file": "<name>.json"} | {inline layout}},
                      "floors": [{"id": "1-etg", "name": "1. etg", "level": 0, "layout": "<id>"}]}

A layout is {"size": [w, h], "outline": "<path>", "rooms": [{"name", "path", "fill"?}],
"walls": ["<path>" | {"path", "material"}], "image": "<file>.png|.jpg|.svg"}. Every
field except "size" is optional. Paths may use only straight SVG commands (M L H V Z), so
the browser can draw them and count wall crossings without evaluating curves. Layout
files can add an "outline" or override keys from the floors.json entry; this is how
a Home Assistant floorplan layout.json is reused unchanged.

Node placement and scale are saved atomically. Browser-created geometry and
backgrounds live alongside that state in a separate editor directory.
"""
import json
import os
import re
import tempfile
import uuid
from pathlib import Path

FLOORS_FILE = "floors.json"
MAX_FLOORS_BYTES = 64 * 1024
MAX_LAYOUT_BYTES = 512 * 1024
MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_PLACEMENT_BYTES = 64 * 1024
MAX_EDITOR_BYTES = 2 * 1024 * 1024
MAX_FLOORS = 8
MAX_ROOMS = 128
MAX_WALLS = 512
MAX_NODES = 32
MAX_VIRTUAL = 8
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.(json|png|jpg|jpeg|svg)")
PATH = re.compile(r"[MmLlHhVvZz0-9.,eE\s+-]{1,20000}")
COLOR = re.compile(r"#[0-9a-fA-F]{6}")
# "none" lets an operator switch off a wall that is wrong in an imported plan.
MATERIALS = {"none", "drywall", "glass", "wood", "brick", "concrete", "metal",
             "wood_frame_exterior", "exterior"}
MAX_ADDED_WALLS = 128
# What separates a floor from the one below it.
SLABS = {"none", "wood", "wood_pugging", "concrete", "reinforced_concrete"}
# Solid objects (chimney, fireplace, a fridge): loss for passing through the body.
OBSTACLES = {"none", "wood", "glass", "brick", "masonry", "chimney", "concrete", "metal", "water"}
MAX_OBSTACLES = 64
DOORS = {"interior", "solid_wood", "glass", "fire", "metal"}
MAX_DOORS = 128


def _door(raw):
    if not isinstance(raw, dict) or raw.get("material", "interior") not in DOORS:
        raise PlanError("Each door needs a path, a known material and open true/false")
    path = _path(raw.get("path"))
    if len(path) > 200:
        raise PlanError("A door is a single straight segment")
    if not isinstance(raw.get("open", False), bool):
        raise PlanError("A door's open flag must be true or false")
    return {"path": path, "material": raw.get("material", "interior"), "open": raw.get("open", False)}
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".svg": "image/svg+xml"}


class PlanError(ValueError):
    pass


def _text(value, limit=64):
    if not isinstance(value, str) or not 0 < len(value) <= limit or not value.isprintable():
        raise PlanError("Expected a short text value")
    return value


def _number(value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise PlanError("Number out of range")
    return float(value)


def _path(value):
    if not isinstance(value, str) or not PATH.fullmatch(value):
        raise PlanError("Paths may contain only straight SVG commands (M, L, H, V, Z)")
    return " ".join(value.split())


def _read_json(path, limit):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise PlanError("%s is larger than %d bytes" % (path.name, limit))
    return json.loads(data.decode("utf-8"))


def _layout(raw, directory):
    if not isinstance(raw, dict):
        raise PlanError("Each layout must be an object")
    raw = dict(raw)
    if "file" in raw:
        name = raw.pop("file")
        if not isinstance(name, str) or not FILE.fullmatch(name) or not name.endswith(".json"):
            raise PlanError("Layout files must be plain .json names in the floors directory")
        loaded = _read_json(directory / name, MAX_LAYOUT_BYTES)
        if not isinstance(loaded, dict):
            raise PlanError("%s must contain an object" % name)
        loaded.update(raw)
        raw = loaded
    size = raw.get("size")
    if not isinstance(size, list) or len(size) != 2:
        raise PlanError("A layout needs size: [width, height]")
    layout = {"size": [_number(size[0], 50, 8192), _number(size[1], 50, 8192)]}
    if raw.get("outline") is not None:
        layout["outline"] = _path(raw["outline"])
        outline_material = raw.get("outline_material", "exterior")
        if outline_material not in MATERIALS:
            raise PlanError("Unknown outline material")
        layout["outline_material"] = outline_material
    rooms = raw.get("rooms", [])
    if not isinstance(rooms, list) or len(rooms) > MAX_ROOMS:
        raise PlanError("rooms must be a list of at most %d rooms" % MAX_ROOMS)
    layout["rooms"] = []
    for room in rooms:
        if not isinstance(room, dict):
            raise PlanError("Each room must be an object")
        entry = {"name": _text(room.get("name")), "path": _path(room.get("path"))}
        if isinstance(room.get("fill"), str) and COLOR.fullmatch(room["fill"]):
            entry["fill"] = room["fill"]
        label = room.get("label")
        if isinstance(label, list) and len(label) == 2:
            entry["label"] = [_number(label[0], -1, 8192), _number(label[1], -1, 8192)]
        layout["rooms"].append(entry)
    walls = raw.get("walls", [])
    if not isinstance(walls, list) or len(walls) > MAX_WALLS:
        raise PlanError("walls must be a list of at most %d paths" % MAX_WALLS)
    layout["walls"] = []
    default_material = raw.get("wall_material", "drywall")
    if default_material not in MATERIALS:
        raise PlanError("Unknown wall material")
    for wall in walls:
        if isinstance(wall, str):
            wall = {"path": wall}
        if not isinstance(wall, dict):
            raise PlanError("Each wall must be a path or an object")
        material = wall.get("material", default_material)
        if material not in MATERIALS:
            raise PlanError("Unknown wall material")
        layout["walls"].append({"path": _path(wall.get("path")), "material": material})
    # Home Assistant floorplans call these "fixtures"; they default to masonry.
    obstacles = raw.get("obstacles", raw.get("fixtures", []))
    if not isinstance(obstacles, list) or len(obstacles) > MAX_OBSTACLES:
        raise PlanError("obstacles must be a list of at most %d shapes" % MAX_OBSTACLES)
    layout["obstacles"] = []
    for obstacle in obstacles:
        if not isinstance(obstacle, dict):
            raise PlanError("Each obstacle must be an object")
        material = obstacle.get("material", "masonry")
        if material not in OBSTACLES:
            raise PlanError("Unknown obstacle material")
        entry = {"name": _text(obstacle.get("name", "Obstacle")), "path": _path(obstacle.get("path")),
                 "material": material}
        layout["obstacles"].append(entry)
    doors = raw.get("doors", [])
    if not isinstance(doors, list) or len(doors) > MAX_DOORS:
        raise PlanError("doors must be a list of at most %d doors" % MAX_DOORS)
    layout["doors"] = [_door(door) for door in doors]
    image = raw.get("image")
    if image is not None:
        if not isinstance(image, str) or not FILE.fullmatch(image) or image.endswith(".json"):
            raise PlanError("image must be a .png, .jpg or .svg name in the floors directory")
        if not (directory / image).is_file():
            raise PlanError("Image %s is missing" % image)
        layout["image"] = image
    return layout


def load_plan(directory):
    """Return the validated plan, or None when no floors are configured."""
    directory = Path(directory)
    source = directory / FLOORS_FILE
    if not source.is_file():
        return None
    try:
        raw = _read_json(source, MAX_FLOORS_BYTES)
        if not isinstance(raw, dict) or raw.get("version") != 1:
            raise PlanError("floors.json needs \"version\": 1")
        layouts_raw = raw.get("layouts")
        floors_raw = raw.get("floors")
        if not isinstance(layouts_raw, dict) or not layouts_raw or len(layouts_raw) > MAX_FLOORS:
            raise PlanError("floors.json needs between 1 and %d layouts" % MAX_FLOORS)
        if not isinstance(floors_raw, list) or not floors_raw or len(floors_raw) > MAX_FLOORS:
            raise PlanError("floors.json needs between 1 and %d floors" % MAX_FLOORS)
        layouts = {}
        for key, value in layouts_raw.items():
            if not ID.fullmatch(key):
                raise PlanError("Layout ids may use letters, digits, '.', '_' and '-'")
            layouts[key] = _layout(value, directory)
        floors, seen = [], set()
        for floor in floors_raw:
            if not isinstance(floor, dict):
                raise PlanError("Each floor must be an object")
            floor_id = floor.get("id")
            if not isinstance(floor_id, str) or not ID.fullmatch(floor_id) or floor_id in seen:
                raise PlanError("Floor ids must be unique short identifiers")
            if floor.get("layout") not in layouts:
                raise PlanError("Floor %s refers to an unknown layout" % floor_id)
            seen.add(floor_id)
            slab = floor.get("slab", "concrete")
            if slab not in SLABS:
                raise PlanError("slab must be one of: %s" % ", ".join(sorted(SLABS)))
            floors.append({
                "id": floor_id, "name": _text(floor.get("name")),
                "level": int(_number(floor.get("level", 0), -5, 20)),
                "height_m": _number(floor.get("height_m", 2.8), 2, 10),
                "slab": slab,
                "layout": floor["layout"],
            })
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PlanError("Could not read the floor plans: %s" % exc) from exc
    return {"version": 1, "floors": floors, "layouts": layouts}


def contained_image_path(directory, name):
    """Select an existing image by its exact filename in a trusted directory."""
    try:
        directory = Path(directory).resolve()
        for entry in directory.iterdir():
            if entry.name == name:
                path = entry.resolve()
                if path.parent == directory and path.is_file():
                    return path
                break
    except (OSError, RuntimeError) as exc:
        raise PlanError("Image location could not be resolved") from exc
    raise PlanError("Image must stay in the floor plan directory")


def image_file(directory, plan, name):
    """Resolve an image a layout refers to; anything else is refused."""
    if (not plan or not isinstance(name, str) or not FILE.fullmatch(name)
            or Path(name).suffix.lower() not in IMAGE_TYPES):
        return None
    if name not in {layout.get("image") for layout in plan["layouts"].values()}:
        return None
    try:
        path = contained_image_path(directory, name)
        if path.stat().st_size <= MAX_IMAGE_BYTES:
            return path, IMAGE_TYPES[Path(name).suffix.lower()]
    except (OSError, PlanError):
        pass
    return None


def editor_directory(placement_path):
    return Path(placement_path).with_suffix(".editor")


def load_edits(directory):
    path = directory / "plan.json"
    if path.is_file():
        edits = _read_json(path, MAX_EDITOR_BYTES)
        if (not isinstance(edits, dict) or not isinstance(edits.get("floors"), list)
                or not isinstance(edits.get("rooms"), dict)):
            raise PlanError("The saved floor plan editor state is invalid")
        return edits
    return {"floors": [], "rooms": {}}


def editable_plan(directory, editor, edits=None):
    plan = load_plan(directory) or {"version": 1, "floors": [], "layouts": {}}
    if edits is None:
        edits = load_edits(editor)
    for floor in edits["floors"]:
        floor_id = floor["id"]
        if floor_id in plan["layouts"] or any(item["id"] == floor_id for item in plan["floors"]):
            raise PlanError("A configured floor or layout uses a browser floor identifier")
        plan["floors"].append(floor)
        plan["layouts"][floor_id] = {"size": floor["size"], "rooms": [], "walls": [],
                                      "obstacles": [], "doors": []}
    plan["floors"] = [
        {**floor, "added_rooms": edits["rooms"].get(floor["id"], []),
         "background": background_path(editor, floor["id"]).is_file()}
        for floor in plan["floors"]
    ]
    return plan if plan["floors"] else None


def change_layout(directory, editor, request):
    """Apply one browser edit without changing the operator's source files."""
    if not isinstance(request, dict):
        raise PlanError("Expected a floor plan edit")
    edits = load_edits(editor)
    plan = editable_plan(directory, editor, edits)
    floors = plan["floors"] if plan else []
    kind = request.get("action")
    if kind == "add_floor":
        if len(floors) >= MAX_FLOORS:
            raise PlanError("At most %d floors are supported" % MAX_FLOORS)
        level = _number(request.get("level"), -5, 20)
        if not level.is_integer() or any(floor["level"] == level for floor in floors):
            raise PlanError("Choose an unused whole-number floor level")
        name = request.get("name")
        floor_id = "floor-" + uuid.uuid4().hex
        edits["floors"].append({
            "id": floor_id, "layout": floor_id,
            "name": _text(name.strip() if isinstance(name, str) else name),
            "size": [_number(request.get("width"), 50, 8192), _number(request.get("height"), 50, 8192)],
            "level": int(level), "height_m": _number(request.get("height_m", 2.8), 2, 10),
            "slab": "concrete",
        })
    elif kind in ("add_room", "remove_room"):
        floor = next((floor for floor in floors if floor["id"] == request.get("floor")), None)
        if floor is None:
            raise PlanError("Choose an existing floor")
        rooms = edits["rooms"].setdefault(floor["id"], [])
        if kind == "remove_room":
            room = next((room for room in rooms if room["id"] == request.get("room")), None)
            if room is None:
                raise PlanError("Choose an existing browser-added room")
            rooms.remove(room)
        else:
            layout = plan["layouts"][floor["layout"]]
            if len(rooms) + len(layout["rooms"]) >= MAX_ROOMS:
                raise PlanError("At most %d rooms per floor are supported" % MAX_ROOMS)
            rooms.append(room_from_points(request, layout["size"]))
    else:
        raise PlanError("Unknown floor plan edit")
    updated = editable_plan(directory, editor, edits)
    data = json.dumps(edits, separators=(",", ":")).encode()
    if len(data) > MAX_EDITOR_BYTES:
        raise PlanError("The floor plan editor is out of storage space")
    _save_bytes(editor / "plan.json", data)
    return updated


def room_from_points(request, size):
    raw = request.get("points")
    if not isinstance(raw, list) or not 3 <= len(raw) <= 32:
        raise PlanError("A room needs 3 to 32 corners")
    points = []
    for point in raw:
        if not isinstance(point, list) or len(point) != 2:
            raise PlanError("Each corner needs two coordinates")
        points.append(tuple(round(_number(value, 0, limit), 2) for value, limit in zip(point, size)))
    pairs = zip(points, points[1:] + points[:1])
    if len(set(points)) != len(points) or abs(sum(x * v - y * u for (x, y), (u, v) in pairs)) < 2:
        raise PlanError("Room corners must enclose an area")
    name = request.get("name")
    path = "M" + "L".join(f"{x:g} {y:g}" for x, y in points) + "Z"
    return {"id": uuid.uuid4().hex, "name": _text(name.strip() if isinstance(name, str) else name),
            "path": path}


def background_path(editor, floor_id):
    return editor / (floor_id + ".image")


def background_type(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


def save_background(editor, floor_id, content_type, data):
    if not data or len(data) > MAX_IMAGE_BYTES or background_type(data) != content_type:
        raise PlanError("Choose a PNG or JPEG image up to 4 MiB")
    _save_bytes(background_path(editor, floor_id), data)


def empty_placement():
    return {"version": 1, "scales": {}, "nodes": {}, "virtual": [], "walls": {}, "obstacles": {},
            "added_walls": {}, "doors": {}, "slabs": {}}


def validate_placement(raw, plan):
    """Check a placement document against the plan; return a clean copy."""
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise PlanError("Placement needs \"version\": 1")
    floors = {floor["id"]: plan["layouts"][floor["layout"]] for floor in plan["floors"]}
    clean = empty_placement()
    scales = raw.get("scales", {})
    if not isinstance(scales, dict) or len(scales) > MAX_FLOORS:
        raise PlanError("Invalid scales")
    for layout_id, units in scales.items():
        if layout_id not in plan["layouts"]:
            raise PlanError("Scale refers to an unknown layout")
        clean["scales"][layout_id] = _number(units, 0.01, 10000)

    def point(entry):
        if not isinstance(entry, dict) or entry.get("floor") not in floors:
            raise PlanError("Each placement needs a known floor")
        width, height = floors[entry["floor"]]["size"]
        return {"floor": entry["floor"], "x": round(_number(entry.get("x"), 0, width), 2),
                "y": round(_number(entry.get("y"), 0, height), 2)}

    nodes = raw.get("nodes", {})
    if not isinstance(nodes, dict) or len(nodes) > MAX_NODES:
        raise PlanError("Invalid node placements")
    for name, entry in nodes.items():
        if not isinstance(name, str) or not ID.fullmatch(name):
            raise PlanError("Invalid node name")
        clean["nodes"][name] = point(entry)
    virtual = raw.get("virtual", [])
    if not isinstance(virtual, list) or len(virtual) > MAX_VIRTUAL:
        raise PlanError("At most %d test nodes" % MAX_VIRTUAL)
    ids = set()
    for entry in virtual:
        item = point(entry)
        item_id = entry.get("id")
        if not isinstance(item_id, str) or not ID.fullmatch(item_id) or item_id in ids:
            raise PlanError("Test nodes need unique ids")
        ids.add(item_id)
        item["id"] = item_id
        item["label"] = _text(entry.get("label", "Test node"), 40)
        clean["virtual"].append(item)
    # Material overrides and drawn walls chosen in the console, per floor: two
    # floors can share a drawing but not their construction. Slabs are keyed by
    # the floor they sit under.
    for key, allowed in (("walls", MATERIALS), ("obstacles", OBSTACLES)):
        overrides_by_floor = raw.get(key, {})
        if not isinstance(overrides_by_floor, dict) or len(overrides_by_floor) > MAX_FLOORS:
            raise PlanError("Invalid %s materials" % key)
        for floor_id, overrides in overrides_by_floor.items():
            layout = floors.get(floor_id)
            if layout is None or not isinstance(overrides, dict) or len(overrides) > MAX_WALLS:
                raise PlanError("Material overrides refer to an unknown floor")
            clean[key][floor_id] = {}
            for index, material in overrides.items():
                if (not isinstance(index, str) or not index.isdigit()
                        or int(index) >= len(layout[key]) or material not in allowed):
                    raise PlanError("Invalid %s material override" % key)
                clean[key][floor_id][str(int(index))] = material
    added = raw.get("added_walls", {})
    if not isinstance(added, dict) or len(added) > MAX_FLOORS:
        raise PlanError("Invalid drawn walls")
    for floor_id, walls_list in added.items():
        if floor_id not in floors or not isinstance(walls_list, list) or len(walls_list) > MAX_ADDED_WALLS:
            raise PlanError("Drawn walls refer to an unknown floor or are too many")
        clean["added_walls"][floor_id] = []
        for wall in walls_list:
            if not isinstance(wall, dict) or wall.get("material") not in MATERIALS:
                raise PlanError("Each drawn wall needs a path and a known material")
            path = _path(wall.get("path"))
            if len(path) > 200:
                raise PlanError("A drawn wall is a single straight segment")
            clean["added_walls"][floor_id].append({"path": path, "material": wall["material"]})
    doors = raw.get("doors", {})
    if not isinstance(doors, dict) or len(doors) > MAX_FLOORS:
        raise PlanError("Invalid doors")
    for floor_id, door_list in doors.items():
        if floor_id not in floors or not isinstance(door_list, list) or len(door_list) > MAX_DOORS:
            raise PlanError("Doors refer to an unknown floor or are too many")
        clean["doors"][floor_id] = [_door(door) for door in door_list]
    slabs = raw.get("slabs", {})
    if not isinstance(slabs, dict) or len(slabs) > MAX_FLOORS:
        raise PlanError("Invalid floor slabs")
    for floor_id, slab in slabs.items():
        if floor_id not in floors or slab not in SLABS:
            raise PlanError("Invalid floor slab override")
        clean["slabs"][floor_id] = slab
    return clean


def load_placement(path, plan):
    path = Path(path)
    if not plan or not path.is_file():
        return empty_placement()
    try:
        return validate_placement(_read_json(path, MAX_PLACEMENT_BYTES), plan)
    except (OSError, UnicodeError, ValueError):
        # A placement from an older plan is dropped rather than half-applied.
        return empty_placement()


def save_placement(path, placement):
    _save_bytes(path, json.dumps(placement, separators=(",", ":")).encode())


def _save_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".plan-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
