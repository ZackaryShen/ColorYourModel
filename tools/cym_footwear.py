"""Propose a footwear cut on the original triangles without editing the scene."""

import numpy as np
from scipy.sparse.csgraph import connected_components

from cym_footwear_sections import fit_frame, rim_profile
from cym_patch import native_edge_keys, native_manifold_edges
from cym_regions import _label
from cym_snap import _graph
from cym_surface import _block_outside_edges, _face_geometry


# Match the local-face budget used by CYM seam snapping. At least a few
# native faces on each side are needed to fit directions and verify a seam.
_MAX_LOCAL_FACES = 120_000
_MIN_LABEL_FACES = 12


def _checked_selection(scene, footwear, foot, strap):
    keys = [_label(key) for key in (footwear, foot, strap) if key is not None]
    if footwear is None or len(keys) != len(set(keys)) or any(
            not key or not isinstance(scene.names.get(key), str) or not scene.names[key].strip() for key in keys):
        raise ValueError('Expected distinct, positive, named footwear, foot and strap labels')
    labels = np.asarray(scene.regions.labels)
    if labels.ndim != 1 or labels.dtype.kind not in 'iu':
        raise ValueError('Expected one integer material label per native face')
    selected = np.isin(labels, keys)
    count = np.count_nonzero(selected)
    if count > _MAX_LOCAL_FACES:
        raise ValueError(f'Footwear proposes within at most {_MAX_LOCAL_FACES} local faces')
    if not set(keys) <= set(np.unique(labels[selected]).tolist()):
        raise ValueError('Each supplied footwear label must occur on a native face')
    return selected


def _native_links(all_faces, mask, faces, normals, area):
    a, b = native_manifold_edges(faces)
    i, j = a // 3, b // 3
    oriented = np.einsum('ij,ij->i', normals[i], normals[j])
    valid = (area[i] > 0) & (area[j] > 0) & (oriented > np.cos(np.deg2rad(175.)))
    a, b = a[valid], b[valid]
    left, local_edge = np.divmod(a, 3)
    start, end = faces[left, local_edge], faces[left, (local_edge + 1) % 3]
    outside = _block_outside_edges(all_faces, mask, native_edge_keys(start, end))
    keep = ~outside
    return a[keep] // 3, b[keep] // 3, start[keep], end[keep]


def _partition(active, a, b, area):
    joins = active[a] & active[b]
    _, component = connected_components(_graph(a[joins], b[joins], len(active)), directed=False)
    mass = np.bincount(component, weights=np.where(active, area, 0.))
    return component, mass


def _sole_contact(vertices, frame, a, b, start, end, sole, foot):
    edge = (sole[a] & foot[b]) | (foot[a] & sole[b])
    p, q = vertices[start[edge]].astype(float), vertices[end[edge]].astype(float)
    length = np.linalg.norm(p - q, axis=1)
    if length.sum() < frame.length:
        raise ValueError('The footwear and foot need a supported native shared boundary')
    points = frame.local(p + (q - p) / 2)
    order = np.argsort(points[:, 2])
    prior = float(np.interp(.5, np.cumsum(length[order]) / length.sum(), points[order, 2]))
    skin_faces = np.where(foot[a[edge]], a[edge], b[edge])
    return prior, points, length, skin_faces


def _ring_positions(points, count):
    phase = (np.arctan2(points[:, 1], points[:, 0]) % (2 * np.pi)) * (count / (2 * np.pi))
    left = phase.astype(np.intp) % count
    return left, (left + 1) % count, phase - np.floor(phase)


def _section_selection(points, heights, radii, usable, prior):
    left, right, t = _ring_positions(points, len(heights))
    h = (1 - t) * heights[left] + t * heights[right]
    depth = points[:, 2]
    below = usable[left] & usable[right] & (depth < h)
    if prior is not None:
        rim = (1 - t) * radii[left] + t * radii[right]
        radial = np.linalg.norm(points[:, :2], axis=1)
        below &= (radial >= .78 * rim) & (prior - .035 <= depth) & (depth <= prior + .105)
    return below


def propose_footwear(scene, footwear: int, foot: int | None = None, strap: int | None = None):
    """Return sorted native face IDs and JSON-safe statistics, without edits.

    With a foot label, return only foot faces that can join the existing sole.
    Otherwise return the proposed sole faces within the supplied closed shoe.
    Report native length/area and use shoe-length fractions for geometry.
    """
    parent = _checked_selection(scene, footwear, foot, strap)
    ids = np.flatnonzero(parent)
    vertices, faces = np.asarray(scene.v), np.asarray(scene.f)
    if (faces.shape != (len(parent), 3) or faces.dtype.kind not in 'iu'
            or vertices.ndim != 2 or vertices.shape[1] != 3 or vertices.dtype.kind not in 'fiu'):
        raise ValueError('Expected native indexed triangle geometry')
    local_faces = faces[ids]
    vertex_ids, inverse = np.unique(local_faces.ravel(), return_inverse=True)
    if vertex_ids[0] < 0 or vertex_ids[-1] >= len(vertices):
        raise ValueError('Invalid native vertex index in footwear selection')
    xyz = vertices[vertex_ids].astype(float)
    if not np.isfinite(xyz).all():
        raise ValueError('Expected finite footwear coordinates')
    local_index = inverse.reshape(-1, 3)
    normals, twice_area = _face_geometry(xyz, local_index)
    area = twice_area / 2
    triangles = xyz[local_index]
    centers = triangles.mean(axis=1)
    labels = scene.regions.labels[ids]
    sole = (labels == footwear) & (area > 0)
    skin = (labels == foot) & (area > 0) if foot is not None else np.zeros(len(ids), bool)
    if sole.sum() < _MIN_LABEL_FACES or (foot is not None and skin.sum() < _MIN_LABEL_FACES):
        raise ValueError('Too few nondegenerate native faces for footwear geometry')
    if not np.isfinite(area.sum()) or not np.isfinite(centers).all():
        raise ValueError('Expected finite footwear areas and face centers')
    a, b, start, end = _native_links(faces, parent, local_faces, normals, area)
    sole_parts, original_parts = _partition(sole, a, b, area)
    if original_parts.max() < .90 * area[sole].sum():
        raise ValueError('The footwear label does not identify one connected shoe')
    # Seed the geometric fit in the largest indexed sole component. The shell
    # reachable through the named skin and strap can support the sections.
    main_sole = np.flatnonzero(sole & (sole_parts == original_parts.argmax()))[0]
    shells, _ = _partition(area > 0, a, b, area)
    domain = shells == shells[main_sole]
    sole &= domain
    skin &= domain
    if foot is not None and skin.sum() < _MIN_LABEL_FACES:
        raise ValueError('The footwear and foot need a supported native shared boundary')
    foot_center = np.average(centers[skin], axis=0, weights=area[skin]) if foot is not None else None
    frame = fit_frame(triangles[sole], centers[sole], normals[sole], area[sole], foot_center)
    prior = None
    if foot is not None:
        prior, contact, lengths, skin_contacts = _sole_contact(vertices, frame, a, b, start, end, sole, skin)
    height, radius, usable, support = rim_profile(frame.local(triangles[domain]), prior)
    hits = _section_selection(frame.local(centers), height, radius, usable, prior)
    validation = {}
    if foot is None:
        candidate = hits & sole
        part, mass = _partition(candidate, a, b, area)
        selection = candidate & (part == mass.argmax())
        proportion = float(area[selection].sum() / area[sole].sum())
        if not .15 <= proportion <= .57 or mass.max() < .95 * area[candidate].sum():
            raise ValueError('The proposed outsole failed area or connectedness checks')
    else:
        candidate = hits & skin
        part, _ = _partition(sole | candidate, a, b, area)
        selection = candidate & np.isin(part, part[sole])
        proportion = float(area[selection].sum() / area[sole | skin].sum())
        donor_ratio = float(area[selection].sum() / area[skin].sum())
        if proportion > .25 or donor_ratio > .50:
            raise ValueError('The supported sole extension would consume too much of the foot')
        left, right, t = _ring_positions(contact, len(height))
        displacement = ((1 - t) * height[left] + t * height[right] - contact[:, 2]) * frame.length
        # A perimeter repair requires macroscopic disagreement. Half a median
        # native contact edge is the tolerance for unresolved triangle steps.
        moved = selection[skin_contacts] & usable[left] & usable[right]
        supported = moved & (displacement > .5 * np.median(lengths))
        seam_fraction = float(lengths[supported].sum() / lengths.sum())
        if seam_fraction < .25:
            raise ValueError('The existing footwear boundary lacks a substantial supported displacement')
        validation.update(donorAreaRatio=donor_ratio, supportedContactRatio=seam_fraction)
    if selection.sum() < 3:
        raise ValueError('No supported footwear boundary change on enough native faces')
    stats = dict(selectedFaces=int(selection.sum()), selectedArea=float(area[selection].sum()),
                 footwearLength=frame.length, sectionCount=len(height),
                 supportedSections=support, usableSections=int(usable.sum()),
                 selectedAreaRatio=proportion, **validation)
    return ids[selection], stats
