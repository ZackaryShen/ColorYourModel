"""Number visible regions in the pixel coordinates of a cached model view."""

from io import BytesIO

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy.ndimage import distance_transform_edt


def atlas(views, view_id, limit=20):
    """Return a pseudocolor JPEG and rows for labels with room for readable markers."""
    if (isinstance(limit, (bool, np.bool_)) or not isinstance(limit, (int, np.integer))
            or limit < 1):
        raise ValueError("limit must be a positive integer")
    faces, labels, jpeg = views.label_raster(view_id)
    if not len(labels):
        return jpeg, []

    # Distances to the nearest boundary account for holes and disconnected fragments.
    visible = faces >= 0
    keys, inverse, counts = np.unique(labels, return_inverse=True, return_counts=True)
    regions = np.full(faces.shape, -1, dtype=np.int32)
    regions[visible] = inverse
    interior = np.zeros(faces.shape, dtype=bool)
    core = regions[1:-1, 1:-1]
    interior[1:-1, 1:-1] = ((core >= 0) & (core == regions[:-2, 1:-1])
                             & (core == regions[2:, 1:-1]) & (core == regions[1:-1, :-2])
                             & (core == regions[1:-1, 2:]))
    clearance = distance_transform_edt(interior)[visible]
    best_clearance = np.zeros(len(keys))
    np.maximum.at(best_clearance, inverse, clearance)
    best_pixels = np.full(len(keys), faces.size, dtype=np.intp)
    best = clearance == best_clearance[inverse]
    np.minimum.at(best_pixels, inverse[best], np.flatnonzero(visible)[best])

    # Large areas get priority. Narrow fragments stay colored and can be inspected by zooming.
    ordered = np.argsort(-counts, kind="stable")
    rows = []
    with Image.open(BytesIO(jpeg)) as source:
        image = source.convert("RGB")
    draw = ImageDraw.Draw(image)
    for region in ordered[best_clearance[ordered] >= 13]:
        index = len(rows) + 1
        number = str(index)
        radius = 16 if best_clearance[region] >= 17 else 12
        font = ImageFont.load_default(size=20 if radius == 16 else 15)
        if font.getlength(number) > 2 * (radius - 3):
            continue
        y, x = divmod(int(best_pixels[region]), faces.shape[1])
        draw.ellipse((x - radius, y - radius, x + radius, y + radius),
                     fill="#202631", outline="#ffffff", width=2)
        draw.text((x, y), number, font=font, fill="#ffffff", anchor="mm")
        rows.append(dict(index=index, label=int(keys[region]), pixel=[x, y],
                         pixels=int(counts[region])))
        if len(rows) == limit:
            break

    if not rows:
        return jpeg, rows
    output = BytesIO()
    image.save(output, format="JPEG", quality=92, subsampling=0)
    return output.getvalue(), rows
