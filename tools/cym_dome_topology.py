"""Bounded exact native connectivity for large domed-detail parents."""

from dataclasses import dataclass
from itertools import pairwise

import numpy as np
from cym_fit_geometry import _components, _Mesh
from cym_patch import native_edge_keys, native_manifold_edges
from cym_surface import _block_outside_edges, _face_geometry

_FACE_CHUNK = 65_536
# Near-flat large parents shrink substantially. Abstain when the reduced
# graph would still require repeated work at the size of a regular large leaf.
_MAX_QUOTIENT_VERTICES = 240_000
_MAX_QUOTIENT_EDGES = 360_000
_SIDES = np.arange(3, dtype=np.int32)


class DomeTopologyBudget(RuntimeError):
    """The exact reduced graph exceeds the large-parent work budget."""


@dataclass
class _OutsideSeams:
    inside: np.ndarray
    edges: np.ndarray
    length: np.ndarray
    fold: np.ndarray
    outside_normal: np.ndarray
    outside_label: np.ndarray


class _NativeTriangles:
    def __init__(self, vertices, faces):
        self.vertices = vertices
        self.faces = faces

    def __getitem__(self, item):
        return self.vertices[self.faces[item]]


def _edge_order(faces, a):
    # Keep native edge-key order so perimeter sums and rim fits are identical.
    face, side = np.divmod(a, 3)
    keys = native_edge_keys(faces[face, side], faces[face, (side + 1) % 3])
    return np.argsort(keys, kind="stable")


class _IndexedFaces:
    def __init__(self, faces):
        self.faces = faces.astype(np.uint32, copy=True)
        a, b = native_manifold_edges(self.faces)
        # One slot per directed triangle edge preserves parallel joins.
        self.partner = np.full(self.faces.size, -1, dtype=np.int32)
        self.partner[a], self.partner[b] = b, a
        self.faces.flags.writeable = self.partner.flags.writeable = False

    def _slots(self, ids):
        native = (ids.astype(np.int32)[:, None] * 3 + _SIDES).ravel()
        return native, self.partner[native]

    def within(self, ids, scope):
        native, partner = self._slots(ids)
        a = np.flatnonzero(partner > native)
        a = a[scope[partner[a] // 3]]
        order = _edge_order(self.faces, native[a])
        a = a[order]
        b = partner[a]
        return a, np.searchsorted(ids, b // 3) * 3 + b % 3

    def outside(self, vertices, labels, ids, parent):
        native, partner = self._slots(ids)
        local = np.flatnonzero(partner >= 0)
        local = local[labels[partner[local] // 3] != parent]
        a, b = native[local], partner[local]
        order = _edge_order(self.faces, np.minimum(a, b))
        return _outside_seams(vertices, self.faces, labels, local[order], a[order], b[order])


class DomeTopologyIndex:
    """Retain one native edge index without retaining labels or candidates."""

    def __init__(self):
        self._indexed = None

    def for_faces(self, faces, *, build=True):
        cached = self._indexed
        # Scene geometry is normally unchanged. Compare the native order
        # exactly so an edited input cannot reuse stale manifold evidence.
        if cached is None or not np.array_equal(cached.faces, faces):
            if not build:
                return None
            cached = _IndexedFaces(faces)
            self._indexed = cached
        return cached


def dome_topology_for(scene):
    """Reuse native adjacency over queries and label edits in the same scene."""
    cache = getattr(scene, "_dome_topology", None)
    if cache is None:
        cache = scene._dome_topology = DomeTopologyIndex()
    return cache


def compact_topology(vertices, native_faces, scope, *, indexed=None):
    faces = native_faces[scope]
    normals, doubled = _face_geometry(vertices, faces)
    if indexed is None:
        a, b = native_manifold_edges(faces)
    else:
        a, b = indexed.within(np.flatnonzero(scope), scope)
    i, j = a // 3, b // 3
    edges = np.c_[faces[i, a % 3], faces[i, (a + 1) % 3]]
    cut = vertices[edges[:, 1]] - vertices[edges[:, 0]]
    lengths = np.linalg.norm(cut, axis=1)
    use = (doubled[i] > 0) & (doubled[j] > 0) & (lengths > 0)
    if indexed is None and len(faces) < len(native_faces):
        use &= ~_block_outside_edges(native_faces, scope, native_edge_keys(edges[:, 0], edges[:, 1]))
    i, j, edges, lengths = i[use], j[use], edges[use], lengths[use]
    fold = np.empty(len(i), dtype=float)
    cosine = np.empty_like(fold)
    active = np.flatnonzero(use)
    for start in range(0, len(i), _FACE_CHUNK):
        block = slice(start, start + _FACE_CHUNK)
        left, right = normals[i[block]], normals[j[block]]
        fold[block] = np.einsum("ij,ij->i", np.cross(left, right), cut[active[block]]) / lengths[block]
        cosine[block] = np.einsum("ij,ij->i", left, right)
    matched = np.zeros(faces.size, dtype=bool)
    matched[a[use]] = True
    matched[b[use]] = True
    del cut, active, a, b, use
    slots = np.flatnonzero(~matched)
    fi, side = slots // 3, slots % 3
    stray = vertices[faces[fi, side]] - vertices[faces[fi, (side + 1) % 3]]
    open_lengths = np.bincount(fi, weights=np.linalg.norm(stray, axis=1), minlength=len(faces))
    del matched, stray, slots, fi, side
    i, j = i.astype(np.int32), j.astype(np.int32)
    shell = _components(len(faces), i, j)
    area = doubled * 0.5
    mass = np.bincount(shell, weights=area)
    size = float(np.ptp(vertices[np.unique(faces)], axis=0).max())
    centers = np.empty((len(faces), 3), dtype=vertices.dtype)
    for start in range(0, len(faces), _FACE_CHUNK):
        block = slice(start, start + _FACE_CHUNK)
        centers[block] = vertices[faces[block]].mean(axis=1)
    return _Mesh(
        vertices,
        faces,
        _NativeTriangles(vertices, faces),
        centers,
        normals,
        area,
        i,
        j,
        edges,
        lengths,
        fold,
        cosine,
        open_lengths,
        shell,
        mass,
        size,
    )


def foreign_seams(vertices, faces, labels, ids, parent):
    """Find the same original manifold crossings without sorting the whole plate."""
    own_faces = faces[ids]
    parent_keys = native_edge_keys(own_faces.ravel(), own_faces[:, [1, 2, 0]].ravel())
    keys, first, total = np.unique(parent_keys, return_index=True, return_counts=True)
    singleton = total == 1
    keys, first = keys[singleton], first[singleton]
    count = np.zeros(len(keys), dtype=np.uint32)
    outside_slots = np.empty(len(keys), dtype=np.intp)
    del parent_keys, singleton, total
    for start in range(0, len(faces), _FACE_CHUNK):
        finish = min(len(faces), start + _FACE_CHUNK)
        if not len(keys):
            break
        owner = np.flatnonzero(labels[start:finish] != parent) + start
        rest = faces[owner]
        query = native_edge_keys(rest.ravel(), rest[:, [1, 2, 0]].ravel())
        where = np.searchsorted(keys, query)
        valid = np.flatnonzero(where < len(keys))
        match = valid[keys[where[valid]] == query[valid]]
        rows = where[match]
        np.add.at(count, rows, 1)
        outside_slots[rows] = owner[match // 3] * 3 + match % 3

    retained = count == 1
    own = first[retained]
    own_slots = ids[own // 3].astype(np.intp) * 3 + own % 3
    return _outside_seams(vertices, faces, labels, own, own_slots, outside_slots[retained])


def _outside_seams(vertices, faces, labels, own, own_slots, outside):
    a = np.minimum(own_slots, outside)
    b = np.maximum(own_slots, outside)
    start = faces[a // 3, a % 3]
    end = faces[a // 3, (a + 1) % 3]
    traversed = (start == faces[b // 3, (b + 1) % 3]) & (start != end)
    edge = np.c_[start, end]
    delta = vertices[edge[:, 1]] - vertices[edge[:, 0]]
    length = np.linalg.norm(delta, axis=1)
    left, first_area = _face_geometry(vertices, faces[a // 3])
    right, second_area = _face_geometry(vertices, faces[b // 3])
    valid = traversed & (length > 0) & (first_area > 0) & (second_area > 0)
    sign = np.einsum("ij,ij->i", np.cross(left[valid], right[valid]), delta[valid]) / length[valid]
    cosine = np.einsum("ij,ij->i", left[valid], right[valid])
    other = np.where((own_slots == a)[:, None], right, left)
    return _OutsideSeams(
        own[valid] // 3,
        edge[valid],
        length[valid],
        np.degrees(np.arctan2(sign, cosine)),
        other[valid],
        labels[outside[valid] // 3],
    )


def _canonical(labels):
    """Sort components by their first face, as the unrestricted CSR does."""
    size = labels.max(initial=-1) + 1
    first = np.full(size, len(labels), dtype=np.intp)
    np.minimum.at(first, labels, np.arange(len(labels), dtype=np.intp))
    order = np.argsort(first, kind="stable")
    ids = np.empty(size, dtype=np.int32)
    ids[order] = np.arange(size, dtype=np.int32)
    return ids[labels]


def connected_blocks(count, a, b, block_size=_FACE_CHUNK):
    """Solve each bounded CSR and union every actual inter-block edge."""
    if count <= block_size:
        return _components(count, a, b)
    left = a // block_size
    right = b // block_size
    inside = left == right
    order = np.flatnonzero(inside)
    order = order[np.argsort(left[order], kind="stable")]
    ends = np.r_[0, np.bincount(left[order], minlength=(count - 1) // block_size + 1).cumsum()]
    internal = np.empty(count, dtype=np.int32)
    cursor = 0
    for block, (low, high) in enumerate(pairwise(ends)):
        begin, end = block * block_size, min((block + 1) * block_size, count)
        edges = order[low:high]
        comp = _components(end - begin, a[edges] - begin, b[edges] - begin)
        internal[begin:end] = comp + cursor
        cursor += int(comp.max()) + 1
    cross = ~inside
    aa, bb = internal[a[cross]], internal[b[cross]]
    joined = _components(cursor, aa, bb)
    return _canonical(joined[internal])


def contracted_levels(mesh, signed, levels, angle, upper, shape_gate):
    """Yield exact seed statistics on the quotient of the strictest graph."""
    tight = angle <= min(levels)
    base = connected_blocks(len(mesh.faces), mesh.a[tight], mesh.b[tight])
    base_mass = np.bincount(base, weights=mesh.area)
    # Triangle areas are nonnegative. A component over the area ceiling at
    # the strictest level cannot become eligible after adding more edges.
    oversize = base_mass > upper
    small = np.flatnonzero(~oversize)
    sink = len(small) if oversize.any() else -1
    remap = np.full(len(oversize), sink, dtype=np.int32)
    remap[small] = np.arange(len(small), dtype=np.int32)
    owner = remap[base]
    count = len(small) + int(sink >= 0)
    counts = np.bincount(owner, minlength=count)

    left, right = owner[mesh.a], owner[mesh.b]
    reduced = left != right
    left, right = left[reduced], right[reduced]
    strength = angle[reduced]
    lengths = mesh.lengths[reduced]
    concavity = lengths * (signed[reduced] < -19.0)
    if count > _MAX_QUOTIENT_VERTICES or len(strength) > _MAX_QUOTIENT_EDGES:
        raise DomeTopologyBudget("Large parent remains fragmented at the strictest angle")

    for threshold in levels:
        link = strength <= threshold
        components = _components(count, left[link], right[link])
        sizes = np.bincount(components, weights=counts)
        a, b = components[left], components[right]
        cut = a != b
        adjacency = np.r_[a[cut], b[cut]]
        perimeter = np.bincount(adjacency, weights=np.tile(lengths[cut], 2), minlength=len(sizes))
        support = np.bincount(adjacency, weights=np.tile(concavity[cut], 2), minlength=len(sizes))
        possible = shape_gate(sizes, perimeter, support)
        if sink >= 0:
            possible[components[sink]] = False
        if not possible.any():
            continue

        # Preserve the original native face accumulation order and the
        # original first-face component order, including ties at shortlist limits.
        membership = components[owner]
        selected = possible[membership]
        mass = np.bincount(membership[selected], weights=mesh.area[selected], minlength=len(sizes))
        yield membership, mass, possible, perimeter, support
