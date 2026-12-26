"""Replay peer evidence against the original mesh and the exact pre-edit revisions."""

from collections import OrderedDict
from itertools import zip_longest
from pathlib import Path

import numpy as np
from cym_character_evidence import _event_calls, _result
from cym_paint_groups import full_frame
from cym_peer import Inspection
from cym_receipts import CHANGES
from cym_regions import _label

_VIEW_LIMIT = 24
_FINAL_COS = np.cos(np.deg2rad(30)) + 1e-9


def _same_camera(claimed, actual):
    fields = ("origin", "right", "down", "toward_camera", "center_pixel", "pixels_per_unit")
    if claimed.get("projection") != actual["projection"]:
        return False
    for field in fields:
        left, right = np.asarray(claimed.get(field), dtype=float), np.asarray(actual[field])
        if left.shape != right.shape or not np.allclose(left, right, rtol=1e-9, atol=1e-9):
            return False
    return True


def _indices(values):
    from cym_mcp import parse_index

    return [_label(parse_index(label)) for label in values]


def _render_recorded(scene, record):
    args, claimed, replayed = record
    if replayed is None or replayed["view_id"] not in scene.frames:
        if claimed.get("revision") != scene.revision:
            raise ValueError("Peer review used a view from another revision")
        params = {
            key: (_indices(value) if key in ("only", "hide") and value is not None else value)
            for key, value in args.items()
        }
        _, replayed = scene.render(**params)
        if (
            replayed["content_bounds"] != claimed.get("content_bounds")
            or replayed["mode"] != claimed.get("mode")
            or replayed["filtered"] is not claimed.get("filtered")
            or not _same_camera(claimed.get("camera", {}), replayed["camera"])
        ):
            raise ValueError("Recorded peer camera differs from native replay")
        record[2] = replayed
    return replayed


def _final_views(scene, records):
    directions = []
    for record in records:
        args, claimed, _ = record
        # Named views inherit the default fit; older receipts omit the explicit flag.
        if (
            args.get("mode") != "named"
            or claimed.get("mode") != "named"
            or not full_frame(args)
            or claimed.get("filtered") is not False
            or claimed.get("autoFit", True) is not True
        ):
            continue
        frame = _render_recorded(scene, record)
        if not frame["content_bounds"]:
            continue
        vector = np.asarray(frame["camera"]["toward_camera"])
        if any(vector @ old <= _FINAL_COS for old in directions):
            return
        directions.append(vector)
    raise ValueError("Check the final revision in two full unfiltered named views at least 30 degrees apart")


def verify_peer_evidence(scene, path, trace, preview):
    """Replay every edit into an untouched peer Scene and verify full-depth visual evidence."""
    if scene.revision != 0 or scene.steps or scene.peer is None:
        raise ValueError("Peer audit requires the original, untouched peer scene")
    review = Inspection(scene, strict=True)
    views = OrderedDict()
    final_views = []
    for expected, event in zip_longest(trace["calls"], _event_calls(Path(path) / "events.jsonl")):
        if event is None or event[0] != expected:
            raise ValueError("Saved trace calls differ from raw CYM MCP events")
        call, result = event
        if call["status"] != "completed":
            continue
        tool, args = call["tool"], call["arguments"]
        if tool == "rotate_model":
            data, image = _result(result)
            if image and data.get("content_bounds"):
                view = data.get("view_id")
                if not isinstance(view, str) or view in views or data.get("revision") != scene.revision:
                    raise ValueError("Missing, repeated, or stale peer review camera")
                record = [args, data, None]
                views[view] = record
                if len(views) > _VIEW_LIMIT:
                    views.popitem(last=False)
                if args.get("mode") == "named" and full_frame(args):
                    final_views.append(record)
        elif tool == "inspect_peer" and args.get("alternatives") is not None:
            data, image = _result(result)
            if not image or not data:
                continue
            record = views.get(args["view_id"])
            if record is None:
                raise ValueError("Peer inspection used an unavailable or expired camera")
            frame = _render_recorded(scene, record)
            parents = _indices(args["parents"])
            alternatives = _indices(args["alternatives"])
            observed, _ = review.inspect(frame["view_id"], parents, alternatives)
            for field in ("visibleFaces", "selectedFaces"):
                if data.get(field) != observed[field]:
                    raise ValueError("Recorded peer coverage differs from native replay")
            if "componentCount" in data and any(data[key] != observed.get(key) for key in data):
                raise ValueError("Recorded peer component evidence differs from native replay")
        elif tool in CHANGES:
            if scene.revision >= len(preview["steps"]):
                raise ValueError("More peer edits than saved replay steps")
            step = preview["steps"][scene.revision]
            operation, parameters = step["operation"], step["parameters"]
            if tool == "use_intersection" or operation == "intersection":
                if tool != "use_intersection" or operation != "intersection":
                    raise ValueError("Peer intersection is not bound to its edit")
                actual = {
                    "parents": _indices(args["parents"]),
                    "alternatives": _indices(args["alternatives"]),
                    "name": args["name"],
                }
                if actual != parameters:
                    raise ValueError("Peer intersection differs from its recorded arguments")
                review.apply(**parameters)
            else:
                edit = scene.modify(operation, **parameters)
                from cym_row_scopes import remember_accepted_row
                remember_accepted_row(scene, edit)
            views.clear()
            final_views.clear()
    if scene.revision != preview["revision"] or scene.steps != preview["steps"]:
        raise ValueError("Replay differs from the saved peer revision or edits")
    _final_views(scene, final_views)
