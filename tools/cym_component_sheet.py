"""Show the same unlabeled CYM region in context across cached model views."""
from io import BytesIO

import numpy as np
from PIL import Image, ImageDraw, ImageFont


def component_sheet(scene, view_ids, offset=0):
    if not 2 <= len(view_ids) <= 4 or any(v not in scene.frames for v in view_ids):
        raise ValueError('Use two to four current, nonempty views')
    directions = np.array([scene.frames[v]['camera']['toward_camera'] for v in view_ids])
    if np.any(np.triu(directions @ directions.T, 1) >= .99999):
        raise ValueError('Use distinct directions, not repeated zooms')

    keys, inverse = np.unique(scene.regions.labels, return_inverse=True)
    _, area = scene.regions._geometry()
    areas = np.bincount(inverse, weights=area)
    images, rasters, counts = [], [], []
    for v in view_ids:
        ids, _, jpeg = scene.views.label_raster(v)
        visible = ids >= 0
        raster = np.full(ids.shape, -1, np.int32)
        raster[visible] = inverse[ids[visible]]
        rasters.append(raster)
        counts.append(np.bincount(raster[visible], minlength=len(keys)))
        with Image.open(BytesIO(jpeg)) as image:
            images.append(image.convert('L').convert('RGB'))
    counts = np.stack(counts, axis=1)
    missing = [i for i, key in enumerate(keys) if key and key not in scene.names]
    ranked = sorted((i for i in missing if counts[i].any()), key=lambda i: -areas[i])
    if not 0 <= offset < len(ranked):
        raise ValueError('No more visible unnamed regions. Change the view or inspect_unassigned.')

    # One tile per ID. Keep the projection intact so thin and paired parts stay locatable.
    page = ranked[offset:offset + 12]
    w, h = 188, 218
    columns = min(3, len(page))
    sheet = Image.new('RGB', (columns*2*w, ((len(page)+columns-1)//columns)*h), '#243042')
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=18)
    rows = []
    for index, i in enumerate(page):
        x, y = (index % columns)*2*w, (index // columns)*h
        selected = [int(j) for j in np.argsort(-counts[i], kind='stable')[:2] if counts[i, j]]
        for slot, j in enumerate(selected):
            tile = images[j].copy()
            mask = Image.fromarray((rasters[j] == i).astype(np.uint8)*255)
            tile.paste('#f44918', (0, 0, tile.width, tile.height), mask)
            sheet.paste(tile.resize((w-2, w-2), Image.Resampling.LANCZOS), (x+slot*w, y+30))
        label = int(keys[i])
        numbers = [j+1 for j in selected]
        draw.text((x+8, y+4), f'ID {label}     view '+', '.join(map(str, numbers)),
                  font=font, fill='white')
        rows.append(dict(label=label, views=numbers, pixels=counts[i].tolist(),
                         areaFraction=round(float(areas[i] / areas.sum()), 6) if areas.sum() else 0.))
    out = BytesIO()
    sheet.save(out, format='JPEG', quality=92, subsampling=0)
    end = offset + len(page)
    return out.getvalue(), dict(revision=scene.revision, regions=rows, unseen=len(missing)-len(ranked),
                                nextOffset=end if end < len(ranked) else None)
