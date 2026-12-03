#!/usr/bin/env python3
"""Slice the official-profile matrix exported by emit_anycubic_acceptance_matrix.

Set CYM_ANYCUBIC_MATRIX_DIR to an empty directory, then run:
    cargo test --manifest-path src-tauri/Cargo.toml --lib \
        emit_anycubic_acceptance_matrix -- --ignored
    python3 tools/verify_anycubic_exports.py --slicer /path/to/AnycubicSlicerNext \
        --matrix "$CYM_ANYCUBIC_MATRIX_DIR"

For the multi-plate, gradient and mapping checks, set CYM_ANYCUBIC_FEATURE_DIR,
run emit_anycubic_feature_cases in the same way and pass --features DIR.
"""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
import json
from pathlib import Path
import re
import subprocess
import tempfile
import zipfile


PROJECT = "Metadata/project_settings.config"
PAINT = re.compile(rb'paint_color="([^"]+)"')
OUTER_WALL = re.compile(rb"(?m)^;TYPE:Outer wall\r?$")
TOOL = re.compile(rb"(?m)^T(\d+)(?:\s|;|$)")


def paint(archive):
    return [
        state
        for path in sorted(archive.namelist())
        if path.endswith(".model")
        for state in PAINT.findall(archive.read(path))
    ]


@contextmanager
def slice_project(source, slicer):
    with tempfile.TemporaryDirectory(prefix="cym-ac-") as work:
        output = Path(work)
        run = subprocess.run([
            str(slicer), "--debug", "2", "--datadir", str(output / "config"),
            "--slice", "0", "--outputdir", str(output),
            "--export-3mf", "sliced.3mf", str(source),
        ], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        if run.returncode:
            raise ValueError(f"slice exit {run.returncode}: {run.stdout.decode(errors='replace')[-1600:]}")
        with zipfile.ZipFile(source) as sent, zipfile.ZipFile(output / "sliced.3mf") as sliced:
            yield sent, sliced


def verify(case, matrix, slicer):
    with slice_project(matrix / case["file"], slicer) as (sent, sliced):
        exported, imported = (json.loads(z.read(PROJECT)) for z in (sent, sliced))
        for key, expected in (
            ("printer_settings_id", case["printer"]),
            ("print_settings_id", case["process"]),
            ("filament_settings_id", case["filaments"]),
            ("filament_colour", exported["filament_colour"]),
            ("filament_type", exported["filament_type"]),
        ):
            if imported[key] != expected:
                raise ValueError(f"{key}: got {imported[key]!r}, expected {expected!r}")
        before, after = paint(sent), paint(sliced)
        if before != after or len(set(after)) != case["slots"]:
            raise ValueError("round trip changed triangle paints")
        gcode = sliced.read("Metadata/plate_1.gcode")
        if not OUTER_WALL.search(gcode):
            raise ValueError("no outer wall generated")
        if case["slots"] > 1:
            tools = {int(index) for index in TOOL.findall(gcode)}
            if tools != set(range(case["slots"])):
                raise ValueError(f"tools used: {sorted(tools)}, expected {case['slots']} tools")


def outer_wall_extrusion(gcode):
    """Return physical extrusion per layer and tool, excluding the purge tower."""
    tool, layer, prev_e, relative = None, 0, 0.0, True
    wall = False
    layers = defaultdict(Counter)
    for line in gcode.splitlines():
        if line == b";LAYER_CHANGE":
            layer += 1
        elif line.startswith(b";TYPE:"):
            wall = line == b";TYPE:Outer wall"
        command = line.split(b";", 1)[0].split()
        if not command:
            continue
        first = command[0]
        if re.fullmatch(rb"T\d+", first):
            tool = int(first[1:])
        elif first in (b"M82", b"M83"):
            relative = first == b"M83"
        elif first in (b"G0", b"G1", b"G2", b"G3", b"G92"):
            e = next((float(arg[1:]) for arg in command[1:] if arg.startswith(b"E")), None)
            if e is None:
                continue
            delta = e if relative else e - prev_e
            prev_e = e
            if first != b"G92" and wall and delta > 0 and tool is not None:
                if any(arg.startswith((b"X", b"Y")) for arg in command[1:]):
                    layers[layer][tool] += delta
    return layers


def verify_features(directory, slicer):
    cases = {
        "multiplate": [{0, 1}, {0, 1}],
        "texture": [{1, 3}],
        "texture-19": [set(range(19))],
        "projection": [{0, 1, 3}],
        "layout": [{0, 1}] * 5,
    }
    for case, expected_tools in cases.items():
        with slice_project(directory / f"{case}.3mf", slicer) as (sent, sliced):
            exported, imported = (json.loads(z.read(PROJECT)) for z in (sent, sliced))
            for key in ("printer_settings_id", "print_settings_id", "filament_settings_id",
                        "filament_colour", "filament_mixed_components", "filament_mixed_gradient_range"):
                if key in exported and imported[key] != exported[key]:
                    raise ValueError(f"{case} changed {key} on import")
            if paint(sent) != paint(sliced):
                raise ValueError(f"{case} changed triangle paints")
            plate_files = sorted(path for path in sliced.namelist() if path.endswith(".gcode"))
            if len(plate_files) != len(expected_tools):
                raise ValueError(f"{case} produced {len(plate_files)} sliced plates")
            for plate, tools in zip(plate_files, expected_tools):
                layers = outer_wall_extrusion(sliced.read(plate))
                actual = {tool for amounts in layers.values() for tool in amounts}
                if actual != tools:
                    raise ValueError(f"{case} {plate} used wall tools {actual}, expected {tools}")
                if case == "multiplate" and plate.endswith("plate_1.gcode"):
                    a, b = map(lambda slot: int(slot) - 1, imported["filament_mixed_components"][-1].split(","))
                    ordered = list(layers.values())
                    size = len(ordered) // 5
                    bottom = sum(ordered[:size], Counter())
                    top = sum(ordered[-size:], Counter())
                    if not size or not (bottom[a] > bottom[b] * 3 and top[b] > top[a] * 3):
                        raise ValueError(f"gradient did not switch dominant outer-wall tool: {bottom}, {top}")
            print(f"{case}: {len(plate_files)} plate(s), paint and physical extrusion verified", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--matrix", type=Path)
    mode.add_argument("--features", type=Path)
    parser.add_argument("--slicer", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--cases", nargs="+", help="Optional case filenames to verify")
    args = parser.parse_args()
    if args.features:
        if args.cases:
            parser.error("--cases requires --matrix")
        verify_features(args.features.resolve(), args.slicer.resolve())
        return 0
    matrix = args.matrix.resolve()
    cases = json.loads((matrix / "manifest.json").read_text(encoding="utf-8"))
    if args.cases:
        wanted = set(args.cases)
        cases = [case for case in cases if case["file"] in wanted]
        if len(cases) != len(wanted):
            parser.error("Some requested cases are missing")
    if not cases:
        parser.error("Matrix is empty")

    errors = []
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = {pool.submit(verify, case, matrix, args.slicer.resolve()): case for case in cases}
        for count, future in enumerate(as_completed(futures), start=1):
            case = futures[future]
            try:
                future.result()
            except (ValueError, KeyError, OSError, subprocess.TimeoutExpired, zipfile.BadZipFile) as error:
                errors.append(case["file"])
                print(f"{case['file']} {case['printer']} | {case['process']} | {case['filaments'][0]}: {error}", flush=True)
            if count % 100 == 0:
                print(f"{count}/{len(cases)} checked, {len(errors)} failures", flush=True)
    print(f"{len(cases) - len(errors)}/{len(cases)} sliced and verified", flush=True)
    if errors:
        print("Failed cases:", " ".join(sorted(errors)))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
