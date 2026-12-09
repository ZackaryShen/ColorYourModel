use image::{imageops, RgbImage};

use super::reference_assembly_pair::{hsv, match_direct_origin_mapping, DirectOriginMapping, Hsv};

const PHOTO_SIDE: u32 = 650;
// A detail-sized component needs distinct support in both the locked render and the upload.
const MIN_VISIBLE_PIXELS: usize = 40;
const MIN_LOCAL_ANCHOR_IOU: f64 = 0.82;
const MIN_WHOLE_ANCHOR_IOU: f64 = 0.87;
const MAX_ANCHOR_PROJECTION_DISAGREEMENT: f64 = 1.48;
const MAX_CHROMATIC_CANDIDATES: usize = 24;
const MAX_OWNER_COUNT: usize = 32;
const MAX_LOCK_PIXELS: usize = 1024 * 1024;

#[derive(Clone, Copy, Debug)]
pub(crate) struct BadgeWitness {
    pub owner_id: u32,
    pub origin_id: u64,
    pub point: [f64; 2],
    pub bounds: [f64; 4],
    pub rgb: [u8; 3],
    pub overlap: f64,
}

pub(crate) struct BadgeLock {
    owner_id: u32,
    target: Mask,
    anchor: Mask,
    whole: Mask,
}

impl BadgeLock {
    pub(super) fn owner_id(&self) -> u32 {
        self.owner_id
    }

    /// Use a first-visible owner raster and per-owner isolated silhouette sizes from the same camera.
    /// Owner zero marks background. Source material is supplied only for non-editable components.
    pub(crate) fn from_raster(
        size: [usize; 2],
        owners: &[u32],
        isolated: &[(u32, usize)],
        editable: &[u32],
        anchors: &[(u32, [u8; 3])],
    ) -> Option<Self> {
        if valid_pixels(size, owners.len()).is_none()
            || isolated.len() > MAX_OWNER_COUNT
            || editable.is_empty()
            || editable.len() > isolated.len()
            || anchors.len() > isolated.len()
        {
            return None;
        }
        let mut seen = std::collections::BTreeSet::new();
        let owner_set: std::collections::BTreeSet<_> = isolated.iter().map(|&(id, _)| id).collect();
        if owner_set.len() != isolated.len()
            || owner_set.contains(&0)
            || editable
                .iter()
                .any(|id| !owner_set.contains(id) || !seen.insert(*id))
            || anchors
                .iter()
                .any(|(id, _)| !owner_set.contains(id) || !seen.insert(*id))
        {
            return None;
        }
        let whole = Mask::from_pixels(size, owners.iter().map(|&id| u8::from(id != 0)));
        let whole_count = whole.area();
        let mut compact = editable.iter().filter_map(|&id| {
            let mask = Mask::from_pixels(size, owners.iter().map(|&value| u8::from(value == id)));
            let seen = mask.area();
            let isolated = isolated.iter().find(|&&(group, _)| id == group)?.1;
            (seen >= MIN_VISIBLE_PIXELS
                && seen <= isolated
                && seen * 5 >= isolated * 4
                && seen * 1000 < whole_count * 35)
                .then_some((id, mask))
        });
        let (owner_id, target) = compact.next()?;
        if compact.next().is_some() {
            return None;
        }
        let center = target.bounds()?.center();
        let mut nearby: Vec<_> = anchors
            .iter()
            .filter_map(|&(id, rgb)| {
                if luma(rgb) > 66 {
                    return None;
                }
                let mask =
                    Mask::from_pixels(size, owners.iter().map(|&value| u8::from(value == id)));
                let seen = mask.area();
                let isolated = isolated.iter().find(|&&(group, _)| id == group)?.1;
                let bounds = mask.bounds()?;
                let [w, h] = bounds.extent();
                let [x, y] = center;
                let close = (bounds.left as f64 - 0.15 * w..=bounds.right as f64 + 0.15 * w)
                    .contains(&x)
                    && (bounds.top as f64 - 0.65 * h..=bounds.bottom as f64 + 0.65 * h)
                        .contains(&y);
                (seen >= 300 && seen <= isolated && seen * 100 >= isolated * 45 && close)
                    .then_some((seen, mask))
            })
            .collect();
        nearby.sort_unstable_by_key(|(seen, _)| std::cmp::Reverse(*seen));
        if nearby
            .get(1)
            .is_some_and(|other| nearby[0].0 * 10 < other.0 * 14)
        {
            return None;
        }
        let (_, anchor) = nearby.into_iter().next()?;
        Some(Self {
            owner_id,
            target,
            anchor: anchor.filled()?,
            whole: whole.hull()?,
        })
    }

    pub(crate) fn match_photo(
        &self,
        original: &RgbImage,
        gallery: &[RgbImage],
    ) -> Option<BadgeWitness> {
        if original.width().min(original.height()) < 64 || !(1..=24).contains(&gallery.len()) {
            return None;
        }
        let photo = thumbnail(original);
        if photo.width().min(photo.height()) < 64 {
            return None;
        }
        let (region, overlap) = self.find_region(&photo)?;
        let map = match_direct_origin_mapping(&photo, gallery)?;
        let archived = thumbnail(gallery.get(map.gallery_index)?);
        if !check_local_archive(&photo, &archived, map, &region) {
            return None;
        }
        let [x, y] = region.interior()?.point;
        let bounds = region.bounds()?;
        let w = f64::from(photo.width());
        let h = f64::from(photo.height());
        let point = [
            (x as f64 + 0.5) / f64::from(photo.width()),
            (y as f64 + 0.5) / f64::from(photo.height()),
        ];
        let [sx, sy] = [
            (point[0] * f64::from(original.width())) as u32,
            (point[1] * f64::from(original.height())) as u32,
        ];
        Some(BadgeWitness {
            owner_id: self.owner_id,
            origin_id: map.origin,
            point,
            bounds: [
                bounds.left as f64 / w,
                bounds.top as f64 / h,
                bounds.right as f64 / w,
                bounds.bottom as f64 / h,
            ],
            rgb: original.get_pixel(sx, sy).0,
            overlap,
        })
    }

    fn find_region(&self, photo: &RgbImage) -> Option<(Mask, f64)> {
        let size = [photo.width() as usize, photo.height() as usize];
        let chroma: Vec<_> = photo.pixels().map(|pixel| hsv(pixel.0)).collect();
        let foreground = photo_foreground(photo, &chroma)?;
        let whole_map = Map::between(self.whole.bounds()?, foreground.bounds()?);
        if normalized_overlap(&self.whole, &foreground, false)? < MIN_WHOLE_ANCHOR_IOU {
            return None;
        }
        let local = photo_anchor(photo, &foreground, &self.anchor)?;
        let moved_whole = self.whole.warp(size, local);
        if moved_whole.overlap(&foreground) < 0.55 {
            return None;
        }
        // Each independent alignment can drift when extrapolated over a small part.
        let bounds = self.target.bounds()?;
        let a = local.apply(bounds.center());
        let b = whole_map.apply(bounds.center());
        let extent = local
            .largest_extent(bounds)
            .max(whole_map.largest_extent(bounds));
        if separation(a, b) > MAX_ANCHOR_PROJECTION_DISAGREEMENT * extent {
            return None;
        }
        let predicted = self.target.warp(size, local.average(whole_map));
        photo_region(&chroma, &foreground, &predicted)
    }
}

fn valid_pixels(size: [usize; 2], length: usize) -> Option<()> {
    (size[0].min(size[1]) >= 48
        && size[0].checked_mul(size[1])? == length
        && length <= MAX_LOCK_PIXELS)
        .then_some(())
}

pub(super) fn thumbnail(photo: &RgbImage) -> RgbImage {
    let [w, h] = [photo.width(), photo.height()];
    let max = w.max(h);
    if max <= PHOTO_SIDE {
        return photo.clone();
    }
    imageops::resize(
        photo,
        ((u64::from(w) * u64::from(PHOTO_SIDE) + u64::from(max) / 2) / u64::from(max)).max(1)
            as u32,
        ((u64::from(h) * u64::from(PHOTO_SIDE) + u64::from(max) / 2) / u64::from(max)).max(1)
            as u32,
        imageops::FilterType::Lanczos3,
    )
}

pub(super) fn luma([r, g, b]: [u8; 3]) -> u8 {
    ((299 * u32::from(r) + 587 * u32::from(g) + 114 * u32::from(b) + 500) / 1000) as u8
}

fn separation([x, y]: [f64; 2], [u, v]: [f64; 2]) -> f64 {
    (x - u).hypot(y - v)
}

#[derive(Clone, Copy, Debug)]
pub(super) struct Bounds {
    pub(super) left: usize,
    pub(super) top: usize,
    pub(super) right: usize,
    pub(super) bottom: usize,
}

impl Bounds {
    pub(super) fn extent(self) -> [f64; 2] {
        [
            (self.right - self.left) as f64,
            (self.bottom - self.top) as f64,
        ]
    }

    pub(super) fn center(self) -> [f64; 2] {
        [
            (self.left + self.right) as f64 * 0.5,
            (self.top + self.bottom) as f64 * 0.5,
        ]
    }

    pub(super) fn expanded(self, margin: usize, [w, h]: [usize; 2]) -> Self {
        Self {
            left: self.left.saturating_sub(margin),
            top: self.top.saturating_sub(margin),
            right: self.right.saturating_add(margin).min(w),
            bottom: self.bottom.saturating_add(margin).min(h),
        }
    }

    fn touches(self, outer: Self) -> bool {
        self.left <= outer.left
            || self.top <= outer.top
            || self.right >= outer.right
            || self.bottom >= outer.bottom
    }
}

#[derive(Clone, Copy)]
pub(super) struct Map {
    pub(super) scale: [f64; 2],
    pub(super) offset: [f64; 2],
}

impl Map {
    pub(super) fn between(source: Bounds, dest: Bounds) -> Self {
        let [sw, sh] = source.extent();
        let [dw, dh] = dest.extent();
        let scale = [dw / sw, dh / sh];
        let [x, y] = source.center();
        let [u, v] = dest.center();
        Self {
            scale,
            offset: [u - x * scale[0], v - y * scale[1]],
        }
    }

    fn apply(self, [x, y]: [f64; 2]) -> [f64; 2] {
        [
            self.scale[0] * x + self.offset[0],
            self.scale[1] * y + self.offset[1],
        ]
    }

    fn inverse(self) -> Self {
        Self {
            scale: self.scale.map(f64::recip),
            offset: [
                -self.offset[0] / self.scale[0],
                -self.offset[1] / self.scale[1],
            ],
        }
    }

    fn largest_extent(self, bounds: Bounds) -> f64 {
        let [w, h] = bounds.extent();
        (w * self.scale[0]).max(h * self.scale[1])
    }

    fn average(self, other: Self) -> Self {
        Self {
            scale: [0, 1].map(|i| (self.scale[i] + other.scale[i]) * 0.5),
            offset: [0, 1].map(|i| (self.offset[i] + other.offset[i]) * 0.5),
        }
    }
}

pub(super) struct Mask {
    pub(super) size: [usize; 2],
    pub(super) values: Vec<u8>,
}

pub(super) struct Interior {
    pub(super) point: [usize; 2],
    distance: Vec<u16>,
}

impl Mask {
    pub(super) fn from_pixels(size: [usize; 2], values: impl Iterator<Item = u8>) -> Self {
        Self {
            size,
            values: values.collect(),
        }
    }

    pub(super) fn points(&self) -> impl Iterator<Item = [usize; 2]> + '_ {
        self.values
            .iter()
            .enumerate()
            .filter(|&(_, &v)| v != 0)
            .map(|(i, _)| [i % self.size[0], i / self.size[0]])
    }

    pub(super) fn area(&self) -> usize {
        self.values.iter().map(|&v| usize::from(v != 0)).sum()
    }

    pub(super) fn bounds(&self) -> Option<Bounds> {
        bounds(self.points(), self.size)
    }

    pub(super) fn center(&self) -> Option<[f64; 2]> {
        let (sum, n) = self.points().fold(([0.0, 0.0], 0), |(sum, n), [x, y]| {
            ([sum[0] + x as f64 + 0.5, sum[1] + y as f64 + 0.5], n + 1)
        });
        (n > 0).then(|| sum.map(|v| v / f64::from(n)))
    }

    pub(super) fn get(&self, [x, y]: [f64; 2]) -> u8 {
        if x >= 0.0 && y >= 0.0 && x < self.size[0] as f64 && y < self.size[1] as f64 {
            self.values[y as usize * self.size[0] + x as usize]
        } else {
            0
        }
    }

    pub(super) fn warp(&self, size: [usize; 2], map: Map) -> Self {
        let inv = map.inverse();
        let xs: Vec<_> = (0..size[0])
            .map(|x| inv.apply([x as f64 + 0.5, 0.0])[0])
            .collect();
        Self::from_pixels(
            size,
            (0..size[1]).flat_map(|y| {
                let py = inv.apply([0.0, y as f64 + 0.5])[1];
                xs.iter().map(move |&px| self.get([px, py]))
            }),
        )
    }

    fn counts(&self, other: &Self) -> (usize, usize) {
        self.values
            .iter()
            .zip(&other.values)
            .fold((0, 0), |(both, either), (&a, &b)| {
                (both + usize::from(a & b), either + usize::from(a | b))
            })
    }

    fn overlap(&self, other: &Self) -> f64 {
        let (both, either) = self.counts(other);
        both as f64 / either.max(1) as f64
    }

    fn largest(&self) -> Option<Self> {
        let mut best = Vec::new();
        components(self, |indices| {
            if indices.len() > best.len() {
                best = indices.to_vec();
            }
        });
        (!best.is_empty()).then(|| mask_for(self.size, &best))
    }

    pub(super) fn filled(&self) -> Option<Self> {
        let b = self.bounds()?;
        let [w, h] = self.size;
        let mut inverted = vec![0; w * h];
        for y in b.top..b.bottom {
            for x in b.left..b.right {
                let i = y * w + x;
                inverted[i] = u8::from(self.values[i] == 0);
            }
        }
        let mut fill = self.values.clone();
        components(
            &Self {
                size: self.size,
                values: inverted,
            },
            |component| {
                if component.iter().all(|&i| {
                    let x = i % w;
                    let y = i / w;
                    x > b.left && y > b.top && x + 1 < b.right && y + 1 < b.bottom
                }) {
                    for &i in component {
                        fill[i] = 1;
                    }
                }
            },
        );
        Some(Self {
            size: self.size,
            values: fill,
        })
    }

    fn hull(&self) -> Option<Self> {
        let [w, h] = self.size;
        let mut edges = Vec::with_capacity(2 * h);
        for (y, row) in self.values.chunks_exact(w).enumerate() {
            if let Some(left) = row.iter().position(|&v| v != 0) {
                let right = row.iter().rposition(|&v| v != 0)?;
                edges.push([left as i32, y as i32]);
                edges.push([right as i32, y as i32]);
            }
        }
        edges.sort_unstable();
        edges.dedup();
        if edges.len() < 3 {
            return None;
        }
        let mut outline = hull_chain(edges.iter().copied());
        outline.pop();
        let mut other = hull_chain(edges.into_iter().rev());
        other.pop();
        outline.extend(other);
        let mut values = vec![0; w * h];
        for y in 0..h {
            let py = y as f64;
            let mut ends = outline
                .iter()
                .zip(outline.iter().cycle().skip(1))
                .filter_map(|(a, b)| {
                    let [x0, y0] = a.map(f64::from);
                    let [x1, y1] = b.map(f64::from);
                    (py >= y0.min(y1) && py < y0.max(y1))
                        .then(|| x0 + (py - y0) * (x1 - x0) / (y1 - y0))
                });
            if let (Some(a), Some(b)) = (ends.next(), ends.next()) {
                let l = a.min(b).floor() as usize;
                let r = a.max(b).ceil() as usize;
                values[y * w + l..=(y * w + r).min((y + 1) * w - 1)].fill(1);
            }
        }
        Some(Self {
            size: self.size,
            values,
        })
    }

    pub(super) fn interior(&self) -> Option<Interior> {
        let [w, h] = self.size;
        let mut distance: Vec<_> = self
            .values
            .iter()
            .enumerate()
            .map(|(i, &value)| {
                if value == 0 || i % w == 0 || (i + 1) % w == 0 || i < w || i + w >= w * h {
                    0
                } else {
                    u16::MAX / 2
                }
            })
            .collect();
        for y in 1..h - 1 {
            for x in 1..w - 1 {
                let i = y * w + x;
                distance[i] = distance[i].min(distance[i - 1].min(distance[i - w]) + 1);
            }
        }
        for y in (1..h - 1).rev() {
            for x in (1..w - 1).rev() {
                let i = y * w + x;
                distance[i] = distance[i].min(distance[i + 1].min(distance[i + w]) + 1);
            }
        }
        let center = self.center()?;
        let (i, _) = distance
            .iter()
            .enumerate()
            .filter(|&(_, &d)| d >= 2)
            .max_by(|(ia, a), (ib, b)| {
                a.cmp(b).then_with(|| {
                    let da = separation([(*ia % w) as f64 + 0.5, (*ia / w) as f64 + 0.5], center);
                    let db = separation([(*ib % w) as f64 + 0.5, (*ib / w) as f64 + 0.5], center);
                    db.total_cmp(&da)
                })
            })?;
        Some(Interior {
            point: [i % w, i / w],
            distance,
        })
    }
}

fn bounds(points: impl Iterator<Item = [usize; 2]>, [w, h]: [usize; 2]) -> Option<Bounds> {
    let area = points.fold(
        Bounds {
            left: w,
            top: h,
            right: 0,
            bottom: 0,
        },
        |b, [x, y]| Bounds {
            left: b.left.min(x),
            top: b.top.min(y),
            right: b.right.max(x + 1),
            bottom: b.bottom.max(y + 1),
        },
    );
    (area.left < area.right && area.top < area.bottom).then_some(area)
}

fn hull_chain(points: impl Iterator<Item = [i32; 2]>) -> Vec<[i32; 2]> {
    let mut chain = Vec::<[i32; 2]>::new();
    for p in points {
        while chain.len() >= 2 {
            let [a, b] = [chain[chain.len() - 2], chain[chain.len() - 1]];
            if (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]) > 0 {
                break;
            }
            chain.pop();
        }
        chain.push(p);
    }
    chain
}

pub(super) fn mask_for(size: [usize; 2], indices: &[usize]) -> Mask {
    let mut values = vec![0; size[0] * size[1]];
    for &i in indices {
        values[i] = 1;
    }
    Mask { size, values }
}

pub(super) fn components(mask: &Mask, mut visit: impl FnMut(&[usize])) {
    let [w, h] = mask.size;
    let mut pending = mask.values.clone();
    let mut queue = Vec::new();
    for seed in 0..pending.len() {
        if pending[seed] == 0 {
            continue;
        }
        pending[seed] = 0;
        queue.clear();
        queue.push(seed);
        let mut head = 0;
        while head < queue.len() {
            let i = queue[head];
            head += 1;
            let [x, y] = [i % w, i / w];
            for py in y.saturating_sub(1)..=(y + 1).min(h - 1) {
                for px in x.saturating_sub(1)..=(x + 1).min(w - 1) {
                    let j = py * w + px;
                    if pending[j] != 0 {
                        pending[j] = 0;
                        queue.push(j);
                    }
                }
            }
        }
        visit(&queue);
    }
}

pub(super) fn morphology(mask: &Mask, radius: usize, grow: bool) -> Mask {
    let [w, h] = mask.size;
    let axis = |src: &[u8], length, lines, stride, step| {
        let mut dst = vec![0; w * h];
        for line in 0..lines {
            let offset = line * stride;
            let mut begin = 0;
            let mut end = (radius + 1).min(length);
            let mut sum: usize = (begin..end)
                .map(|i| usize::from(src[offset + i * step]))
                .sum();
            for i in 0..length {
                dst[offset + i * step] = u8::from(if grow { sum > 0 } else { sum == end - begin });
                let next_begin = (i + 1).saturating_sub(radius);
                let next_end = (i + radius + 2).min(length);
                if next_begin > begin {
                    sum -= usize::from(src[offset + begin * step]);
                }
                if next_end > end {
                    sum += usize::from(src[offset + end * step]);
                }
                begin = next_begin;
                end = next_end;
            }
        }
        dst
    };
    let horizontal = axis(&mask.values, w, h, w, 1);
    Mask {
        size: mask.size,
        values: axis(&horizontal, h, w, 1, w),
    }
}

pub(super) fn normalized_overlap(a: &Mask, b: &Mask, keep_aspect: bool) -> Option<f64> {
    let n = 96;
    let regular = Bounds {
        left: 2,
        top: 2,
        right: n - 2,
        bottom: n - 2,
    };
    let standard = |m: &Mask, source: Bounds| {
        let [w, h] = source.extent();
        let k = (n - 4) as f64 / w.max(h);
        let [rw, rh] = [
            (w * k).round().max(1.0) as usize,
            (h * k).round().max(1.0) as usize,
        ];
        let [l, t] = [(n - rw) / 2, (n - rh) / 2];
        let dest = if keep_aspect {
            Bounds {
                left: l,
                top: t,
                right: l + rw,
                bottom: t + rh,
            }
        } else {
            regular
        };
        m.warp([n, n], Map::between(source, dest))
    };
    Some(standard(a, a.bounds()?).overlap(&standard(b, b.bounds()?)))
}

pub(super) fn photo_foreground(photo: &RgbImage, chroma: &[Hsv]) -> Option<Mask> {
    let [w, h] = [photo.width() as usize, photo.height() as usize];
    let side = (w / 25).max(4);
    let bg = |left: bool| -> Vec<[f64; 3]> {
        let begin = if left { side / 2 } else { w - side - side / 2 };
        let medians: Vec<_> = (0..h)
            .map(|y| {
                [0, 1, 2].map(|c| {
                    let mut line: Vec<_> = (begin..begin + side)
                        .map(|x| photo.get_pixel(x as u32, y as u32).0[c])
                        .collect();
                    f64::from(*line.select_nth_unstable(side / 2).1)
                })
            })
            .collect();
        (0..h)
            .map(|y| {
                let rows = &medians[y.saturating_sub(6)..=(y + 6).min(h - 1)];
                [0, 1, 2].map(|c| rows.iter().map(|row| row[c]).sum::<f64>() / rows.len() as f64)
            })
            .collect()
    };
    let left = bg(true);
    let right = bg(false);
    let raw = Mask::from_pixels(
        [w, h],
        photo.pixels().enumerate().map(|(i, pix)| {
            let x = i % w;
            let y = i / w;
            let t = x as f64 / (w - 1) as f64;
            let delta: f64 = (0..3)
                .map(|c| (f64::from(pix[c]) - left[y][c] * (1.0 - t) - right[y][c] * t).powi(2))
                .sum();
            u8::from(
                x > side / 2
                    && x + side / 2 + 1 < w
                    && y > 3
                    && y + 4 < h
                    && (delta > 32.0_f64.powi(2) || chroma[i].s >= 60 && chroma[i].v >= 64),
            )
        }),
    );
    let radius = (w.min(h) / 130).max(2);
    let closed = morphology(&morphology(&raw, radius, true), radius, false);
    let fg = closed.largest()?.hull()?;
    let area = fg.area();
    let [a, b] = fg.bounds()?.extent();
    (area * 100 >= w * h * 10
        && area * 100 <= w * h * 75
        && a > w as f64 * 0.36
        && b > h as f64 * 0.3)
        .then_some(fg)
}

fn photo_anchor(photo: &RgbImage, foreground: &Mask, model: &Mask) -> Option<Map> {
    let [w, h] = foreground.size;
    let total = foreground.area();
    let lum: Vec<_> = photo.pixels().map(|p| luma(p.0)).collect();
    let rem = Bounds {
        left: 4,
        top: 4,
        right: w - 4,
        bottom: h - 4,
    };
    let model_bounds = model.bounds()?;
    let [aw, ah] = model_bounds.extent();
    let mut best = None::<(f64, Map)>;
    for threshold in [40, 54, 66, 79, 92, 105] {
        let raw = Mask::from_pixels(
            [w, h],
            lum.iter()
                .zip(&foreground.values)
                .map(|(&val, &subject)| u8::from(subject != 0 && val < threshold)),
        );
        let base = morphology(&morphology(&raw, 2, true), 2, false);
        components(&base, |indices| {
            if indices.len() * 100 < 5 * total || indices.len() * 100 > 55 * total {
                return;
            }
            let Some(blob) = mask_for([w, h], indices).filled() else {
                return;
            };
            let Some(b) = blob.bounds() else { return };
            let [bw, bh] = b.extent();
            if b.touches(rem)
                || !(0.55..=1.55).contains(&(bw * ah / (bh * aw)))
                || indices.len() * 100 < 59 * blob.area()
            {
                return;
            }
            let Some(score) = normalized_overlap(model, &blob, false) else {
                return;
            };
            if score >= MIN_LOCAL_ANCHOR_IOU && best.is_none_or(|(value, _)| score > value) {
                best = Some((score, Map::between(model_bounds, b)));
            }
        });
    }
    best.map(|(_, map)| map)
}

fn photo_region(chroma: &[Hsv], foreground: &Mask, predicted: &Mask) -> Option<(Mask, f64)> {
    let [w, h] = foreground.size;
    let b = predicted.bounds()?;
    let count = predicted.area();
    let center = predicted.center()?;
    let [a, c] = b.extent();
    let length = a.max(c);
    let unobstructed = Bounds {
        left: 0,
        top: 0,
        right: w,
        bottom: h,
    };
    if count < 30
        || b.expanded((length * 0.78).ceil() as usize, [w, h])
            .touches(unobstructed)
    {
        return None;
    }
    let crop = b.expanded((length * 3.0).ceil() as usize, [w, h]);
    let [cw, ch] = [crop.right - crop.left, crop.bottom - crop.top];
    let data: Vec<_> = (crop.top..crop.bottom)
        .flat_map(|y| (crop.left..crop.right).map(move |x| y * w + x))
        .collect();
    let mut possible = Vec::new();
    for hue in (0i16..180).step_by(9) {
        let raw = Mask::from_pixels(
            [cw, ch],
            data.iter().map(|&i| {
                let val = chroma[i];
                let delta = (i16::from(val.h) - hue + 90).rem_euclid(180) - 90;
                u8::from(
                    delta.abs() <= 11 && val.s >= 72 && val.v >= 33 && foreground.values[i] != 0,
                )
            }),
        );
        let clean = morphology(&morphology(&raw, 1, false), 1, true);
        components(&clean, |source| {
            if source.len() * 100 < 42 * count || source.len() * 100 > 305 * count {
                return;
            }
            let Some(bounds) = bounds(source.iter().map(|i| [i % cw, i / cw]), [cw, ch]) else {
                return;
            };
            if bounds.touches(Bounds {
                left: 0,
                top: 0,
                right: cw,
                bottom: ch,
            }) {
                return;
            }
            let ids: Vec<_> = source.iter().map(|&i| data[i]).collect();
            let component = mask_for([w, h], &ids);
            let Some(local) = component.center() else {
                return;
            };
            let distance = separation(local, center) / length;
            if distance > 0.7 {
                return;
            }
            let Some(shape) = normalized_overlap(&component, predicted, true) else {
                return;
            };
            let overlap = component.overlap(predicted);
            if shape >= 0.78 && overlap >= 0.23 {
                possible.push((0.62 * shape + 0.38 * (1.0 - distance), overlap, ids));
            }
        });
        if possible.len() > MAX_CHROMATIC_CANDIDATES {
            return None;
        }
    }
    possible.sort_by(|a, b| b.0.total_cmp(&a.0));
    let (_, overlap, indices) = possible.first()?;
    let selected = mask_for([w, h], indices);
    if possible[1..].iter().any(|(_, _, other)| {
        let common = other.iter().filter(|&&i| selected.values[i] != 0).count();
        common * 100 < 80 * indices.len().min(other.len())
    }) {
        return None;
    }
    Some((selected, *overlap))
}

fn bilinear(image: &RgbImage, [x, y]: [f64; 2]) -> Option<[f64; 3]> {
    if x < 0.0 || y < 0.0 || x >= f64::from(image.width() - 1) || y >= f64::from(image.height() - 1)
    {
        return None;
    }
    let [u, v] = [x as u32, y as u32];
    let [dx, dy] = [x - f64::from(u), y - f64::from(v)];
    let a = image.get_pixel(u, v).0.map(f64::from);
    let b = image.get_pixel(u + 1, v).0.map(f64::from);
    let c = image.get_pixel(u, v + 1).0.map(f64::from);
    let d = image.get_pixel(u + 1, v + 1).0.map(f64::from);
    Some([0, 1, 2].map(|i| {
        (a[i] * (1.0 - dx) + b[i] * dx) * (1.0 - dy) + (c[i] * (1.0 - dx) + d[i] * dx) * dy
    }))
}

fn rgb_distance(a: [f64; 3], b: [f64; 3]) -> f64 {
    (0..3).map(|i| (a[i] - b[i]).powi(2)).sum::<f64>().sqrt()
}

fn check_local_archive(
    photo: &RgbImage,
    archive: &RgbImage,
    map: DirectOriginMapping,
    region: &Mask,
) -> bool {
    check_archive_region(photo, archive, map, region, 22.0)
}

/// Authenticate the projected region and its evidence point in the uploaded photo.
pub(super) fn check_archive_region_at_pin(
    photo: &RgbImage,
    gallery: &[RgbImage],
    mask_size: [usize; 2],
    mask: &[u8],
    pin: [f64; 2],
) -> bool {
    if valid_pixels(mask_size, mask.len()).is_none()
        || !pin.iter().all(|value| (0.0..1.0).contains(value))
        || photo.width().min(photo.height()) < 48
    {
        return false;
    }
    let [mw, mh] = mask_size;
    let left = mw as f64 * f64::from(photo.height());
    let right = mh as f64 * f64::from(photo.width());
    if (left - right).abs() > left.max(right) * 0.01 {
        return false;
    }

    let photo = thumbnail(photo);
    let Some(map) = match_direct_origin_mapping(&photo, gallery) else {
        return false;
    };
    let archive = thumbnail(&gallery[map.gallery_index]);
    let Some(raw_mask) = image::GrayImage::from_raw(mw as u32, mh as u32, mask.to_vec()) else {
        return false;
    };
    let resized = imageops::resize(
        &raw_mask,
        photo.width(),
        photo.height(),
        imageops::FilterType::Nearest,
    );
    let region = Mask::from_pixels(
        [photo.width() as usize, photo.height() as usize],
        resized.pixels().map(|pixel| u8::from(pixel.0[0] != 0)),
    );
    compare_archive_region(&photo, &archive, map, &region, 18.0, Some(pin))
}

pub(super) fn check_archive_region(
    photo: &RgbImage,
    archive: &RgbImage,
    map: DirectOriginMapping,
    region: &Mask,
    maximum_context_error: f64,
) -> bool {
    compare_archive_region(photo, archive, map, region, maximum_context_error, None)
}

pub(super) fn check_archive_local_pin(
    photo: &RgbImage,
    archive: &RgbImage,
    map: DirectOriginMapping,
    region: &Mask,
    pin: [f64; 2],
) -> bool {
    let [width, height] = region.size;
    if width < 3 || height < 3 || !pin.iter().all(|value| (0.0..=1.0).contains(value)) {
        return false;
    }
    let radius = width.min(height) as f64 * 0.04;
    let x = pin[0] * (width - 1) as f64;
    let y = pin[1] * (height - 1) as f64;
    // Compare a local patch around the pin. A wider pale region can include the backdrop.
    let local = Mask::from_pixels(
        region.size,
        region.values.iter().enumerate().map(|(i, &hit)| {
            let dx = (i % width) as f64 - x;
            let dy = (i / width) as f64 - y;
            u8::from(hit != 0 && dx * dx + dy * dy <= radius * radius)
        }),
    );
    compare_archive_region(photo, archive, map, &local, 18.0, Some(pin))
}

fn compare_archive_region(
    photo: &RgbImage,
    archive: &RgbImage,
    map: DirectOriginMapping,
    region: &Mask,
    maximum_context_error: f64,
    pin: Option<[f64; 2]>,
) -> bool {
    if archive.width().min(archive.height()) < 2 || photo.width().min(photo.height()) < 3 {
        return false;
    }
    let current = imageops::blur(photo, 0.8);
    let source = imageops::blur(archive, 0.8);
    let [w, h] = region.size;
    let Some(b) = region.bounds() else {
        return false;
    };
    let [rw, rh] = b.extent();
    let reconcile = b.expanded((rw.max(rh) * 1.7) as usize, [w, h]);
    let blocked = b.expanded(4, [w, h]);
    // Refine on surrounding structure. The candidate's colors cannot steer its own alignment.
    let mut features = Vec::new();
    for y in (reconcile.top.max(2)..reconcile.bottom.min(h - 2)).step_by(3) {
        for x in (reconcile.left.max(2)..reconcile.right.min(w - 2)).step_by(3) {
            if (blocked.left..blocked.right).contains(&x)
                && (blocked.top..blocked.bottom).contains(&y)
            {
                continue;
            }
            let read = |x: usize, y: usize| current.get_pixel(x as u32, y as u32).0;
            let dx = luma(read(x + 1, y)).abs_diff(luma(read(x - 1, y)));
            let dy = luma(read(x, y + 1)).abs_diff(luma(read(x, y - 1)));
            if dx.max(dy) >= 10 {
                features.push(([x as f64, y as f64], read(x, y).map(f64::from)));
            }
        }
    }
    if features.len() < 28 {
        return false;
    }
    let scale = archive.width().max(archive.height()) as f64;
    let lens = w.max(h) as f64;
    let a_center = [
        f64::from(archive.width() - 1) * 0.5,
        f64::from(archive.height() - 1) * 0.5,
    ];
    let p_center = [(w - 1) as f64 * 0.5, (h - 1) as f64 * 0.5];
    let mapped = |[x, y]: [f64; 2], [dx, dy]: [f64; 2]| {
        [
            (((x + dx - p_center[0]) / lens - map.offset[0]) / map.scale) * scale + a_center[0],
            (((y + dy - p_center[1]) / lens - map.offset[1]) / map.scale) * scale + a_center[1],
        ]
    };
    let average = |delta: [f64; 2]| {
        let sum: f64 = features
            .iter()
            .map(|&(pos, rgb)| {
                bilinear(&source, mapped(pos, delta))
                    .map_or(90.0, |q| rgb_distance(rgb, q).min(90.0))
            })
            .sum();
        sum / features.len() as f64
    };
    let mut best = (f64::INFINITY, [0.0; 2]);
    let range = (lens * 0.013).ceil() as i32;
    for y in (-range..=range).step_by(2) {
        for x in (-range..=range).step_by(2) {
            let delta = [f64::from(x), f64::from(y)];
            let error = average(delta);
            if error < best.0 {
                best = (error, delta);
            }
        }
    }
    let center = best.1;
    for y in -3..=3 {
        for x in -3..=3 {
            let delta = [
                center[0] + f64::from(x) * 0.5,
                center[1] + f64::from(y) * 0.5,
            ];
            let error = average(delta);
            if error < best.0 {
                best = (error, delta);
            }
        }
    }
    if best.0 > maximum_context_error {
        return false;
    }
    let Some(core) = region.interior() else {
        return false;
    };
    let cp = core.point;
    let floor = (f64::from(core.distance[cp[1] * w + cp[0]]) * 0.15)
        .ceil()
        .max(2.0) as u16;
    let error_at = |[x, y]: [usize; 2]| {
        let sample = bilinear(&source, mapped([x as f64, y as f64], best.1))?;
        Some(rgb_distance(
            current.get_pixel(x as u32, y as u32).0.map(f64::from),
            sample,
        ))
    };
    if let Some([u, v]) = pin {
        let x = (u * (w - 1) as f64).round() as usize;
        let y = (v * (h - 1) as f64).round() as usize;
        // Four pixels at the maximum thumbnail scale check the evidence point locally.
        let radius = ((w.min(h) as f64 * 0.006).round() as usize).max(2);
        let clearance = floor.max((2 * radius + 1) as u16);
        if core.distance[y * w + x] < clearance {
            return false;
        }
        let pixels = (y - radius..=y + radius)
            .flat_map(|row| (x - radius..=x + radius).map(move |column| [column, row]));
        let Some(mut patch_errors): Option<Vec<_>> = pixels.map(error_at).collect() else {
            return false;
        };
        patch_errors.sort_unstable_by(f64::total_cmp);
        // Ignore isolated re-encoding noise without forgiving a coherent overlay at the pin.
        if patch_errors[patch_errors.len() / 2] > 16.0
            || patch_errors[(patch_errors.len() - 1) * 4 / 5] > 24.0
        {
            return false;
        }
    }
    let errors: Option<Vec<_>> = region
        .points()
        .filter(|&[x, y]| core.distance[y * w + x] >= floor)
        .map(error_at)
        .collect();
    let Some(mut errors) = errors else {
        return false;
    };
    if errors.len() < 24 {
        return false;
    }
    errors.sort_unstable_by(f64::total_cmp);
    // Re-encodes differ slightly in RGB. The interior must stay close even at the 90th percentile.
    errors[errors.len() / 2] <= 16.0 && errors[(errors.len() - 1) * 9 / 10] <= 32.0
}
#[cfg(test)]
mod tests {
    use super::*;
    use std::path::{Path, PathBuf};

    #[test]
    fn cavity_archive_rejects_a_small_overlay_on_an_otherwise_matching_region() {
        let size = [420, 340];
        let original = RgbImage::from_fn(size[0] as u32, size[1] as u32, |x, y| {
            let v = ((53 * (x / 15) + 113 * (y / 17) + 11 * (x / 15) * (y / 17)) % 192) as u8;
            image::Rgb([v, v / 2 + 60, 210 - v / 2])
        });
        let mask: Vec<_> = (0..size[0] * size[1])
            .map(|i| {
                let (x, y) = (i % size[0], i / size[0]);
                u8::from((115..280).contains(&x) && (92..214).contains(&y))
            })
            .collect();
        let pin = [0.48, 0.46];
        let gallery = [original.clone()];
        assert!(check_archive_region_at_pin(
            &original, &gallery, size, &mask, pin
        ));

        let mut covered = original;
        let center = [
            (pin[0] * size[0] as f64) as u32,
            (pin[1] * size[1] as f64) as u32,
        ];
        for y in center[1] - 4..=center[1] + 4 {
            for x in center[0] - 4..=center[0] + 4 {
                covered.put_pixel(x, y, image::Rgb([245, 232, 12]));
            }
        }
        assert!(!check_archive_region_at_pin(
            &covered, &gallery, size, &mask, pin
        ));
    }

    #[test]
    #[ignore = "requires the external Exaid cavity photo fixtures"]
    fn real_cavity_archive_pin_accepts_original_and_rejects_overlays() {
        use crate::threemf::assembly_hints::{model_gallery, GalleryResolution};

        let folder = PathBuf::from(std::env::var_os("CYM_CAVITY_REAR_FIXTURES").unwrap());
        let wire = |path| -> serde_json::Value {
            serde_json::from_slice(&std::fs::read(folder.join(path)).unwrap()).unwrap()
        };
        let original = wire("native/wire.json");
        let pins = wire("pin-occlusion/wire.json");
        let project = Path::new(original["archive"].as_str().unwrap());
        let gallery = model_gallery(project, GalleryResolution::LocalRelief).unwrap();
        let mut tested = 0;
        for case in original["cases"]
            .as_array()
            .unwrap()
            .iter()
            .chain(pins["cases"].as_array().unwrap().iter().skip(1))
        {
            let name = case["case"].as_str().unwrap();
            if matches!(
                name,
                "photo2-bright" | "photo2-dark" | "camera-rear-control" | "photo1-raw"
            ) {
                continue;
            }
            let photo = image::open(case["photo"].as_str().unwrap())
                .unwrap()
                .into_rgb8();
            let mask = image::open(case["regionMask"].as_str().unwrap())
                .unwrap()
                .into_luma8();
            let size = [mask.width() as usize, mask.height() as usize];
            let expected = matches!(
                name,
                "photo2-raw" | "photo2-browser" | "photo2-low" | "photo2-blur"
            );
            let passed = check_archive_region_at_pin(
                &photo,
                &gallery,
                size,
                mask.as_raw(),
                [0.48572, 0.35096],
            );
            eprintln!("{name} accepted={passed}");
            assert_eq!(passed, expected, "{name}");
            tested += 1;
        }
        assert_eq!(tested, 16);
    }

    fn photo(path: &Path, name: &str) -> RgbImage {
        image::open(path.join(format!("photo-{name}.png")))
            .unwrap()
            .into_rgb8()
    }

    fn capture_lock(path: &Path, name: &str, counts: [usize; 6]) -> Option<BadgeLock> {
        let raster = std::fs::read(path.join(format!("{name}-owners.u32"))).unwrap();
        let owners: Vec<_> = raster
            .chunks_exact(4)
            .map(|data| u32::from_le_bytes(data.try_into().unwrap()))
            .collect();
        let isolated: Vec<_> = [6, 16, 18, 20, 2, 8].into_iter().zip(counts).collect();
        BadgeLock::from_raster(
            [573, 573],
            &owners,
            &isolated,
            &[6, 18, 20],
            &[(16, [0, 0, 0]), (8, [254, 198, 0]), (2, [255, 255, 255])],
        )
    }

    #[test]
    #[ignore = "requires the external real-source assembly fixture"]
    fn real_locked_assembly_badge_and_counterexamples() {
        let path = PathBuf::from(std::env::var_os("CYM_BADGE_FIXTURES").unwrap());
        let gallery: Vec<_> = (0..4)
            .map(|i| {
                image::open(path.join(format!("author-{i}.png")))
                    .unwrap()
                    .into_rgb8()
            })
            .collect();
        let scene = capture_lock(&path, "front", [153, 9954, 2050, 1952, 42758, 14243]).expect(
            "the real front lock exposes one compact editable part and a dark adjacent anchor",
        );
        assert!(capture_lock(&path, "rear", [154, 9806, 2075, 1974, 44517, 13317]).is_none());
        assert!(capture_lock(&path, "right", [136, 7366, 2821, 2727, 49167, 15041]).is_none());
        let side_lock = capture_lock(&path, "left", [147, 8069, 2796, 2729, 51312, 16699])
            .expect("oblique lock still exposes the badge plus a non-target anchor");
        for name in ["oblique", "same-oblique-origin", "front"] {
            assert!(
                side_lock
                    .match_photo(&photo(&path, name), &gallery)
                    .is_none(),
                "oblique lock gives insufficient local pose evidence for {name}"
            );
        }
        let positive = photo(&path, "front");
        let start = std::time::Instant::now();
        let witness = scene
            .match_photo(&positive, &gallery)
            .expect("original positive");
        let truth = image::open(path.join("score-mask.png"))
            .unwrap()
            .into_luma8();
        let [x, y] = witness.point;
        eprintln!("original {witness:?} in {:?}", start.elapsed());
        assert_eq!(
            witness.rgb,
            positive[(
                (x * f64::from(positive.width())) as u32,
                (y * f64::from(positive.height())) as u32
            )]
                .0
        );
        assert!(x > 0.0 && x < 1.0 && y > 0.0 && y < 1.0);
        assert_ne!(
            truth[(
                (x * f64::from(truth.width())) as u32,
                (y * f64::from(truth.height())) as u32
            )]
                .0[0],
            0
        );
        assert_eq!(witness.owner_id, 6);
        assert!(witness.overlap >= 0.22);
        let (region, _) = scene
            .find_region(&thumbnail(&positive))
            .expect("the shape proof is replayable");
        let scored = Mask::from_pixels(
            region.size,
            truth.pixels().map(|pixel| u8::from(pixel.0[0] != 0)),
        );
        let iou = region.overlap(&scored);
        eprintln!("independent photo mask overlap {iou:.4}");
        assert!(iou >= 0.85);
        for name in ["recrop", "recrop-2"] {
            let start = std::time::Instant::now();
            let value = scene
                .match_photo(&photo(&path, name), &gallery)
                .unwrap_or_else(|| panic!("expected {name}"));
            eprintln!("{name} {value:?} in {:?}", start.elapsed());
            assert_eq!(
                (value.owner_id, value.origin_id),
                (witness.owner_id, witness.origin_id)
            );
        }
        let repainted = thumbnail(&photo(&path, "repainted"));
        let (same_site, _) = scene
            .find_region(&repainted)
            .expect("same geometric position and shape");
        let original_origin = match_direct_origin_mapping(&repainted, &gallery)
            .expect("the global fingerprint still accepts a local edit");
        assert_eq!(original_origin.origin, witness.origin_id);
        assert!(!check_local_archive(
            &repainted,
            &thumbnail(&gallery[original_origin.gallery_index]),
            original_origin,
            &same_site
        ));
        for name in [
            "badge-only",
            "visor-only",
            "same-hue-rail",
            "rail-only",
            "rear",
            "covered",
            "removed",
            "repainted",
            "shifted",
            "mirror",
            "unrelated",
            "oblique",
            "same-oblique-origin",
        ] {
            assert!(
                scene.match_photo(&photo(&path, name), &gallery).is_none(),
                "unexpected proposal on {name}"
            );
        }
    }
}
