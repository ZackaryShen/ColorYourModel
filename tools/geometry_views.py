"""Local camera sweep over one mesh. No external references or model calls."""
import numpy as np
from PIL import Image

# Match CYM MultiViewParams' default normal agreement threshold.
SMOOTH = np.cos(np.deg2rad(20))


def rasterize(xyz, faces, size):
    """Orthographic frontmost face at each pixel centre, ties go to lower ID."""
    depth = np.full(size * size, -np.inf)
    ids = np.full(size * size, len(faces), np.int32)
    xy = xyz[:, :2]
    for start in range(0, len(faces), 32768):
        tri = faces[start:start+32768]
        bounds = xy[tri]
        lo = np.maximum(0, np.ceil(bounds.min(1) - .5).astype(int))
        hi = np.minimum(size, np.floor(bounds.max(1) - .5).astype(int)+1)
        width, height = np.maximum(0, hi-lo).T
        counts = width*height
        # Bound peak memory even for large triangles.
        end = np.cumsum(counts)
        for offset in range(0, int(end[-1]), 262144):
            flat = np.arange(offset, min(offset+262144, end[-1]))
            t = np.searchsorted(end, flat, side="right")
            local = flat - end[t] + counts[t]
            x, y = lo[t, 0]+local % width[t], lo[t, 1]+local // width[t]
            a, b, c = xyz[tri[t]].transpose(1, 2, 0)
            det = (b[1]-c[1])*(a[0]-c[0]) + (c[0]-b[0])*(a[1]-c[1])
            dx, dy = x+.5-c[0], y+.5-c[1]
            with np.errstate(divide="ignore", invalid="ignore"):
                p = ((b[1]-c[1])*dx + (c[0]-b[0])*dy)/det
                q = ((c[1]-a[1])*dx + (a[0]-c[0])*dy)/det
                r = 1-p-q
            hit = (abs(det) >= 1e-9) & (p >= 0) & (q >= 0) & (r >= 0)
            pixels = (y*size+x)[hit]
            z = p[hit]*a[2, hit] + q[hit]*b[2, hit] + r[hit]*c[2, hit]
            ids[pixels[z > depth[pixels]]] = len(faces)
            np.maximum.at(depth, pixels, z)
            front = z == depth[pixels]
            np.minimum.at(ids, pixels[front], start+t[hit][front])
    ids[ids == len(faces)] = -1
    return ids.reshape(size, size)


def cameras(az, el):
    # Both flanks, rear quarters, above and below. Avoid near-duplicate directions.
    kept = []
    for a, b in [(az, el), (az-60, 15), (az+60, 15), (az+135, -20),
                 (az-135, -20), (az, 65), (az, -55)]:
        yaw, pitch = np.deg2rad([a, b])
        normal = np.array([np.sin(yaw)*np.cos(pitch), -np.cos(yaw)*np.cos(pitch), np.sin(pitch)])
        if all(normal @ prev < np.cos(np.deg2rad(15)) for prev in kept):
            kept.append(normal)
            yield a, b


def orbit(vertices, faces, camera, main, frame, out, replay):
    views = [main]
    for i, angle in enumerate(list(cameras(*camera))[1:], 1):
        path = out/f"orbit-{i}.bin"
        xyz = frame(vertices, *angle, len(main))
        raster = rasterize(xyz, faces, len(main))
        if replay and path.exists() and path.read_bytes() != raster.astype("<i4").tobytes():
            raise ValueError("Cached geometry view changed")
        if not replay or not path.with_suffix(".png").exists() or not path.exists():
            raster.astype("<i4").tofile(path)
            visible = raster >= 0
            a, b, c = xyz[faces[raster[visible]]].transpose(1, 0, 2)
            normals = np.cross(c-a, b-a)
            normals /= np.maximum(1e-12, np.linalg.norm(normals, axis=1, keepdims=True))
            light = .65 + .33*np.maximum(0, normals @ np.array([-.4, -.8, 1.])/1.34)
            image = np.full((*raster.shape, 3), [100, 109, 115], np.uint8)
            image[visible] = 238*light[:, None]
            Image.fromarray(image).save(path.with_suffix(".png"))
        views.append(raster)
    return views


def consensus_parent(views, parents, proposal):
    """Offer a CYM patch when the same one wins across visible views."""
    votes = []
    for raster in views:
        seen = raster[raster >= 0]
        hits = proposal[seen]
        if not hits.any():
            continue
        labels, group, count = np.unique(parents[seen], return_inverse=True, return_counts=True)
        overlap = np.bincount(group.reshape(-1)[hits], minlength=len(count))
        votes.append(labels[np.argmax(overlap/(count + hits.sum() - overlap))])
    if len(votes) >= 2:
        ids, n = np.unique(votes, return_counts=True)
        if n.max() > len(votes)/2:
            return parents == ids[n.argmax()]
    return None


def inspection_view(views, options, area):
    """Prioritize unseen disagreement. Do not compare against a hidden candidate."""
    region = np.logical_or.reduce(options)
    disputed = region & ~np.logical_and.reduce(options)
    def visible(raster):
        seen = np.zeros(len(area), bool)
        seen[raster[raster >= 0]] = True
        return seen
    novel = disputed & ~visible(views[0])
    scores = []
    for i, raster in enumerate(views[1:], 1):
        seen = visible(raster)
        if (seen & region).any():
            scores.append((sum((seen & m).any() for m in options),
                           area[seen & novel].sum(), area[seen & disputed].sum(), i))
    return max(scores)[-1] if scores else None


def smooth_edges(vertices, faces, region):
    """Find smooth two-face joins near the candidates. Ignore non-manifold edges."""
    near = np.zeros(len(vertices), bool)
    near[faces[region]] = True
    ids = np.flatnonzero(near[faces].sum(1) >= 2)
    edges = faces[ids][:, [[0, 1], [1, 2], [2, 0]]].reshape(-1, 2)
    edges.sort(axis=1)
    key = (edges[:, 0].astype(np.int64) << 32) | edges[:, 1]
    order = key.argsort()
    start, count = np.unique(key[order], return_index=True, return_counts=True)[1:]
    pair = order[start[count == 2, None] + np.array([0, 1])]
    a, b = ids[pair//3].T
    # Duplicated triangles can share several edges but have no distinct surfaces.
    change = (region[a] | region[b]) & (np.sort(faces[a], axis=1) != np.sort(faces[b], axis=1)).any(1)
    pair, a, b = pair[change], a[change], b[change]
    def normals(index):
        x, y, z = vertices[faces[index]].transpose(1, 0, 2)
        n = np.cross(y-x, z-x)
        return n/np.maximum(1e-12, np.linalg.norm(n, axis=1, keepdims=True))
    smooth = (normals(a)*normals(b)).sum(1) >= SMOOTH
    u, v = edges[pair[smooth, 0]].T
    return a[smooth], b[smooth], np.linalg.norm(vertices[u]-vertices[v], axis=1)


def compare_cuts(vertices, faces, views, masks):
    """Length of smooth surface cut by each mask, in mesh units, per camera."""
    a, b, length = smooth_edges(vertices, faces, np.logical_or.reduce(masks))
    lengths = np.array([length*(m[a] != m[b]) for m in masks])
    visible = np.zeros((len(masks), len(views)), bool)
    costs = np.zeros_like(visible, float)
    for j, raster in enumerate(views):
        seen = np.zeros(len(faces), bool)
        seen[raster[raster >= 0]] = True
        visible[:, j] = [(seen & mask).any() for mask in masks]
        costs[:, j] = lengths[:, seen[a] & seen[b]].sum(1)
    return lengths.sum(1), costs, visible


def recommend(vertices, faces, views, options, initial, area, picked, blocked):
    """Rank for review only. A geometric preference never changes the AI vote."""
    pool = sorted(set(picked)-set(blocked))
    if not pool:
        return {"suggestion": None, "reason": "veto"}
    # Bring the previous boundary back only for the same region (majority overlap).
    if len(pool) == 1:
        m = options[pool[0]]
        if area[m & initial].sum() > .5*area[m | initial].sum():
            for i, old in enumerate(options):
                if i not in pool and i not in blocked and np.array_equal(old, initial):
                    pool.append(i)
                    break
    if len(pool) == 1:
        return {"suggestion": pool[0]+1, "reason": "sole eligible vote"}
    masks = [options[i] for i in pool]
    shared = area[masks[0] & masks[1]].sum()
    if shared <= .5*min(area[m].sum() for m in masks):
        return {"suggestion": None, "reason": "different regions"}
    total, costs, visible = compare_cuts(vertices, faces, views, masks)
    common = visible.all(0)
    wins = ((costs < costs[::-1]) & common).sum(1)
    best = int(total.argmin())
    # Require agreement between the 3D seam and a strict majority of shared views.
    strong = (total[best] < total[1-best] and wins[best] >= 2 and wins[best] > common.sum()/2)
    return {"suggestion": pool[best]+1 if strong else None,
            "reason": "smooth cut reduced" if strong else "insufficient agreement",
            "compared": [i+1 for i in pool], "commonViews": int(common.sum()),
            "wins": wins.tolist(), "smoothLength": total.tolist(), "perView": costs.tolist()}
