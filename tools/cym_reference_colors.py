"""Find well-supported visible color families in one reference image."""

import numpy as np
from scipy import ndimage
from scipy.signal import find_peaks
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components


# Oklab preserves channel ratios under a neutral change in linear exposure.
_RGB_TO_LMS = np.array([[.41222147, .53633254, .05144599],
                        [.21190350, .68069955, .10739696],
                        [.08830246, .28171884, .62997870]], dtype=np.float32)
_LMS_TO_LAB = np.array([[.21045426, .79361779, -.00407205],
                        [1.97799850, -2.42859221, .45059371],
                        [.02590404, .78277177, -.80867577]], dtype=np.float32)
_SRGB = np.arange(256, dtype=np.float32) / 255
_LINEAR = np.where(_SRGB <= .04045, _SRGB / 12.92, ((_SRGB + .055) / 1.055) ** 2.4)
_N8 = np.ones((3, 3), dtype=bool)
_HUE_BINS = 120  # Three degrees per bin.
_NEUTRAL_CHROMA = .045


def _oklab(rgb):
    linear = _LINEAR[rgb]
    return np.cbrt(linear @ _RGB_TO_LMS.T) @ _LMS_TO_LAB.T


def _paired_neighbors(channel, eligible, tolerance):
    """Opposite neighbors can support a narrow line as well as a flat patch."""
    height, width = eligible.shape
    padded = np.pad(channel, ((1, 1), (1, 1)) + ((0, 0),) * (channel.ndim - 2))
    padded_mask = np.pad(eligible, 1, constant_values=False)
    paired = np.zeros_like(eligible, dtype=np.uint8)
    tol2 = tolerance ** 2
    for dy, dx in ((0, 1), (1, 0), (1, 1), (1, -1)):
        selected = eligible.copy()
        for y, x in ((1 + dy, 1 + dx), (1 - dy, 1 - dx)):
            delta = channel - padded[y:y + height, x:x + width]
            square = delta * delta
            if channel.ndim == 3:
                square = square.sum(axis=-1)
            selected &= padded_mask[y:y + height, x:x + width] & (square <= tol2)
        paired += selected
    return paired


def _interpolated_edge(rgb, opaque, hue, chroma):
    """An intermediate pixel between contrasting neighbors may be antialiasing."""
    height, width = opaque.shape
    pixels = rgb.astype(np.float32) / 255.
    padded = np.pad(pixels, ((1, 1), (1, 1), (0, 0)))
    eligible = np.pad(opaque, 1, constant_values=False)
    padded_hue = np.pad(hue, 1)
    strong_chroma = np.pad(chroma >= .09, 1)
    mixed = np.zeros_like(opaque)
    for dy, dx in ((0, 1), (1, 0), (1, 1), (1, -1)):
        y, x = 1 - dy, 1 - dx
        left = padded[y:y + height, x:x + width]
        have_left = eligible[y:y + height, x:x + width]
        left_hue = padded_hue[y:y + height, x:x + width]
        left_color = strong_chroma[y:y + height, x:x + width]
        y, x = 1 + dy, 1 + dx
        right = padded[y:y + height, x:x + width]
        have_right = eligible[y:y + height, x:x + width]
        right_hue = padded_hue[y:y + height, x:x + width]
        right_color = strong_chroma[y:y + height, x:x + width]
        same_hue = left_color & right_color & (_hue_distance(left_hue, right_hue) <= 13.)
        direction = right - left
        contrast = np.einsum('...i,...i->...', direction, direction)
        offset = pixels - left
        dot = np.einsum('...i,...i->...', offset, direction)
        position = np.divide(dot, contrast, out=np.zeros_like(dot), where=contrast > 0)
        residual_sq = np.einsum('...i,...i->...', offset, offset) - position * dot
        mixed |= (have_left & have_right & ~same_hue & (contrast >= .15 ** 2) & (position >= .18)
                  & (position <= .82) & (residual_sq <= .038 ** 2))
    return opaque & mixed


def _histogram(values, eligible, coherence, bins):
    weighted = np.where(coherence >= 2, 2., np.where(coherence > 0, 1., 0.))
    return np.bincount(values[eligible], weights=weighted[eligible], minlength=bins)


def _hue_distance(left, right):
    return np.abs((left - right + 180.) % 360. - 180.)


def _hue_modes(histogram, minimum):
    smooth = ndimage.gaussian_filter1d(histogram, 1.25, mode='wrap')
    tiled = np.tile(smooth, 3)
    peaks, measures = find_peaks(tiled, prominence=max(1.0, minimum / 7), distance=6)
    candidates = []
    for idx, prominence in zip(peaks, measures['prominences']):
        if not _HUE_BINS <= idx < 2 * _HUE_BINS:
            continue
        slot = idx % _HUE_BINS
        core = np.take(histogram, np.arange(slot - 2, slot + 3), mode='wrap').sum()
        shoulder = np.take(smooth, [slot - 7, slot + 7], mode='wrap').mean()
        if core >= minimum and smooth[slot] >= 1.55 * shoulder and prominence >= .23 * smooth[slot]:
            candidates.append(float(slot * 3 + 1.5))
    return candidates


def _lightness_modes(histogram, minimum):
    smooth = ndimage.gaussian_filter1d(histogram, 1.25, mode='constant')
    peaks, measures = find_peaks(np.r_[0., smooth, 0.], prominence=max(1.0, minimum / 7), distance=7)
    candidates = []
    for idx, prominence in zip(peaks - 1, measures['prominences']):
        core = histogram[max(0, idx - 3):idx + 4].sum()
        shoulder = np.mean(smooth[np.clip([idx - 7, idx + 7], 0, len(smooth) - 1)])
        if core >= minimum and smooth[idx] >= 1.65 * shoulder and prominence >= .24 * smooth[idx]:
            candidates.append(float(idx + .5))
    return candidates


def _merge_lightness_modes(modes):
    """Nearby neutral peaks can be the same gray on differently lit planes."""
    merged = []
    for mode in modes:
        if not merged or mode - merged[-1][-1] >= 11.:
            merged.append([])
        merged[-1].append(mode)
    return merged


def _neutral_matches(lightness, modes):
    best = np.full(lightness.shape, np.inf, dtype=np.float32)
    second = best.copy()
    index = np.zeros(lightness.shape, dtype=np.int16)
    for number, shades in enumerate(modes, 1):
        distance = np.full(lightness.shape, np.inf, dtype=np.float32)
        for shade in shades:
            distance = np.minimum(distance, np.abs(lightness - shade))
        replace = distance < best
        second = np.where(replace, best, np.minimum(second, distance))
        best = np.minimum(best, distance)
        index[replace] = number
    close = np.clip(1. - best / 11., 0., 1.)
    gap = np.ones(lightness.shape, dtype=np.float32)
    if len(modes) > 1:
        gap = np.clip((second - best) / 5., 0., 1.)
    return index, close * gap, best


def _chromatic_matches(hue, chroma, neutral_count, modes):
    best = np.full(hue.shape, 180., dtype=np.float32)
    second = best.copy()
    index = np.zeros(hue.shape, dtype=np.int16)
    for number, mode in enumerate(modes, neutral_count + 1):
        distance = _hue_distance(hue, mode)
        replace = distance < best
        second = np.where(replace, best, np.minimum(second, distance))
        best = np.minimum(best, distance)
        index[replace] = number
    close = np.clip(1. - best / 21., 0., 1.)
    gap = np.clip((second - best) / 11., 0., 1.)
    saturation = np.clip((chroma - .036) / .045, 0., 1.)
    return index, close * gap * saturation, best


def _smooth_patches(channel, mask, step, circular=False):
    grid = np.arange(channel.size, dtype=np.int32).reshape(channel.shape)
    horizontal_step = np.abs(np.diff(channel, axis=1))
    vertical_step = np.abs(np.diff(channel, axis=0))
    if circular:
        horizontal_step = np.minimum(horizontal_step, 360. - horizontal_step)
        vertical_step = np.minimum(vertical_step, 360. - vertical_step)
    horizontal = mask[:, :-1] & mask[:, 1:] & (horizontal_step <= step)
    vertical = mask[:-1] & mask[1:] & (vertical_step <= step)
    starts = np.r_[grid[:, :-1][horizontal], grid[:-1][vertical]]
    ends = np.r_[grid[:, 1:][horizontal], grid[1:][vertical]]
    graph = coo_matrix((np.ones(len(starts), dtype=bool), (starts, ends)), shape=(grid.size, grid.size))
    count, patches = connected_components(graph.tocsr(), directed=False)
    return count, patches.reshape(channel.shape)


def _reject_shading_splits(lightness, neutral, index, strength, seed, modes):
    """Abstain from secondary gray peaks joined by a smooth visible lightness path."""
    if modes < 2:
        return strength
    count, patches = _smooth_patches(lightness, neutral, 2.1)
    anchors = neutral & seed & (strength >= .5)
    pairs = patches[anchors].astype(np.int64) * modes + index[anchors] - 1
    keys, weights = np.unique(pairs, return_counts=True)
    owners = np.zeros(count, dtype=np.int16)
    residents = keys // modes
    ranks = np.lexsort((weights, residents))
    ranked_residents = residents[ranks]
    winners = ranks[np.r_[ranked_residents[1:] != ranked_residents[:-1], True]] if len(ranks) else ranks
    other = np.ones(len(keys), dtype=bool)
    other[winners] = False
    competing = np.zeros(count, dtype=np.int32)
    np.maximum.at(competing, residents[other], weights[other])
    contested = competing[residents[winners]] >= np.maximum(6, weights[winners] * .45)
    owners[residents[winners]] = np.where(contested, -1, keys[winners] % modes + 1)
    dominant = owners[patches]
    reject = (dominant < 0) | ((dominant > 0) & (dominant != index))
    return np.where(neutral & reject, 0., strength)


def _reject_hue_ramps(hue, colored, confidence):
    """Reject broad hue variation connected without a color step."""
    if not np.any(confidence[colored] >= .22):
        return confidence
    count, patches = _smooth_patches(hue, colored, 5., circular=True)
    ids = patches[colored]
    angle = np.radians(hue[colored])
    sizes = np.bincount(ids, minlength=count)
    x = np.bincount(ids, weights=np.cos(angle), minlength=count)
    y = np.bincount(ids, weights=np.sin(angle), minlength=count)
    diffuse = (sizes >= 24) & (np.hypot(x, y) < .935 * sizes)
    return np.where(colored & diffuse[patches], 0., confidence)


def _stable_component(mask, seeds, minimum):
    components, count = ndimage.label(mask, structure=_N8)
    sizes = np.bincount(components.ravel(), minlength=count + 1)
    solid = np.bincount(components[seeds & mask], minlength=count + 1)
    valid = (sizes >= minimum) & (solid >= 2)
    valid[0] = False
    return valid[components]


def _representative(rgb, lightness, good, chromatic):
    shades = lightness[good]
    center = np.percentile(shades, 62 if chromatic else 50)
    samples = rgb[good & (np.abs(lightness - center) <= 3.)]
    if not len(samples):
        samples = rgb[good]
    median = np.median(samples, axis=0)
    # The representative is an observed display color, never a material estimate.
    return [int(value) for value in samples[np.argmin(np.sum((samples.astype(float) - median) ** 2, axis=1))]]


def extract_colors(image):
    """Return (id mask, confidence mask, observed palette) in the original pixel grid.

    IDs are compact and image-local. Zero is transparent, uncertain or unsupported.
    Representatives are screenshot colors and report no filament or material claim.
    """
    rgba = np.asarray(image.convert('RGBA'))
    rgb = rgba[..., :3]
    alpha = rgba[..., 3]
    opaque = alpha == 255
    labels = np.zeros_like(alpha, dtype=np.int32)
    confidence = np.zeros_like(alpha, dtype=np.float32)
    foreground = int(opaque.sum())
    if foreground < 4:
        return labels, confidence, []
    lab = _oklab(rgb)
    lightness = np.clip(lab[..., 0] * 100., 0., 100.)
    relative = lab[..., 1:] / np.maximum(lab[..., :1], .12)
    chroma = np.linalg.norm(relative, axis=-1)
    hue = np.mod(np.degrees(np.arctan2(relative[..., 1], relative[..., 0])), 360.)
    usable = opaque & ~_interpolated_edge(rgb, opaque, hue, chroma)
    neutral = usable & (chroma < _NEUTRAL_CHROMA)
    colored = usable & (chroma >= _NEUTRAL_CHROMA) & (lightness >= 12.)
    gray_support = _paired_neighbors(lightness, neutral, 1.45)
    hue_support = _paired_neighbors(relative, colored, .034)
    minimum = max(6, min(70, int(np.ceil(foreground * .00016))))
    gray_hist = _histogram(lightness.astype(np.int32), neutral, gray_support, 101)
    hue_hist = _histogram(np.minimum((hue / 3.).astype(np.int32), _HUE_BINS - 1), colored, hue_support, _HUE_BINS)
    gray_modes = _merge_lightness_modes(_lightness_modes(gray_hist, minimum))
    hue_modes = _hue_modes(hue_hist, minimum)
    gray_ids, gray_conf, gray_dist = _neutral_matches(lightness, gray_modes)
    hue_ids, hue_conf, hue_dist = _chromatic_matches(hue, chroma, len(gray_modes), hue_modes)
    hue_conf = _reject_hue_ramps(hue, colored, hue_conf)
    gray_seed = (gray_support > 0) & (gray_dist <= 3.)
    gray_conf = _reject_shading_splits(lightness, neutral, gray_ids, gray_conf, gray_seed, len(gray_modes))
    candidates = np.where(neutral, gray_ids, np.where(colored, hue_ids, 0))
    strength = np.where(neutral, gray_conf, np.where(colored, hue_conf, 0.))
    seed = np.where(neutral, gray_seed, (hue_support > 0) & (hue_dist <= 7.))
    component_minimum = max(4, min(22, int(np.ceil(foreground * .00004))))
    palette = []
    for old_id in range(1, len(gray_modes) + len(hue_modes) + 1):
        selected = _stable_component((candidates == old_id) & (strength >= .22), seed, component_minimum)
        count = int(selected.sum())
        if not count:
            continue
        color_id = len(palette) + 1
        labels[selected] = color_id
        confidence[selected] = strength[selected]
        representative = selected & seed & (strength >= .5)
        if not representative.any():
            representative = selected & seed
        chromatic = old_id > len(gray_modes)
        palette.append(dict(id=color_id, rgb=_representative(rgb, lightness, representative, chromatic),
                            pixels=count, kind='chromatic' if chromatic else 'neutral'))
    return labels, confidence, palette
