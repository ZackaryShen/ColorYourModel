"""Fit orthographic cameras from transparent reference silhouettes."""

from dataclasses import dataclass

import numpy as np
from PIL import Image
from scipy import ndimage
from scipy.spatial.transform import Rotation

from cym_views import _rasterize


_MAX_FACES = 2_500_000
_MAX_VERTICES = 3_500_000
_MAX_PIXELS = 4_194_304
_MAX_RASTER_SAMPLES = 20_000_000
_COARSE_DIRECTIONS = 144
_ROLL_STEPS = 16
_COARSE_POINTS = 9000
_FINE_POINTS = 46000
_PROXY_SIZE = 88
_EXACT_SIZE = 152
_DISTINCT_DEGREES = 16.


@dataclass(frozen=True)
class _Target:
    mask: np.ndarray
    pixels_per_image_pixel: float
    shift: np.ndarray
    center: np.ndarray
    extent: np.ndarray
    foreground: int


def _mesh(v, f):
    v, f = np.asarray(v), np.asarray(f)
    if (v.ndim != 2 or v.shape[1] != 3 or v.dtype.kind not in 'fiu' or not len(v)
            or f.ndim != 2 or f.shape[1] != 3 or f.dtype.kind not in 'iu' or not len(f)
            or len(v) > _MAX_VERTICES or len(f) > _MAX_FACES):
        raise ValueError('unsupported mesh shape or registration budget')
    if not np.isfinite(v).all() or f.min() < 0 or f.max() >= len(v):
        raise ValueError('invalid native mesh vertices or face indices')
    return v, f


def _alpha(image):
    if not isinstance(image, Image.Image):
        raise ValueError('reference must be a PIL image')
    if image.width * image.height > _MAX_PIXELS:
        raise ValueError('reference exceeds the image budget')
    if 'A' not in image.getbands() and 'transparency' not in image.info:
        return None, 'alpha_missing'
    source = image.convert('RGBA').getchannel('A')
    a = np.asarray(source)
    foreground = a >= 128
    transparent = a <= 16
    if transparent.sum() < max(16, a.size // 200):
        return None, 'no_transparent_background'
    y, x = np.nonzero(foreground)
    if len(x) < max(64, a.size // 1000) or min(np.ptp(x), np.ptp(y)) < 7:
        return None, 'foreground_too_small'
    if np.count_nonzero(a >= 224) < .5 * len(x):
        return None, 'no_stable_alpha_silhouette'
    edge = int(foreground[0].sum()+foreground[-1].sum()+
               foreground[:,0].sum()+foreground[:,-1].sum())
    if edge >= max(4, (np.ptp(x) + np.ptp(y)) * .02):
        return None, 'foreground_touches_image_edge'
    bounds = np.array([x.min(), y.min(), x.max()+1, y.max()+1], dtype=float)
    return (source, foreground, bounds), None


def _target(alpha, bounds, size):
    mid = (bounds[:2] + bounds[2:]) / 2
    scale = (size * .76) / float(np.max(bounds[2:] - bounds[:2]))
    shift = np.full(2, size/2.) - mid*scale
    transform = (1/scale, 0, -shift[0]/scale, 0, 1/scale, -shift[1]/scale)
    mask = np.asarray(alpha.transform((size, size), Image.Transform.AFFINE, transform,
                                      resample=Image.Resampling.BILINEAR)) >= 128
    y, x = np.nonzero(mask)
    minmax = np.array([x.min(), y.min(), x.max()+1, y.max()+1], np.float32)
    return _Target(mask, scale, shift, (minmax[:2]+minmax[2:])/2,
                   minmax[2:]-minmax[:2], len(x))


def _samples(v, f):
    # Defer converting the full mesh to float64: sample by true face area,
    # storing one scalar per face and limiting temporary geometry to a block.
    sums = np.empty(len(f), np.float64)
    for start in range(0, len(f), 65536):
        block = f[start:start+65536]
        a, b, c = np.asarray(v[block], dtype=float).transpose(1,0,2)
        sums[start:start+len(block)] = np.linalg.norm(np.cross(b-a,c-a),axis=1)
    cumulative = np.cumsum(sums, out=sums)
    total = cumulative[-1]
    if not np.isfinite(total) or total <= 0:
        raise ValueError('mesh has no finite surface area')
    rng = np.random.default_rng(20261226)
    q = (np.arange(_FINE_POINTS) + rng.random(_FINE_POINTS)) / _FINE_POINTS
    triangles = np.asarray(v[f[np.searchsorted(cumulative, q*total, side='right')]],float)
    sample = rng.random((_FINE_POINTS,2))
    high = sample.sum(axis=1) > 1.
    sample[high] = 1.-sample[high]
    points = (triangles[:,0] + (triangles[:,1]-triangles[:,0])*sample[:,0,None]
              + (triangles[:,2]-triangles[:,0])*sample[:,1,None])
    lower, upper = points.min(axis=0), points.max(axis=0)
    center = lower + (upper-lower)/2
    span = float(np.max(upper-lower))
    if not np.isfinite(span) or span <= 0.:
        raise ValueError('invalid model scale')
    points = ((points-center)/span).astype(np.float32)
    coarse = np.arange(_COARSE_POINTS) * _FINE_POINTS // _COARSE_POINTS
    return points[coarse], points, center, span


def _direction_bases(count):
    half = count//2
    for index in range(half):
        z = (index+.5)/half
        phase = index * (np.pi*(3-np.sqrt(5.)))
        radial = np.sqrt(1-z*z)
        direction = np.array([radial*np.cos(phase),radial*np.sin(phase),z])
        for toward in (direction, -direction):
            right = np.cross([0.,0.,1.],toward)
            right /= np.linalg.norm(right)
            yield np.stack([right,-np.cross(toward,right),toward])


def _with_roll(basis, roll):
    co, si = np.cos(roll), np.sin(roll)
    x, y, z = basis
    return np.stack((co*x-si*y,si*x+co*y,z))


def _fit_bounds(xy, target):
    x, y = xy.T
    low = np.array([x.min(),y.min()],np.float32)
    high = np.array([x.max(),y.max()],np.float32)
    extent = high-low
    scale = float(np.dot(extent,target.extent)/np.dot(extent,extent))
    return scale, target.center-scale*(low+high)*.5


def _mask_from_points(xy, target, dense):
    scale, shift = _fit_bounds(xy,target)
    if not np.isfinite(scale) or scale <= 0:
        return None, scale, shift
    size = len(target.mask)
    x = np.floor(scale*xy[:,0]+shift[0]).astype(np.int32)
    y = np.floor(scale*xy[:,1]+shift[1]).astype(np.int32)
    good = (x>=0) & (x<size) & (y>=0) & (y<size)
    mask = np.zeros((size,size),dtype=bool)
    x, y = x[good], y[good]
    mask[y,x] = True
    if dense:
        mask = ndimage.binary_closing(mask, iterations=1)
        mask[y,x] = True
    else:
        # Sparse sampling leaves one-pixel holes near grazing edges.
        mask = ndimage.maximum_filter(mask, size=3)
    return mask, scale, shift


def _overlap(predicted, target):
    positive = int(np.count_nonzero(predicted))
    match = int(np.count_nonzero(predicted & target.mask))
    union = positive + target.foreground - match
    return match/union, match/max(1,positive), match/target.foreground


def _proxy(points, target, basis, dense):
    xy = points @ basis[:2].astype(np.float32).T
    mask, scale, shift = _mask_from_points(xy,target,dense)
    score = 0. if mask is None else _overlap(mask,target)[0]
    return score, basis, scale, shift


def _distinct(first, second, angle):
    product = float(np.sum(first*second))
    return product < 1 + 2*np.cos(np.deg2rad(angle))


def _select_distinct(hypotheses, count, angle):
    out = []
    for hypothesis in sorted(hypotheses,key=lambda h:h[0],reverse=True):
        if all(_distinct(hypothesis[1],old[1],angle) for old in out):
            out.append(hypothesis)
            if len(out) == count:
                break
    return out


def _refine(points, target, basis, steps, dense):
    best = _proxy(points,target,basis,dense)
    for step in steps:
        for _ in range(2):
            bound = best[1]
            alternatives = [best]
            for axis in range(3):
                for sign in (-1,1):
                    vector = np.eye(3)[axis]*np.deg2rad(step*sign)
                    edit = Rotation.from_rotvec(vector).as_matrix()
                    alternatives.append(_proxy(points,target,edit @ bound,dense))
            proposal = max(alternatives,key=lambda h:h[0])
            if proposal[0] <= best[0]+1e-7:
                break
            best = proposal
    return best


def _hypotheses(coarse, fine, target):
    rolls = np.arange(_ROLL_STEPS)*(2*np.pi/_ROLL_STEPS)
    coarse_rows = []
    for basis in _direction_bases(_COARSE_DIRECTIONS):
        camera = coarse @ basis[:2].astype(np.float32).T
        for roll in rolls:
            co, si = np.cos(roll), np.sin(roll)
            xy = camera @ np.array([[co,si],[-si,co]],dtype=np.float32)
            mask, scale, shift = _mask_from_points(xy,target,False)
            if mask is not None:
                coarse_rows.append((_overlap(mask,target)[0],_with_roll(basis,roll),scale,shift))
    diverse = _select_distinct(coarse_rows, 16, 22.)
    refined = [_refine(coarse,target,h[1],(12.,6.,3.),False) for h in diverse]
    refined = _select_distinct(refined, 12, 11.)
    dense = [_refine(fine,target,h[1],(4.,2.,1.),True) for h in refined]
    top = max(dense,key=lambda h:h[0])[1]
    # Keep plausible opposite and upside-down poses in the search even if
    # different surface samples gave their coarse basin a lower score.
    for signs in ((-1,1,-1), (1,-1,-1), (-1,-1,1)):
        reflected = np.asarray(signs)[:,None]*top
        alternative = _proxy(fine,target,reflected,True)
        if alternative[0] >= max(h[0] for h in dense) - .07:
            dense.append(_refine(fine,target,reflected,(3.,1.),True))
    return _select_distinct(dense, 6, 9.)


def _camera(candidate):
    try:
        record = candidate['camera']
        basis = np.asarray(record['basis'],dtype=float)
        origin = np.asarray(record['origin'],dtype=float)
        offset = np.asarray(record['offset'],dtype=float)
        scale = float(record['scale'])
    except (KeyError,TypeError,ValueError):
        raise ValueError('invalid replay camera') from None
    if (record.get('projection') != 'orthographic' or basis.shape != (3,3)
            or origin.shape != (3,) or offset.shape != (2,)
            or not np.isfinite(basis).all() or not np.isfinite(origin).all()
            or not np.isfinite(offset).all() or not np.isfinite(scale) or scale <= 0
            or not np.allclose(basis@basis.T,np.eye(3),atol=1e-5)
            or not np.isclose(np.linalg.det(basis),-1.,atol=1e-5)):
        raise ValueError('invalid replay camera')
    return basis, origin, scale, offset


def project_fit(v, image, candidate):
    """Return pixel X, Y, and toward-camera depth in the same pixel units."""
    basis, origin, scale, offset = _camera(candidate)
    v = np.asarray(v)
    if (v.ndim != 2 or v.shape[1] != 3 or v.dtype.kind not in 'fiu'
            or len(v) > _MAX_VERTICES or not isinstance(image,Image.Image)
            or image.width * image.height > _MAX_PIXELS):
        raise ValueError('unsupported projection input')
    screen = np.empty(v.shape,np.float32)
    for start in range(0,len(v),65536):
        block = v[start:start+65536]
        view = (block.astype(float)-origin) @ (basis.T * scale)
        view[:,:2] += offset
        screen[start:start+len(block)] = view
    if not np.isfinite(screen).all():
        raise ValueError('non-finite projected coordinates')
    return screen


def _raster(screen, f, width, height):
    remaining = _MAX_RASTER_SAMPLES
    for start in range(0,len(f),65536):
        xy = screen[f[start:start+65536],:2]
        left = np.clip(np.ceil(xy.min(axis=1)-.5),0,[width,height])
        right = np.clip(np.floor(xy.max(axis=1)-.5)+1,0,[width,height])
        boxes = np.maximum(0,right-left)
        remaining -= int(np.prod(boxes,axis=1).sum())
        if remaining < 0:
            raise ValueError('projected triangles exceed the raster budget')
    return _rasterize(screen,f,np.arange(len(f),dtype=np.int32),None,viewport=(width,height))


def render_fit(v, f, image, candidate):
    """Replay the candidate and preserve original zero-based face indices."""
    v, f = _mesh(v,f)
    screen = project_fit(v,image,candidate)
    return _raster(screen,f,image.width,image.height)


def _record(basis, scale, shift, center, span, target):
    return {'camera': {
        'projection':'orthographic', 'basis':basis.tolist(), 'origin':center.tolist(),
        'scale':float(scale/span/target.pixels_per_image_pixel),
        'offset':((shift-target.shift)/target.pixels_per_image_pixel).tolist(),
    }}


def _silhouette_fit(v, f, target, fine, row, center, span):
    _, basis, _, _ = row
    _, _, scale, shift = _proxy(fine,target,basis,True)
    proxy = {'camera': {
        'projection':'orthographic', 'basis':basis.tolist(), 'origin':center.tolist(),
        'scale':float(scale/span), 'offset':shift.tolist(),
    }}
    side = len(target.mask)
    canvas = Image.new('L',(side,side))
    ids,_ = _raster(project_fit(v,canvas,proxy),f,side,side)
    result = _overlap(ids>=0,target)
    return (*result, basis, _record(basis,scale,shift,center,span,target))


def _report(result):
    iou, precision, recall, _, pose = result
    return dict(pose,iou=float(iou),precision=float(precision),recall=float(recall))


def fit_reference(v, f, image):
    """Return bounded orthographic proposals; abstain if geometry is unsupported."""
    alpha, reason = _alpha(image)
    if reason:
        return {'status':'abstain','reason':reason,'candidates':[]}
    v, f = _mesh(v,f)
    source, original, bounds = alpha
    coarse, fine, center, span = _samples(v,f)
    proxy = _target(source,bounds,_PROXY_SIZE)
    exact = _target(source,bounds,_EXACT_SIZE)
    rows = _hypotheses(coarse,fine,proxy)
    final = []
    exhausted = False
    for row in rows:
        try:
            final.append(_silhouette_fit(v,f,exact,fine,row,center,span))
        except ValueError as error:
            if 'raster budget' not in str(error):
                raise
            exhausted = True
    if not final:
        return {'status':'abstain','reason':'raster_budget' if exhausted else 'no_supported_camera',
                'candidates':[]}
    final.sort(key=lambda item:item[0],reverse=True)
    # Recheck top solutions at native image dimensions using all native faces.
    full = []
    for row in final[:4]:
        try:
            ids,_ = render_fit(v,f,image,row[4])
        except ValueError as error:
            if 'raster budget' not in str(error):
                raise
            exhausted = True
            continue
        match = int(np.count_nonzero((ids>=0)&original))
        predicted = int(np.count_nonzero(ids>=0))
        foreground = int(original.sum())
        full.append((match/(predicted+foreground-match), match/max(1,predicted),
                     match/foreground,row[3],row[4]))
    if not full:
        return {'status':'abstain','reason':'raster_budget','candidates':[]}
    full.sort(key=lambda row:row[0],reverse=True)
    best = full[0]
    alternatives = [best]
    for row in full[1:]:
        if all(_distinct(row[3],old[3],_DISTINCT_DEGREES) for old in alternatives):
            alternatives.append(row)
    reports = [_report(row) for row in alternatives]
    visible_competitors = [row for row in alternatives[1:] if best[0]-row[0] < .028]
    if best[0] < .84 or min(best[1:3]) < .90:
        status, reason = 'abstain','silhouette_mismatch'
    elif visible_competitors:
        status, reason = 'ambiguous','distinct_cameras_match_silhouette'
    elif exhausted:
        status, reason = 'ambiguous','some_cameras_exceeded_raster_budget'
    else:
        status, reason = 'ok','supported_orthographic_camera'
    return {'status':status,'reason':reason,'candidates':reports,
            'distinctNearTies':len(visible_competitors), 'searchedCameras':len(rows)}
