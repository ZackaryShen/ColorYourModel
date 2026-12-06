use image::{imageops, GenericImageView, RgbImage};

use super::vision_shape::hsv;

const MAX_SIDE: u32 = 440;

pub(super) fn recover_recess_wall_point(
    photo: &RgbImage,
    observed: [f64; 2],
    confirmed: [f64; 2],
) -> Option<[f64; 2]> {
    let scale = f64::from(MAX_SIDE) / f64::from(photo.width().max(photo.height()));
    if !scale.is_finite() || photo.width().min(photo.height()) < 32 {
        return None;
    }
    let scaled = imageops::resize(
        photo,
        (f64::from(photo.width()) * scale).round() as u32,
        (f64::from(photo.height()) * scale).round() as u32,
        imageops::FilterType::Lanczos3,
    );
    let midpoint = std::array::from_fn(|i| (observed[i] + confirmed[i]) * 0.5);
    for (center, half_span) in [(observed, [0.21, 0.20]), (midpoint, [0.25, 0.22])] {
        if let Some(point) = find_wall(&scaled, center, half_span, observed, confirmed) {
            return Some(point);
        }
    }
    None
}

fn find_wall(
    photo: &RgbImage,
    center: [f64; 2],
    half_span: [f64; 2],
    observed: [f64; 2],
    confirmed: [f64; 2],
) -> Option<[f64; 2]> {
    let dims = [f64::from(photo.width()), f64::from(photo.height())];
    let [x0, y0] = std::array::from_fn(|i| ((center[i] - half_span[i]).max(0.0) * dims[i]) as u32);
    let [x1, y1] =
        std::array::from_fn(|i| ((center[i] + half_span[i]) * dims[i]).ceil().min(dims[i]) as u32);
    let width = (x1.checked_sub(x0)?) as usize;
    let height = (y1.checked_sub(y0)?) as usize;
    if width < 12 || height < 12 {
        return None;
    }
    let crop = imageops::crop_imm(photo, x0, y0, width as u32, height as u32);
    let colors: Vec<_> = crop.pixels().map(|(_, _, pixel)| hsv(pixel.0)).collect();
    let mut votes = [0f32; 36];
    let mut samples = 0;
    for &(h, s, v) in &colors {
        if s > 0.36 && v > 61.0 {
            votes[(h * 6.0) as usize % votes.len()] += s;
            samples += 1;
        }
    }
    if samples * 100 < colors.len() * 17 {
        return None;
    }
    let band = (0..votes.len()).max_by(|&a, &b| {
        let weight = |i| votes[(i + 35) % 36] + votes[i] + votes[(i + 1) % 36];
        weight(a).total_cmp(&weight(b))
    })?;
    let dominant = (band as f32 + 0.5) / 6.0;
    let family: Vec<_> = colors
        .iter()
        .map(|&(h, s, v)| {
            let gap = (h - dominant).abs();
            gap.min(6.0 - gap) < 0.40 && s > 0.32 && v > 71.0
        })
        .collect();
    let mut values: Vec<_> = colors
        .iter()
        .zip(&family)
        .filter_map(|(&(_, _, v), &yes)| yes.then_some(v))
        .collect();
    if values.len() < 100 {
        return None;
    }
    let quartile = values.len() * 3 / 4;
    let rim = *values.select_nth_unstable_by(quartile, f32::total_cmp).1;
    let shade = Mask {
        width,
        height,
        data: colors
            .iter()
            .zip(&family)
            .map(|(&(_, _, v), &yes)| yes && v < rim * 0.81)
            .collect(),
    };
    // Drop isolated crease pixels before merging small JPEG gaps in a continuous shadow.
    let shade = shade
        .morph(1, false)
        .morph(1, true)
        .morph(2, true)
        .morph(2, false);
    let carrier = Mask {
        width,
        height,
        data: family,
    }
    .morph(3, true)
    .morph(3, false);
    let mut best: Option<(f64, [f64; 2])> = None;
    let mut runner_up = 0.0f64;
    shade.components(|items| {
        if (items.len() as f64) < dims[0] * dims[1] * 0.0012 {
            return;
        }
        let (mut left, mut top, mut right, mut bottom) = (width, height, 0, 0);
        let mut patch = Mask::empty(width, height);
        let mut values = Vec::with_capacity(items.len());
        for &index in items {
            let x = index % width;
            let y = index / width;
            left = left.min(x);
            right = right.max(x + 1);
            top = top.min(y);
            bottom = bottom.max(y + 1);
            patch.data[index] = true;
            values.push(colors[index].2);
        }
        if left < 3
            || top < 3
            || right + 3 >= width
            || bottom + 3 >= height
            || ((right - left) as f64) < dims[0] * 0.032
            || ((bottom - top) as f64) < dims[1] * 0.025
        {
            return;
        }
        let middle = values.len() / 2;
        let median = *values.select_nth_unstable_by(middle, f32::total_cmp).1;
        let contrast = rim - median;
        if contrast < rim * 0.32 {
            return;
        }
        let ring = patch.morph(7, true);
        let mut boundary = 0;
        let mut same = 0;
        for (i, &nearby) in ring.data.iter().enumerate() {
            if nearby && !patch.data[i] {
                boundary += 1;
                same += usize::from(carrier.data[i]);
            }
        }
        if boundary == 0 || same * 5 < boundary * 4 {
            return;
        }
        let Some((pixel, radius)) = patch.interior() else {
            return;
        };
        // A shadow along a bevel or at the edge of a hole is too thin to re-anchor a wall.
        if radius < 4.0 {
            return;
        }
        let point = [
            (f64::from(x0) + (pixel % width) as f64 + 0.5) / dims[0],
            (f64::from(y0) + (pixel / width) as f64 + 0.5) / dims[1],
        ];
        let distance = |other: [f64; 2]| (point[0] - other[0]).hypot(point[1] - other[1]);
        let score = (f64::from(radius) + (items.len() as f64).ln_1p() * 0.4)
            * f64::from(contrast)
            * same as f64
            / boundary as f64
            / (0.11 + distance(observed) + distance(confirmed));
        if let Some((previous, _)) = best {
            runner_up = runner_up.max(previous.min(score));
        }
        if best.is_none_or(|(previous, _)| score > previous) {
            best = Some((score, point));
        }
    });
    let (score, point) = best?;
    (score > runner_up * 1.15).then_some(point)
}

struct Mask {
    width: usize,
    height: usize,
    data: Vec<bool>,
}

impl Mask {
    fn empty(width: usize, height: usize) -> Self {
        Self {
            width,
            height,
            data: vec![false; width * height],
        }
    }

    fn morph(&self, radius: isize, grow: bool) -> Self {
        let mut result = Self::empty(self.width, self.height);
        let neighborhood: Vec<_> = (-radius..=radius)
            .flat_map(|dy| {
                let span = ((radius * radius - dy * dy) as f64).sqrt().round() as isize;
                (-span..=span).map(move |dx| (dx, dy))
            })
            .collect();
        for (i, destination) in result.data.iter_mut().enumerate() {
            let x = (i % self.width) as isize;
            let y = (i / self.width) as isize;
            *destination = neighborhood.iter().any(|&(dx, dy)| {
                let xx = x + dx;
                let yy = y + dy;
                xx >= 0
                    && yy >= 0
                    && (xx as usize) < self.width
                    && (yy as usize) < self.height
                    && self.data[yy as usize * self.width + xx as usize] == grow
            }) == grow;
        }
        result
    }

    fn components(&self, mut visit: impl FnMut(&[usize])) {
        let mut pending = self.data.clone();
        let mut component = Vec::new();
        for seed in 0..pending.len() {
            if !pending[seed] {
                continue;
            }
            pending[seed] = false;
            component.clear();
            component.push(seed);
            let mut cursor = 0;
            while let Some(&index) = component.get(cursor) {
                cursor += 1;
                let (x, y) = (index % self.width, index / self.width);
                for row in y.saturating_sub(1)..=(y + 1).min(self.height - 1) {
                    for column in x.saturating_sub(1)..=(x + 1).min(self.width - 1) {
                        let next = row * self.width + column;
                        if pending[next] {
                            pending[next] = false;
                            component.push(next);
                        }
                    }
                }
            }
            visit(&component);
        }
    }

    fn interior(&self) -> Option<(usize, f32)> {
        let mut distances: Vec<_> = self
            .data
            .iter()
            .map(|&yes| if yes { f32::INFINITY } else { 0.0 })
            .collect();
        let w = self.width;
        // Components reaching the window edge were rejected before measuring this radius.
        for i in w + 1..distances.len() - w - 1 {
            if self.data[i] {
                distances[i] = distances[i - 1].min(distances[i - w]) + 1.0;
                distances[i] = distances[i]
                    .min(distances[i - w - 1].min(distances[i - w + 1]) + std::f32::consts::SQRT_2);
            }
        }
        for i in (w + 1..distances.len() - w - 1).rev() {
            if self.data[i] {
                distances[i] = distances[i].min(distances[i + 1].min(distances[i + w]) + 1.0);
                distances[i] = distances[i]
                    .min(distances[i + w - 1].min(distances[i + w + 1]) + std::f32::consts::SQRT_2);
            }
        }
        distances
            .into_iter()
            .enumerate()
            .max_by(|a, b| a.1.total_cmp(&b.1))
    }
}
