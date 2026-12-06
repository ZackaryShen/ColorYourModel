use image::{imageops, RgbImage};
use std::collections::VecDeque;

const GRID: usize = 48;
const MAX_SIDE: u32 = 384;

struct Mask {
    width: usize,
    height: usize,
    pixels: Vec<bool>,
}

impl Mask {
    fn new(width: u32, height: u32, mut inside: impl FnMut(u32, u32) -> bool) -> Self {
        let mut pixels = Vec::with_capacity(width as usize * height as usize);
        for y in 0..height {
            for x in 0..width {
                pixels.push(inside(x, y));
            }
        }
        Self {
            width: width as usize,
            height: height as usize,
            pixels,
        }
    }

    fn flood(&self, starts: impl IntoIterator<Item = usize>, value: bool) -> Vec<bool> {
        let mut seen = vec![false; self.pixels.len()];
        let mut open = VecDeque::new();
        let mut offer = |id: usize, open: &mut VecDeque<usize>| {
            if self.pixels[id] == value && !seen[id] {
                seen[id] = true;
                open.push_back(id);
            }
        };
        for id in starts {
            offer(id, &mut open);
        }
        while let Some(id) = open.pop_front() {
            let (x, y) = (id % self.width, id / self.width);
            if x > 0 {
                offer(id - 1, &mut open);
            }
            if x + 1 < self.width {
                offer(id + 1, &mut open);
            }
            if y > 0 {
                offer(id - self.width, &mut open);
            }
            if y + 1 < self.height {
                offer(id + self.width, &mut open);
            }
        }
        seen
    }

    fn outline(&self) -> Option<Outline> {
        let edge = (0..self.pixels.len()).filter(|&id| {
            let (x, y) = (id % self.width, id / self.width);
            x == 0 || x + 1 == self.width || y == 0 || y + 1 == self.height
        });
        let outside = self.flood(edge, false);
        let xy = outside.iter().enumerate().filter_map(|(id, &out)| {
            (!out).then_some([(id % self.width) as f32, (id / self.width) as f32])
        });
        let points: Vec<_> = xy.collect();
        if points.len() < 64 {
            return None;
        }
        let size = points.len() as f32;
        let [mut sx, mut sy, mut sxx, mut syy, mut sxy] = [0.0_f32; 5];
        for &[x, y] in &points {
            sx += x;
            sy += y;
            sxx += x * x;
            syy += y * y;
            sxy += x * y;
        }
        let (mx, my) = (sx / size, sy / size);
        let variance = sxx / size - mx * mx - (syy / size - my * my);
        let angle = (2.0 * (sxy / size - mx * my)).atan2(variance) * 0.5;
        let (sin, cos) = angle.sin_cos();
        let (mut left, mut top, mut right, mut bottom) = (
            f32::INFINITY,
            f32::INFINITY,
            f32::NEG_INFINITY,
            f32::NEG_INFINITY,
        );
        for [x, y] in points {
            let (x, y) = (x - mx, y - my);
            let (a, b) = (cos * x + sin * y, -sin * x + cos * y);
            left = left.min(a);
            right = right.max(a);
            top = top.min(b);
            bottom = bottom.max(b);
        }
        if (right - left).min(bottom - top) < 5.0 {
            return None;
        }
        let mut cells = Vec::with_capacity(GRID * GRID);
        for row in 0..GRID {
            let b = top + (row as f32 + 0.5) * (bottom - top) / GRID as f32;
            for col in 0..GRID {
                let a = left + (col as f32 + 0.5) * (right - left) / GRID as f32;
                let x = (mx + cos * a - sin * b).round() as isize;
                let y = (my + sin * a + cos * b).round() as isize;
                cells.push(
                    x >= 0
                        && y >= 0
                        && (x as usize) < self.width
                        && (y as usize) < self.height
                        && !outside[y as usize * self.width + x as usize],
                );
            }
        }
        Some(Outline(cells))
    }

    fn nearby_interior(
        &self,
        (sx, sy): (usize, usize),
        preferred: impl Fn(usize, usize) -> bool,
    ) -> Option<(usize, usize)> {
        // Keep the landmark local and prefer pixels that show the material outside a shadow.
        let margin = (self.width.min(self.height) / 70).clamp(2, 5);
        let reach = margin * 4;
        let distance = |x: usize, y: usize| x.abs_diff(sx).pow(2) + y.abs_diff(sy).pow(2);
        let rows = margin.max(sy.saturating_sub(reach))
            ..=sy
                .saturating_add(reach)
                .min(self.height.saturating_sub(margin + 1));
        let cols = margin.max(sx.saturating_sub(reach))
            ..=sx
                .saturating_add(reach)
                .min(self.width.saturating_sub(margin + 1));
        let interior = |x: usize, y: usize| {
            (y - margin..=y + margin).all(|row| {
                let start = row * self.width + x - margin;
                self.pixels[start..=start + margin * 2]
                    .iter()
                    .all(|&inside| inside)
            })
        };
        if cols.contains(&sx) && rows.contains(&sy) && interior(sx, sy) && preferred(sx, sy) {
            return Some((sx, sy));
        }
        rows.flat_map(|y| cols.clone().map(move |x| (x, y)))
            .filter(|&(x, y)| distance(x, y) <= reach.pow(2) && interior(x, y))
            .min_by_key(|&(x, y)| (!preferred(x, y), distance(x, y)))
    }
}

struct Outline(Vec<bool>);

impl Outline {
    fn resembles(&self, other: &Self) -> bool {
        [(false, false), (false, true), (true, false), (true, true)]
            .into_iter()
            .any(|(mirror_x, mirror_y)| {
                let (mut intersection, mut union) = (0, 0);
                for y in 0..GRID {
                    for x in 0..GRID {
                        let a = if mirror_x { GRID - x - 1 } else { x };
                        let b = if mirror_y { GRID - y - 1 } else { y };
                        let source = self.0[y * GRID + x];
                        let target = other.0[b * GRID + a];
                        intersection += usize::from(source && target);
                        union += usize::from(source || target);
                    }
                }
                // This is a conservative whole-part outline veto after the vision review.
                // The margin separates the similar rear housing from the exposed lid in photo tests.
                intersection * 100 >= union * 68
            })
    }
}

pub(super) fn hsv(rgb: [u8; 3]) -> (f32, f32, f32) {
    let [r, g, b] = rgb.map(f32::from);
    let high = r.max(g).max(b);
    let delta = high - r.min(g).min(b);
    let hue = if delta == 0.0 {
        0.0
    } else if high == r {
        ((g - b) / delta).rem_euclid(6.0)
    } else if high == g {
        2.0 + (b - r) / delta
    } else {
        4.0 + (r - g) / delta
    };
    (hue, if high > 0.0 { delta / high } else { 0.0 }, high)
}

pub(super) struct GuideOutlines(Vec<Outline>);

impl GuideOutlines {
    pub(super) fn from_image(guide: &RgbImage) -> Option<Self> {
        // Raised parts use a square 2×2 guide. Thin parts use one row and keep their existing review.
        if guide.width() != guide.height() || guide.width() < 64 || guide.width() % 2 != 0 {
            return None;
        }
        let side = guide.width() / 2;
        let outlines: Vec<_> = (0..4)
            .filter_map(|i| {
                let (left, top) = (i % 2 * side, i / 2 * side);
                let bg = guide.get_pixel(left, top).0.map(i32::from);
                Mask::new(side, side, |x, y| {
                    let rgb = guide.get_pixel(left + x, top + y).0;
                    rgb.iter()
                        .zip(bg)
                        .map(|(&v, b)| (i32::from(v) - b).pow(2))
                        .sum::<i32>()
                        > 28 * 28
                })
                .outline()
            })
            .collect();
        (!outlines.is_empty()).then_some(Self(outlines))
    }

    pub(super) fn matching_witness(
        &self,
        photo: &RgbImage,
        [x, y]: [f64; 2],
        material: Option<[u8; 3]>,
    ) -> Option<[f64; 2]> {
        let (w, h) = photo.dimensions();
        let scale = (f64::from(MAX_SIDE) / f64::from(w.max(h))).min(1.0);
        let photo = imageops::thumbnail(
            photo,
            (f64::from(w) * scale).round().max(1.0) as u32,
            (f64::from(h) * scale).round().max(1.0) as u32,
        );
        let (w, h) = photo.dimensions();
        let sx = (x * f64::from(w - 1)).round() as u32;
        let sy = (y * f64::from(h - 1)).round() as u32;
        let mut rgb = [Vec::new(), Vec::new(), Vec::new()];
        for y in sy.saturating_sub(2)..=(sy + 2).min(h - 1) {
            for x in sx.saturating_sub(2)..=(sx + 2).min(w - 1) {
                for (n, value) in photo.get_pixel(x, y).0.into_iter().enumerate() {
                    rgb[n].push(value);
                }
            }
        }
        let sample = rgb.map(|mut v| {
            let mid = v.len() / 2;
            *v.select_nth_unstable(mid).1
        });
        let (hue, sat, value) = hsv(sample);
        let mut mask = Mask::new(w, h, |x, y| {
            let rgb = photo.get_pixel(x, y).0;
            let (ch, cs, cv) = hsv(rgb);
            if sat > 0.25 {
                let delta = (ch - hue).abs();
                delta.min(6.0 - delta) <= 0.4
                    && cs >= (sat * 0.46).max(0.19)
                    && cv >= (value * 0.37).max(45.0)
            } else {
                cs <= 0.255
                    && cv >= (value - 55.0).max(18.0)
                    && rgb
                        .iter()
                        .zip(sample)
                        .map(|(&v, b)| (i32::from(v) - i32::from(b)).pow(2))
                        .sum::<i32>()
                        <= 3 * 55 * 55
            }
        });
        mask.pixels = mask.flood([sy as usize * w as usize + sx as usize], true);
        let outline = mask.outline()?;
        if !self.0.iter().any(|view| outline.resembles(view)) {
            return None;
        }
        let seed = (sx as usize, sy as usize);
        let preferred_base = |x: usize, y: usize| {
            material.is_none_or(|base| {
                let (x, y) = (x as u32, y as u32);
                [(x, y), (x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)]
                    .into_iter()
                    .all(|(x, y)| {
                        photo
                            .get_pixel(x, y)
                            .0
                            .into_iter()
                            .zip(base)
                            .map(|(a, b)| (i32::from(a) - i32::from(b)).pow(2))
                            .sum::<i32>()
                            <= 3 * 28 * 28
                    })
            })
        };
        let (px, py) = mask.nearby_interior(seed, preferred_base).unwrap_or(seed);
        if (px, py) == seed {
            Some([x, y])
        } else {
            Some([px as f64 / f64::from(w - 1), py as f64 / f64::from(h - 1)])
        }
    }
}
