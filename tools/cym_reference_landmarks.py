"""Rank existing reference poses using only visible geometric image cues."""

import numpy as np
from PIL import Image
from scipy import ndimage

from cym_reference_fit import project_fit, render_fit


_MAX_CANDIDATES = 8
_MIN_OVERLAP = .88
_NEAR_OUTLINE = .045
_MIN_EDGE_LIFT = .07
_MIN_MARGIN = .07
_MIN_CELLS = 3


def _photo_fields(image):
    rgba = np.asarray(image.convert('RGBA'),dtype=np.uint8)
    foreground = rgba[:,:,3]>=128
    if not foreground.any() or (rgba[:,:,3]<=16).sum() < max(16,foreground.size//200):
        return None
    xy = np.column_stack(np.nonzero(foreground))
    lo, hi = xy.min(axis=0), xy.max(axis=0)
    span = float(np.max(hi-lo+1))
    radius = int(np.clip(round(span/125),2,7))
    interior = ndimage.distance_transform_edt(foreground) > 2*radius
    if int(interior.sum()) < 160:
        return None

    rgb = rgba[:,:,:3].astype(np.float32)/255.
    smooth = ndimage.gaussian_filter(rgb,(max(.7,span/450),max(.7,span/450),0))
    dy, dx = np.gradient(smooth,axis=(0,1))
    channel = np.argmax(dx*dx+dy*dy,axis=2,keepdims=True)
    dx = np.take_along_axis(dx,channel,axis=2)[:,:,0]
    dy = np.take_along_axis(dy,channel,axis=2)[:,:,0]
    strength=np.hypot(dx,dy)
    cutoff = max(.025,float(np.quantile(strength[interior],.80)))
    yy,xx=np.indices(foreground.shape,dtype=np.float32)
    mag=np.maximum(strength,1.e-6)
    offset=np.array([dy/mag,dx/mag],dtype=np.float32)
    grid=np.stack([yy,xx])
    heads=ndimage.map_coordinates(strength,grid+offset,order=1,mode='nearest')
    tails=ndimage.map_coordinates(strength,grid-offset,order=1,mode='nearest')
    edge=interior & (strength>=cutoff) & (strength>=heads) & (strength>=tails)
    if int(edge.sum()) < max(24, .0005*int(interior.sum())):
        return None
    dist, neighbor=ndimage.distance_transform_edt(~edge,return_indices=True)
    return dict(rgb=rgb,foreground=foreground,interior=interior,radius=radius,span=span,
                edge=edge,distance=dist,near=neighbor,ux=dx/mag,uy=dy/mag,lo=lo,hi=hi)


def _visible_normals(v,f,image,candidate,ids):
    where=ids>=0
    face, reverse=np.unique(ids[where],return_inverse=True)
    view=project_fit(v,image,candidate)
    tri=view[f[face]].astype(float)
    cross=np.cross(tri[:,1]-tri[:,0],tri[:,2]-tri[:,0])
    length=np.linalg.norm(cross,axis=1)
    normals=cross/np.maximum(length[:,None],1.e-20)
    normals *= np.where(normals[:,2:]<0,-1.,1.)
    visible=np.zeros(ids.shape+(3,),np.float32)
    visible[where]=normals[reverse]
    return visible


def _geometry_edges(depth, normals, interior, radius):
    # Subtract the depth change predicted by adjacent tangent planes.
    slope=-normals[:,:,:2]/np.maximum(normals[:,:,2:],.12)
    slope=np.clip(slope,-6,6)
    front=np.where(interior,depth,0.)
    depth_dx=np.zeros(depth.shape,np.float32)
    depth_dy=depth_dx.copy()
    normal_dx=depth_dx.copy()
    normal_dy=depth_dx.copy()
    for axis, depth_edge, normal_edge in ((1,depth_dx,normal_dx),(0,depth_dy,normal_dy)):
        low=[slice(None),slice(None)]
        high=low.copy()
        low[axis],high[axis]=slice(None,-1),slice(1,None)
        low, high=tuple(low),tuple(high)
        valid=interior[low]&interior[high]
        component=1-axis
        tangent=(slope[low][...,component]+slope[high][...,component])*.5
        residual=np.abs(front[high]-front[low]-tangent)
        jump=valid & (residual>=max(1.6,.65*radius))
        a,b=normals[low],normals[high]
        cos=np.einsum('ijk,ijk->ij',a,b)
        hard=valid & ~jump & (cos < np.cos(np.deg2rad(32.)))
        depth_edge[high]=np.where(jump,np.minimum(residual,10.),0.)
        normal_edge[high]=np.where(hard,1.-cos,0.)
    return (depth_dx,depth_dy),(normal_dx,normal_dy)


def _camera_cells(y,x,photo):
    lo_y,lo_x=photo['lo']
    hi_y,hi_x=photo['hi']
    rows=np.clip((4*(y-lo_y)//max(1,hi_y-lo_y+1)),0,3)
    cols=np.clip((4*(x-lo_x)//max(1,hi_x-lo_x+1)),0,3)
    return rows*4+cols


def _edge_alignment(components, photo):
    dx,dy=components
    y,x=np.nonzero((dx>0)|(dy>0))
    if not len(y):
        return dict(count=0,fraction=0.,chance=0.,lift=0.,matchedCells=0)
    magnitude=np.hypot(dx[y,x],dy[y,x])
    nx,ny=dx[y,x]/magnitude,dy[y,x]/magnitude
    distance, near=photo['distance'],photo['near']
    tolerance=photo['radius']
    cells=_camera_cells(y,x,photo)

    def check(move_y,move_x):
        ay=np.clip(y+move_y,0,distance.shape[0]-1)
        ax=np.clip(x+move_x,0,distance.shape[1]-1)
        ny_photo,nx_photo=near[:,ay,ax]
        orientation=np.maximum(
            np.abs(nx*photo['ux'][ny_photo,nx_photo]+ny*photo['uy'][ny_photo,nx_photo]),
            np.abs(nx*photo['ux'][ny_photo,nx_photo]-ny*photo['uy'][ny_photo,nx_photo]),
        )
        return (distance[ay,ax]<=tolerance) & (orientation>=.7) & photo['interior'][ay,ax]

    hits=check(0,0)
    # Estimate local chance with displacements larger than the match radius.
    step=tolerance*3
    jitter=[(step,0),(-step,0),(0,step),(0,-step),(step,step),(-step,-step)]
    chance=float(np.median([check(yj,xj).mean() for yj,xj in jitter]))
    fraction=float(hits.mean())
    support=np.bincount(cells,weights=hits,minlength=16)
    eligible=np.bincount(cells,minlength=16)
    good=(support>=6) & (support>=eligible*(chance+.06))
    return dict(count=len(y),fraction=fraction,chance=chance,lift=fraction-chance,
                matchedCells=int(good.sum()))


def _shading_correlation(normals, interior, photo):
    # Learn a single light only on one spatial fold. Subtract chromatic
    # class means to avoid treating differently painted regions as one albedo.
    y,x=np.nonzero(interior & (photo['distance']>photo['radius']))
    if len(y)<180:
        return None
    stride=max(1,len(y)//18000)
    y,x=y[::stride],x[::stride]
    color=photo['rgb'][y,x]
    total=color.sum(axis=1)
    stable=(total>.16)&(color.max(axis=1)<.99)
    x,y,total,color=x[stable],y[stable],total[stable],color[stable]
    if len(y)<180:
        return None
    chroma=np.rint(14*color[:,:2]/total[:,None]).astype(int)
    key=chroma[:,0]*15+chroma[:,1]
    n=normals[y,x].astype(float)
    value=np.log(total.astype(float))
    cells=_camera_cells(y,x,photo)
    split=((cells//4)+(cells%4))%2==0
    scores=[]
    for train in (split,~split):
        count=np.bincount(key[train],minlength=225)
        valid=count[key]>=18
        training=train&valid
        check=~train&valid
        if min(training.sum(),check.sum())<70:
            continue
        avg=np.column_stack(
            [np.bincount(key[train],weights=values[train],minlength=225)/np.maximum(count,1)
             for values in [value,*n.T]])
        target=value-avg[key,0]
        centered=n-avg[key,1:]
        if np.std(target[check])<.04:
            continue
        # A small ridge protects near-planar and sparse illumination samples.
        gram=centered[training].T @ centered[training]
        light=np.linalg.solve(gram+np.eye(3)*(training.sum()*.012),
                              centered[training].T @ target[training])
        prediction=centered[check]@light
        if np.std(prediction)<.008:
            continue
        scores.append(float(np.corrcoef(prediction,target[check])[0,1]))
    return float(np.mean(scores)) if len(scores)==2 else None


def supported_edges(matches):
    """Require a match above local chance in several separate image cells."""
    return any(m['count']>=40 and m['fraction']>=.25 and m['lift']>=_MIN_EDGE_LIFT
               and m['matchedCells']>=_MIN_CELLS for m in matches)


def _score(v,f,image,photo,candidate):
    ids,depth=render_fit(v,f,image,candidate)
    fit=ids>=0
    intersection=photo['foreground']&fit
    iou=float(intersection.sum()/np.count_nonzero(photo['foreground']|fit))
    margin=ndimage.distance_transform_edt(fit)>2*photo['radius']
    interior=photo['interior']&margin
    normals=_visible_normals(v,f,image,candidate,ids)
    depth_edges,crease_edges=_geometry_edges(depth,normals,interior,photo['radius'])
    depth_match=_edge_alignment(depth_edges,photo)
    crease_match=_edge_alignment(crease_edges,photo)
    light=_shading_correlation(normals,interior,photo)
    max_lift=max(depth_match['lift'],crease_match['lift'])
    combined=.75*max_lift+.25*min(depth_match['lift'],crease_match['lift'])
    score=combined+.08*max(0.,light or 0.)
    supported=supported_edges((depth_match,crease_match))
    return dict(iou=iou,interiorPixels=int(interior.sum()),depth=depth_match,
                normalCrease=crease_match,lightCorrelation=light,
                score=float(score),geometricallySupported=supported)


def rank_cameras(v, f, image, fit):
    """Independently score candidates in their original order, without editing fit."""
    candidates=fit.get('candidates',()) if isinstance(fit,dict) else ()
    if not isinstance(candidates,(list,tuple)) or len(candidates)>_MAX_CANDIDATES:
        return dict(status='abstain',winner=None,reason='invalid_candidate_list',scores=[])
    scores=[dict(index=index,score=None) for index in range(len(candidates))]
    if not candidates or fit.get('status')=='abstain':
        return dict(status='abstain',winner=None,reason='no_supported_silhouette_fit',scores=scores)
    if not isinstance(image,Image.Image) or image.width*image.height > 1_048_576:
        return dict(status='abstain',winner=None,reason='landmark_budget',scores=scores)
    photo=_photo_fields(image)
    if photo is None:
        return dict(status='ambiguous',winner=None,reason='no_stable_inner_photo_edges',scores=scores)

    best_outline=max(float(c.get('iou',0.)) for c in candidates)
    eligible=[]
    for index,candidate in enumerate(candidates):
        if float(candidate.get('iou',0.)) < max(_MIN_OVERLAP,best_outline-_NEAR_OUTLINE):
            scores[index]['reason']='outside_close_silhouette_candidates'
            continue
        try:
            evidence=_score(v,f,image,photo,candidate)
        except ValueError:
            scores[index]['reason']='candidate_not_renderable'
            continue
        scores[index].update(evidence)
        if evidence['iou']>=_MIN_OVERLAP:
            eligible.append(scores[index])
    sorted_scores=sorted(eligible,key=lambda item:item['score'],reverse=True)
    if not sorted_scores:
        return dict(status='abstain',winner=None,reason='no_replayable_camera',scores=scores)
    first=sorted_scores[0]
    if not first['geometricallySupported']:
        return dict(status='ambiguous',winner=None,reason='inner_landmarks_do_not_support_a_pose',scores=scores)
    if len(sorted_scores)>1 and first['score']-sorted_scores[1]['score']<_MIN_MARGIN:
        return dict(status='ambiguous',winner=None,reason='inner_landmarks_tied',scores=scores)
    if len(sorted_scores)<2 and fit.get('status')=='ambiguous':
        return dict(status='ambiguous',winner=None,reason='an_alternative_cannot_be_checked',scores=scores)
    return dict(status='ok',winner=first['index'],reason='distinct_inner_geometry_matches_reference',
                scores=scores)
