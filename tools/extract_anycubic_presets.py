#!/usr/bin/env python3
"""Extract all system presets from an official Anycubic Slicer Next release.

Export the slicer's defaults with --export-settings defaults.json, then run:
    python3 tools/extract_anycubic_presets.py --profiles-dir /path/to/profiles \
        --defaults defaults.json --slicer-version 2.0.0.7 \
        --out src-tauri/resources/presets/anycubic.json
"""

import argparse
import json
import math
from pathlib import Path

from extract_orca_presets import META_FIELDS, PresetIndex, nozzle_of


# Anycubic's ACE 2 Pro compatibility guide, Kobra X/S1 Max FAQs, and Kobra 4
# product page specify the maximum installed slots. Kobra 1/2 lack ACE support.
COLOUR_LIMITS = {
    "Anycubic Kobra X": 19,
    "Anycubic Kobra S1 Max": 16,
    "Anycubic Kobra 4": 8,
    "Anycubic Kobra S1": 8,
    "Anycubic Kobra 3": 8,
    "Anycubic Kobra 3 V2": 8,
    "Anycubic Kobra 3 Max": 8,
    "Anycubic Kobra 3 Max V2": 8,
    "Anycubic Kobra 2": 1,
    "Anycubic Kobra 2 Neo": 1,
    "Anycubic Kobra 2 Pro": 1,
    "Anycubic Kobra 2 Plus": 1,
    "Anycubic Kobra 2 Max": 1,
    "Anycubic Kobra 1": 1,
    "Anycubic Kobra 1 Plus": 1,
    "Anycubic Kobra 1 Max": 1,
}

METADATA = {*META_FIELDS, "version", "is_custom_defined"}


def bed_center(config):
    points = [tuple(map(float, point.split("x"))) for point in config["printable_area"]]
    xs, ys = zip(*points)
    if not all(math.isfinite(v) for v in xs + ys) or min(xs) == max(xs) or min(ys) == max(ys):
        raise ValueError(f"Invalid printable area: {points}")
    return [(min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2]


def machine_config(flat):
    excluded = METADATA | {
        "printer_settings_id", "bed_custom_model", "bed_custom_texture",
        "print_host", "print_host_webui",
    }
    return {k: v for k, v in flat.items() if k not in excluded and not k.startswith("printhost_")}


def process_config(flat):
    excluded = METADATA | {"print_settings_id", "compatible_printers_condition", "post_process"}
    return {k: v for k, v in flat.items() if k not in excluded}


def filament_config(flat):
    # Flat projects transpose one material value per slot. The three lists
    # below describe preset compatibility or identity, not filament settings.
    excluded = {"compatible_printers", "compatible_prints", "filament_settings_id"}
    return {
        k: v for k, v in flat.items()
        if isinstance(v, list) and len(v) == 1 and k not in excluded
    }


def all_presets(index, kind):
    if index.missing:
        raise ValueError(f"Missing {kind} presets: {index.missing}")
    missing_parents = {row["inherits"] for row in index.raw.values() if row.get("inherits")} - index.raw.keys()
    if missing_parents:
        raise ValueError(f"Missing {kind} bases: {sorted(missing_parents)}")
    for name in index.instantiable():
        yield name, index.resolve(name)


def extract_machine(entry, root, machines, processes, filaments):
    name = entry["name"]
    model = json.loads((root / entry["sub_path"]).read_text(encoding="utf-8"))
    variants = []
    for preset, flat in machines:
        if flat.get("printer_model") == name:
            variants.append({
                "nozzle_diameter": flat["printer_variant"], "preset_name": preset,
                "setting_id": flat.get("setting_id"), "bed_center": bed_center(flat),
                "config": machine_config(flat),
            })
    declared = model["nozzle_diameter"].split(";")
    if set(declared) != {v["nozzle_diameter"] for v in variants} or len(declared) != len(variants):
        raise ValueError(f"{name}: indexed machine variants disagree with {declared}")
    variants.sort(key=lambda v: declared.index(v["nozzle_diameter"]))
    variant_names = {v["preset_name"]: v["nozzle_diameter"] for v in variants}
    print_profiles = []
    for preset, flat in processes:
        nozzles = nozzle_of(flat.get("compatible_printers"), variant_names)
        if nozzles:
            print_profiles.append({
                "name": preset, "nozzles": nozzles, "layer_height": flat["layer_height"],
                "setting_id": flat.get("setting_id"), "config": process_config(flat),
            })
    material_profiles = []
    for preset, flat in filaments:
        nozzles = nozzle_of(flat.get("compatible_printers"), variant_names)
        if nozzles:
            cfg = filament_config(flat)
            material_profiles.append({
                "name": preset, "nozzles": nozzles, "type": cfg["filament_type"][0],
                "vendor": cfg["filament_vendor"][0], "filament_id": flat.get("filament_id"),
                "setting_id": flat.get("setting_id"), "config": cfg,
            })

    for variant in variants:
        nozzle = variant["nozzle_diameter"]
        machine_name = variant["preset_name"]
        config = variant["config"]
        compatible_processes = [p for p in print_profiles if nozzle in p["nozzles"]]
        compatible_filaments = [f for f in material_profiles if nozzle in f["nozzles"]]
        if not compatible_processes or not compatible_filaments:
            raise ValueError(f"{machine_name}: missing compatible process or filament presets")
        # Kobra 4 0.8 ships with Kobra X default names. Prefer the Kobra 4
        # equivalent when the named default is outside this variant's list.
        process_names = [p["name"] for p in compatible_processes]
        process_default = config["default_print_profile"]
        if process_default not in process_names:
            equivalent = process_default.split(" @", 1)[0] + " @" + machine_name
            config["default_print_profile"] = equivalent if equivalent in process_names else process_names[0]
        filament_names = [f["name"] for f in compatible_filaments]
        defaults = []
        for preset in config["default_filament_profile"]:
            equivalent = preset.split(" @", 1)[0] + " @" + machine_name
            matching = preset if preset in filament_names else equivalent
            if matching in filament_names:
                defaults.append(matching)
        config["default_filament_profile"] = defaults or filament_names[:1]

    print_defaults = {v["config"]["default_print_profile"] for v in variants}
    first_materials = {v["config"]["default_filament_profile"][0] for v in variants}
    print_profiles.sort(key=lambda p: (p["name"] not in print_defaults, float(p["layer_height"]), p["name"]))
    material_profiles.sort(key=lambda f: (f["name"] not in first_materials, f["name"]))
    return {
        "id": name.lower().replace(" ", "_"), "vendor": "Anycubic", "name": name,
        "family": model.get("family"), "model_ids": {"anycubic_slicer_next": model["model_id"]},
        "max_color_slots": COLOUR_LIMITS[name], "variants": variants,
        "processes": print_profiles, "filaments": material_profiles,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profiles-dir", required=True, type=Path)
    parser.add_argument("--defaults", required=True, type=Path)
    parser.add_argument("--slicer-version", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    vendor = json.loads((args.profiles_dir / "Anycubic.json").read_text(encoding="utf-8"))
    root = args.profiles_dir / "Anycubic"
    kinds = ("machine", "process", "filament")
    raw = [list(all_presets(PresetIndex(root, vendor[k + "_list"]), k)) for k in kinds]
    models = [extract_machine(row, root, *raw) for row in vendor["machine_model_list"]]
    for kind, field, presets in zip(kinds, ("variants", "processes", "filaments"), raw):
        source = {name for name, _ in presets}
        key = "preset_name" if kind == "machine" else "name"
        exported = {preset[key] for model in models for preset in model[field]}
        if source != exported:
            raise ValueError(f"Unrepresented {kind} presets: {sorted(source - exported)}")

    options = {key for m in models for f in m["filaments"] for key in f["config"]}
    native = json.loads(args.defaults.read_text(encoding="utf-8"))
    defaults = {k: native[k][0] for k in sorted(options) if isinstance(native.get(k), list) and len(native[k]) == 1}
    catalogue = {
        "slicer_version": args.slicer_version, "profile_version": vendor["version"],
        "filament_defaults": defaults,
    }
    # Keep each generated preset on its own line.
    with args.out.open("w", encoding="utf-8", newline="\n") as out:
        out.write(json.dumps(catalogue, ensure_ascii=False)[:-1] + ',\n"machines": [\n')
        for i, model in enumerate(models):
            fields = ("variants", "processes", "filaments")
            header = {k: v for k, v in model.items() if k not in fields}
            out.write(json.dumps(header, ensure_ascii=False)[:-1] + ",\n")
            for field in fields:
                out.write(f'"{field}": [\n')
                out.write(",\n".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in model[field]))
                out.write("\n]" + (",\n" if field != fields[-1] else "}"))
            out.write(",\n" if i < len(models) - 1 else "\n]}\n")
    print(f"{len(models)} models, {len(raw[0])} nozzle variants, "
          f"{len(raw[1])} processes, {len(raw[2])} filaments")


if __name__ == "__main__":
    main()
