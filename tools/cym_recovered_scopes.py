"""Read-only selection scopes for exact recovered details and their original supports."""

from pathlib import Path

import numpy as np
from cym_preview import read_layers


class _RecoveredScopeSource:
    def __init__(self, scene, labels, names, digest):
        self._fingerprint = scene.fingerprint
        labels.flags.writeable = False
        self._labels = labels
        self._names = names
        self.digest = digest
        self._cache = None

    def candidates(self, scene, labels, names):
        if scene.fingerprint != self._fingerprint:
            raise ValueError("Recovered scopes must use the same native mesh and face order")
        named = frozenset(names)
        cache = self._cache
        # Group-only edits can install a new copy of the same native leaf labels.
        if cache is not None and cache[1] == named and np.array_equal(cache[0], labels):
            return cache[2]
        candidates = self._derive(scene, labels, named)
        self._cache = labels, named, candidates
        return candidates

    def _derive(self, scene, labels, named):
        from cym_local_surfaces import recovered_detail_backings

        pairs = np.unique((self._labels.astype(np.uint64) << 32) | labels)
        by_origin, owners = {}, set()
        for pair in pairs.tolist():
            original, leaf = pair >> 32, pair & 0xFFFFFFFF
            if leaf in owners:
                # An edit crossing old origins is no longer a lossless refinement.
                return ()
            owners.add(leaf)
            by_origin.setdefault(original, []).append(leaf)

        by_support = {}
        for residual, leaves in by_origin.items():
            if (
                residual <= 0
                or residual in self._names
                or residual in named
                or residual not in leaves
                or len(leaves) < 2
            ):
                continue
            children = [leaf for leaf in leaves if leaf != residual]
            backings = recovered_detail_backings(
                scene,
                self._labels,
                self._names,
                residual,
                children,
                labels,
                named,
            )
            for child, support in (backings or {}).items():
                by_support.setdefault(support, []).append(child)

        result = []
        for support, details in sorted(by_support.items()):
            base = by_origin.get(support, ())
            if support not in self._names or support not in base or not named.issuperset(base):
                continue
            result.append((support, tuple(sorted((*base, *details))), tuple(sorted(details))))
        return tuple(result)


def load_recovered_scope_source(scene, previous, *, expected_sha256):
    """Pin the authorized pre-refinement preview used to reconstruct recovered scopes."""
    labels, names, _, digest = read_layers(Path(previous), scene)
    if digest != expected_sha256 or (scene.parts_digest is not None and scene.parts_digest != digest):
        raise ValueError("Recovered selection source differs from the pinned pre-refinement preview")
    return _RecoveredScopeSource(scene, labels, names, digest)
