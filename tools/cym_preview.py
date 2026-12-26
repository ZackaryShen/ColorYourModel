"""Validated native-face labels shared by preview, peer inspection and comparison."""
import hashlib
import json

import numpy as np


def name_key(name):
    return " ".join(name.casefold().split())


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Preview JSON contains duplicate keys")
    return fields


def read_preview(path, scene):
    labels, names, _, digest = read_layers(path, scene)
    return labels, names, digest


def read_layers(path, scene):
    from cym_paint_groups import validate_groups

    raw = path.read_bytes()
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
    digest = hashlib.sha256(raw).hexdigest()
    if not isinstance(doc, dict) or doc.get("meshSha256") != scene.fingerprint:
        raise ValueError(f"{path}: meshSha256 does not match the supplied native mesh or baseline")

    values = doc.get("labels")
    if (not isinstance(values, list) or len(values) != len(scene.f)
            or any(type(value) is not int or not 0 <= value < 2**32 for value in values)):
        raise ValueError(f"{path}: expected one uint32 label per mesh face")
    labels = np.array(values, dtype=np.uint32)

    raw_names = doc.get("names")
    if not isinstance(raw_names, dict):
        raise ValueError(f"{path}: expected a names object")
    names = {}
    keys = set()
    for raw_id, name in raw_names.items():
        if (not raw_id.isascii() or not raw_id.isdecimal() or len(raw_id) > 10
                or not 0 < int(raw_id) < 2**32):
            raise ValueError(f"{path}: invalid named label ID {raw_id!r}")
        label = int(raw_id)
        key = name_key(name) if isinstance(name, str) else ""
        if not key or key in keys or label in names:
            raise ValueError(f"{path}: empty or conflicting named label {raw_id!r}: {name!r}")
        names[label] = {"label": label, "name": name, "normalizedName": key}
        keys.add(key)

    if not names.keys() <= set(np.unique(labels).tolist()):
        raise ValueError(f"{path}: names contains labels with no faces")
    groups = validate_groups(doc.get('paintGroups', []), names)
    return labels, names, groups, digest


def load_named_preview(path, scene):
    labels, names, digest = read_preview(path, scene)
    regions = [names[label] for label in sorted(names)]
    if not regions:
        return labels, np.zeros(len(labels), dtype=np.int32), regions, digest

    named_ids = np.array([region["label"] for region in regions], dtype=np.uint32)
    # Map only known labels to dense indices. Index zero denotes absent naming.
    indices = np.searchsorted(named_ids, labels)
    np.minimum(indices, len(named_ids) - 1, out=indices)
    indices = np.where(named_ids[indices] == labels, indices + 1, 0)
    return labels, indices, regions, digest
