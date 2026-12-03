#!/usr/bin/env python3
"""Slice the official-profile matrix exported by emit_anycubic_acceptance_matrix.

Set CYM_ANYCUBIC_MATRIX_DIR to an empty directory, then run:
    cargo test --manifest-path src-tauri/Cargo.toml --lib \
        emit_anycubic_acceptance_matrix -- --ignored
    python3 tools/verify_anycubic_exports.py --slicer /path/to/AnycubicSlicerNext \
        --matrix "$CYM_ANYCUBIC_MATRIX_DIR"
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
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


def verify(case, matrix, slicer):
    source = matrix / case["file"]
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", type=Path, required=True)
    parser.add_argument("--slicer", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--cases", nargs="+", help="Optional case filenames to verify")
    args = parser.parse_args()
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
