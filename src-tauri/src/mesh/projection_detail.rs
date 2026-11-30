//! A compact summed-area table locates regions of constant color without
//! missing small image features between samples. A marked tile contains at
//! least one color transition, including transitions from its top or left.
use super::{check_cancelled, RgbaImage, WrappingMode};
use std::sync::atomic::AtomicBool;
const TILE: usize = 8;

pub(super) struct Detail {
    sums: Vec<u32>,
    stride: usize,
    size: [u32; 2],
}
impl Detail {
    pub(super) fn new(image: &RgbaImage, cancelled: &AtomicBool) -> Result<Self, String> {
        let (width, height) = image.dimensions();
        let stride = (width as usize).div_ceil(TILE) + 1;
        let rows = (height as usize).div_ceil(TILE) + 1;
        let mut sums = vec![0; stride * rows];
        let pixels = image.as_raw();
        let equal = |a: usize, b: usize| {
            (pixels[a + 3] == 0 && pixels[b + 3] == 0) || pixels[a..a + 4] == pixels[b..b + 4]
        };
        for y in 0..height as usize {
            check_cancelled(cancelled)?;
            for x in 0..width as usize {
                let tile = (y / TILE + 1) * stride + x / TILE + 1;
                let i = 4 * (y * width as usize + x);
                if sums[tile] == 0
                    && ((x > 0 && !equal(i, i - 4)) || (y > 0 && !equal(i, i - 4 * width as usize)))
                {
                    sums[tile] = 1;
                }
            }
        }
        for y in 1..rows {
            let mut row_total = 0;
            for x in 1..stride {
                let i = y * stride + x;
                row_total += sums[i];
                sums[i] = row_total + sums[i - stride];
            }
        }
        Ok(Self {
            sums,
            stride,
            size: [width, height],
        })
    }
    pub(super) fn uniform(&self) -> bool {
        self.sums.last() == Some(&0)
    }

    pub(super) fn flat_patch(&self, uv: [[f64; 2]; 3], wrap: WrappingMode) -> bool {
        if self.uniform() {
            return true;
        }
        let bounds = |axis: usize| {
            let extent = f64::from(self.size[axis]);
            let mut lo = uv.iter().map(|v| v[axis]).fold(f64::INFINITY, f64::min);
            let mut hi = uv.iter().map(|v| v[axis]).fold(f64::NEG_INFINITY, f64::max);
            if wrap != WrappingMode::ClampToEdge {
                // Be conservative across a wrap or mirror seam.
                let tile = lo.floor();
                if tile != hi.floor() {
                    return None;
                }
                lo -= tile;
                hi -= tile;
                if wrap == WrappingMode::MirroredRepeat && tile.rem_euclid(2.) == 1. {
                    (lo, hi) = (1. - hi, 1. - lo);
                }
                if wrap == WrappingMode::Repeat && (lo * extent < 0.5 || hi * extent > extent - 0.5)
                {
                    return None;
                }
            }
            let first = (lo * extent - 0.5).floor().clamp(0., extent - 1.) as usize;
            let last = (hi * extent - 0.5).ceil().clamp(0., extent - 1.) as usize;
            Some((first / TILE, last / TILE + 1))
        };
        let (Some((x0, x1)), Some((y0, y1))) = (bounds(0), bounds(1)) else {
            return false;
        };
        let count = |x, y| self.sums[y * self.stride + x];
        count(x1, y1) + count(x0, y0) == count(x0, y1) + count(x1, y0)
    }
}
