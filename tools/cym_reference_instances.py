"""Suggest one complete replica from a conservative repeated-object group photo."""

from dataclasses import dataclass

import numpy as np
from PIL import Image
from scipy import ndimage
from scipy.signal import fftconvolve

from cym_reference_fit import fit_reference
from cym_reference_landmarks import rank_cameras


_MAX_PIXELS = 1_048_576
_MAX_INSTANCES = 8
_MIN_SHAPE_IOU = .91
_MAX_APPEARANCE_DELTA = .17
_CONNECTIVITY = np.ones((3,3),np.uint8)


@dataclass
class _Part:
    mask: np.ndarray
    bounds: tuple[int,int,int,int]
    pixels: int

    def crop(self):
        x,y,r,b=self.bounds
        return self.mask[y:b,x:r]


def _foreground(image):
    rgba=np.array(image.convert('RGBA'),dtype=np.uint8)
    alpha=rgba[:,:,3]
    if (alpha<=16).sum() >= alpha.size//100:
        return rgba, 'alpha'
    rgb=rgba[:,:,:3].astype(np.int16)
    edges=np.concatenate([rgb[0],rgb[-1],rgb[1:-1,0],rgb[1:-1,-1]])
    white=np.median(edges,axis=0)
    if (white.min()<243 or np.ptp(white)>8
            or (np.max(np.abs(edges-white),axis=1)<=8).mean()<.99):
        return None,None
    # Remove only pixels close to a verified, powerfully neutral border.
    distance=np.max(np.abs(rgb-white),axis=2)
    rgba[:,:,3]=np.clip((distance-7)*255/16,0,255).astype(np.uint8)
    return rgba, 'uniform_white_background'


def _parts(labels, minimum):
    areas=np.bincount(labels.ravel())
    objects=ndimage.find_objects(labels)
    picked=[]
    for index, box in enumerate(objects,1):
        if box is None or areas[index]<minimum:
            continue
        y,x=box
        picked.append(_Part(labels==index,(x.start,y.start,x.stop,y.stop),int(areas[index])))
    return picked


def _signature(part, rgb):
    x,y,r,b=part.bounds
    interior=part.crop()
    # A single-pixel tip or severed bridge must not shift the comparison
    # window for the full body. Keep the original component for the output.
    rows=np.flatnonzero(interior.sum(axis=1)>=2)
    cols=np.flatnonzero(interior.sum(axis=0)>=2)
    if len(rows) and len(cols):
        region=np.s_[rows[0]:rows[-1]+1,cols[0]:cols[-1]+1]
        interior=interior[region]
        colors=rgb[y:b,x:r][region]
    else:
        colors=rgb[y:b,x:r]
    crop=Image.fromarray(colors)
    mask=Image.fromarray(interior)
    width,height=crop.size
    scale=72/max(width,height)
    dims=(max(1,round(width*scale)),max(1,round(height*scale)))
    origin=((80-dims[0])//2,(80-dims[1])//2)
    mask_canvas=Image.new('1',(80,80))
    color_canvas=Image.new('RGB',(80,80))
    mask_canvas.paste(mask.resize(dims,Image.Resampling.NEAREST),origin)
    color_canvas.paste(crop.resize(dims,Image.Resampling.BILINEAR),origin)
    return np.asarray(mask_canvas,dtype=bool),np.asarray(color_canvas,dtype=np.float32)/255.


def _agree(a,b,first,second):
    if min(a.pixels,b.pixels)/max(a.pixels,b.pixels)<.82:
        return False,0.
    dims_a=np.diff(np.asarray(a.bounds).reshape(2,2),axis=0)[0]
    dims_b=np.diff(np.asarray(b.bounds).reshape(2,2),axis=0)[0]
    if np.min(np.minimum(dims_a,dims_b)/np.maximum(dims_a,dims_b))<.85:
        return False,0.
    mask_a,color_a=first
    mask_b,color_b=second
    common=mask_a&mask_b
    iou=float(common.sum()/np.count_nonzero(mask_a|mask_b))
    core=ndimage.binary_erosion(common,iterations=2)
    if iou<_MIN_SHAPE_IOU or core.sum()<30:
        return False,iou
    residual=np.max(np.abs(color_a[core]-color_b[core]),axis=1)
    return bool(np.quantile(residual,.80)<=_MAX_APPEARANCE_DELTA),iou


def _cluster(parts,rgb):
    signatures=[_signature(p,rgb) for p in parts]
    count=len(parts)
    connect=np.eye(count,dtype=bool)
    shapes=np.eye(count)
    for a in range(count):
        for b in range(a+1,count):
            equal,iou=_agree(parts[a],parts[b],signatures[a],signatures[b])
            connect[a,b]=connect[b,a]=equal
            shapes[a,b]=shapes[b,a]=iou
    # Pairwise agreement throughout the cluster. Similarity through an
    # intermediate object alone does not establish a set of repeated copies.
    cliques=[]
    order=np.argsort(-connect.sum(axis=1),kind='stable')
    for seed in order:
        match=[seed]
        for rival in order:
            if rival!=seed and connect[rival,match].all():
                match.append(rival)
        cliques.append(match)
    selected=max(cliques,key=lambda g:(len(g),float(shapes[np.ix_(g,g)].sum())))
    center=max(selected,key=lambda j:float(shapes[j,selected].sum()))
    return selected,int(center)


def _cores(foreground,minimum):
    original,_=ndimage.label(foreground,structure=_CONNECTIVITY)
    parts=_parts(original,minimum)
    yield parts,0
    height,width=foreground.shape
    span=min(height,width)
    # A one- or two-pixel connector can separate cleanly. Reject wider
    # cuts here; they are handled only as an explained overlapping copy.
    depth=ndimage.distance_transform_edt(foreground)
    for shift in (1,2) if span>=160 else (1,):
        cores,count=ndimage.label(depth>shift,structure=_CONNECTIVITY)
        if count<2 or count>150:
            continue
        size=np.bincount(cores.ravel())
        keep=size>=.85*minimum
        keep[0]=False
        cores[~keep[cores]]=0
        if keep.sum()<=len(parts) or keep.sum()>_MAX_INSTANCES:
            continue
        nearest_distance, nearest=ndimage.distance_transform_edt(cores==0,return_indices=True)
        near_core=nearest_distance<=shift+np.sqrt(2.)
        recovered=cores[tuple(nearest)]*foreground*near_core
        yield _parts(recovered,minimum),shift


def _matches_touching(part, exemplar, rgb):
    crop=part.crop()
    px,py,pr,pb=part.bounds
    ex,ey,er,eb=exemplar.bounds
    template=exemplar.crop()
    photo=rgb[py:pb,px:pr]
    model=rgb[ey:eb,ex:er]
    copies=int(round(part.pixels/exemplar.pixels))
    if not 2<=copies<=_MAX_INSTANCES or abs(part.pixels/exemplar.pixels-copies)>.24:
        return None
    proposed=[]
    for factor in (.96,1.,1.04):
        shape=(round(template.shape[1]*factor),round(template.shape[0]*factor))
        pattern=np.asarray(Image.fromarray(template).resize(shape,Image.Resampling.NEAREST))
        reference=np.asarray(Image.fromarray(model).resize(shape,Image.Resampling.BILINEAR))
        if any(a>b for a,b in zip(pattern.shape,crop.shape)):
            continue
        convolution=fftconvolve(crop.astype(np.float32),pattern[::-1,::-1],mode='valid')
        scores=convolution/np.count_nonzero(pattern)
        y,x=np.nonzero((scores>=.92)&(scores==ndimage.maximum_filter(scores,size=7)))
        for align in np.argsort(scores[y,x])[-16:][::-1]:
            row,col=int(y[align]),int(x[align])
            height,width=pattern.shape
            rgba=photo[row:row+height,col:col+width]
            core=ndimage.binary_erosion(pattern,iterations=2)&crop[row:row+height,col:col+width]
            difference=np.max(np.abs(rgba.astype(float)-reference.astype(float)),axis=2)
            if core.sum() and np.quantile(difference[core],.8)<=255*_MAX_APPEARANCE_DELTA:
                proposed.append((float(scores[row,col]),row,col,pattern))
    result=np.zeros_like(crop)
    count=0
    for _,y,x,pattern in sorted(proposed,key=lambda row:row[0],reverse=True):
        h,w=pattern.shape
        view=result[y:y+h,x:x+w]
        if np.count_nonzero(view&pattern)>.12*pattern.sum():
            continue
        view |= pattern
        count+=1
        if count==copies:
            break
    intersection=np.count_nonzero(crop&result)
    union=np.count_nonzero(crop|result)
    if count!=copies or not union or intersection/union<.90:
        return None
    return copies


def _choose(mask,rgb):
    count=int(mask.sum())
    minimum=max(70,round(count*.025))
    for parts,erosion in _cores(mask,minimum):
        if not 2<=len(parts)<=_MAX_INSTANCES or sum(p.pixels for p in parts)<.97*count:
            continue
        selected,leader=_cluster(parts,rgb)
        if len(selected)<2:
            continue
        exemplar=parts[leader]
        touching=0
        for i,part in enumerate(parts):
            if i in selected:
                continue
            duplicates=_matches_touching(part,exemplar,rgb)
            if duplicates is None:
                break
            touching+=duplicates
        else:
            if len(selected)+touching<=_MAX_INSTANCES:
                return exemplar,dict(independentCopies=len(selected),explainedTouchingCopies=touching,
                                     erosionPixels=erosion,foregroundPixels=count)
    return None,{}


def _masked(rgba,mask):
    # Keep antialiasing within one pixel of this component, never pixels
    # already assigned to a second opaque component.
    keep=mask|(ndimage.binary_dilation(mask)&(rgba[:,:,3]<128))
    result=rgba.copy()
    result[:,:,3]=np.where(keep,rgba[:,:,3],0)
    return Image.fromarray(result)


def suggest_instance(v, f, image, *, whole_fit=None):
    """Return a report and original-sized mask; reuse the fit for the same alpha image."""
    details=dict(status='abstain',reason='unsupported_image')
    if (not isinstance(image,Image.Image) or min(image.size)<25
            or image.width*image.height>_MAX_PIXELS):
        return details,None
    rgba,source=_foreground(image)
    if rgba is None:
        return details,None
    details['source']=source
    foreground=rgba[:,:,3]>=128
    if (foreground.sum()<140 or foreground[0].any() or foreground[-1].any()
            or foreground[:,0].any() or foreground[:,-1].any()):
        details['reason']='incomplete_group_foreground'
        return details,None
    exemplar,evidence=_choose(foreground,rgba[:,:,:3])
    if exemplar is None:
        details['reason']='no_complete_repeated_instance_consensus'
        return details,None
    details.update(evidence)
    try:
        whole=(whole_fit if source=='alpha' and whole_fit is not None
               else fit_reference(v,f,Image.fromarray(rgba)))
        details['wholeFitIou']=max((r['iou'] for r in whole['candidates']),default=None)
        if whole['status'] in ('ok','ambiguous'):
            details['reason']='whole_geometry_already_fits'
            return details,None
        if whole['reason']!='silhouette_mismatch':
            details['reason']='whole_geometry_could_not_be_checked'
            return details,None
        masked=_masked(rgba,exemplar.mask)
        fit=fit_reference(v,f,masked)
        details['instanceFit']=fit
        details['selectedBounds']=list(exemplar.bounds)
        if fit['status']=='abstain' or not fit['candidates'] or fit['candidates'][0]['iou']<.90:
            details['reason']='instance_does_not_fit_mesh'
            return details,None
        rank=rank_cameras(v,f,masked,fit)
        details['instanceRank']=rank
        winner=rank.get('winner')
        if rank['status']!='ok' or not isinstance(winner,int) or not 0<=winner<len(fit['candidates']):
            details['reason']='instance_camera_uncorroborated'
            return details,None
    except ValueError:
        details['reason']='geometry_unavailable_or_over_budget'
        return details,None
    details.update(status='ok',reason='complete_repeated_instance_matches_mesh')
    return details,masked
