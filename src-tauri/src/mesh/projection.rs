//! Orthographic decal and millimetre-scaled triplanar projection on a UV-less mesh.
#[path = "projection_detail.rs"]
mod detail;
#[path = "projection_refine.rs"]
mod refine;
#[path = "projection_visibility.rs"]
mod visibility;

use super::face_colors::{linear_to_srgb, srgb_to_linear};
use super::texture::{check_cancelled, decode_limited_image, texel_axis};
use crate::export::{paint_color::MAX_EXTRUDER_SLOT, quantize::quantize_face_colors};
use gltf::texture::WrappingMode;
use image::{ImageFormat, RgbaImage};
use nalgebra::Vector3;
use serde::{Deserialize, Serialize};
use std::sync::atomic::AtomicBool;
use visibility::Visibility;

type Point = Vector3<f64>;
type Face = [u32; 3];

#[derive(Debug, Clone, Copy, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub enum ProjectionMode {
    Local,
    Whole,
}

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ProjectionParams {
    pub mode: ProjectionMode,
    pub anchor: [f32; 3],
    pub right: [f32; 3],
    pub up: [f32; 3],
    pub width_mm: f32,
    pub rotation_deg: f32,
    pub mirror: bool,
    pub color_limit: u8,
}
pub struct ProjectionInput<'a> {
    pub vertices: &'a [[f32; 3]],
    pub faces: &'a [Face],
    pub face_colors: &'a [[u8; 4]],
    pub hidden: &'a [bool],
}
#[derive(Debug)]
pub struct ProjectionBake {
    pub vertices: Vec<[f32; 3]>,
    pub faces: Vec<Face>,
    pub parents: Vec<u32>,
    pub covered: Vec<bool>,
    pub face_colors: Vec<[u8; 4]>,
    pub palette: Vec<[u8; 3]>,
    pub warning: Option<String>,
    pub previous_face_count: Option<usize>,
}

pub fn decode_projection_image(bytes: &[u8]) -> Result<RgbaImage, String> {
    let mime = match image::guess_format(bytes) {
        Ok(ImageFormat::Png) => "image/png",
        Ok(ImageFormat::Jpeg) => "image/jpeg",
        _ => return Err("Select a PNG or JPEG image".into()),
    };
    Ok(decode_limited_image(bytes, mime, super::texture::ImageCoordinates::Display)?.into_rgba8())
}

fn point(coords: [f32; 3]) -> Point {
    Point::from(coords.map(f64::from))
}
fn corners(vertices: &[[f32; 3]], face: Face) -> [Point; 3] {
    face.map(|index| point(vertices[index as usize]))
}

struct Frame {
    anchor: Point,
    right: Point,
    up: Point,
    toward_viewer: Point,
    width: f64,
    height: f64,
    sin: f64,
    cos: f64,
}
impl Frame {
    fn new(params: &ProjectionParams, image: &RgbaImage) -> Result<Self, String> {
        if image.width() == 0
            || image.height() == 0
            || !params.width_mm.is_finite()
            || params.width_mm <= 0.
            || !params.rotation_deg.is_finite()
            || !params.anchor.iter().all(|v| v.is_finite())
        {
            return Err("Invalid image dimensions, projection width, position or rotation".into());
        }
        let (sin, cos) = f64::from(params.rotation_deg).to_radians().sin_cos();
        let (right, up, toward_viewer) = match params.mode {
            ProjectionMode::Whole => (Point::x(), Point::y(), Point::z()),
            ProjectionMode::Local => {
                let right = point(params.right).try_normalize(1e-12);
                let up = point(params.up).try_normalize(1e-12);
                let (Some(right), Some(up)) = (right, up) else {
                    return Err("Invalid projector axes".into());
                };
                if !right.iter().chain(up.iter()).all(|v| v.is_finite()) {
                    return Err("Invalid projector axes".into());
                }
                let toward_viewer = right
                    .cross(&up)
                    .try_normalize(1e-8)
                    .ok_or("Parallel projector axes")?;
                let up = toward_viewer.cross(&right);
                (
                    right * cos + up * sin,
                    up * cos - right * sin,
                    toward_viewer,
                )
            }
        };
        let width = f64::from(params.width_mm);
        let height = width * f64::from(image.height()) / f64::from(image.width());
        Ok(Self {
            anchor: point(params.anchor),
            right,
            up,
            toward_viewer,
            width,
            height,
            sin,
            cos,
        })
    }
    /// Image origin is the top left. Increasing depth points towards the viewer.
    fn local(&self, p: Point) -> Point {
        let offset = p - self.anchor;
        Point::new(
            0.5 + offset.dot(&self.right) / self.width,
            0.5 - offset.dot(&self.up) / self.height,
            offset.dot(&self.toward_viewer),
        )
    }
    fn whole_uv(&self, p: Point, axis: usize, sign: f64) -> [f64; 2] {
        let (u, v) = match axis {
            0 => (p.y, p.z),
            1 => (-p.x, p.z),
            _ => (p.x, p.y),
        };
        let u = u * sign;
        [
            (self.cos * u + self.sin * v) / self.width,
            (self.sin * u - self.cos * v) / self.height,
        ]
    }
}

struct Sampler<'a> {
    image: &'a RgbaImage,
    linear: [f32; 256],
    wrap: WrappingMode,
    detail: detail::Detail,
}
impl Sampler<'_> {
    /// Work with premultiplied linear light so RGB in transparent texels never bleeds.
    fn sample(&self, [u, v]: [f64; 2]) -> [f32; 4] {
        let (x0, x1, x) = texel_axis(u, self.image.width(), self.wrap);
        let (y0, y1, y) = texel_axis(v, self.image.height(), self.wrap);
        let (x, y) = (x as f32, y as f32);
        let mut rgba = [0.; 4];
        for (px, py, weight) in [
            (x0, y0, (1. - x) * (1. - y)),
            (x1, y0, x * (1. - y)),
            (x0, y1, (1. - x) * y),
            (x1, y1, x * y),
        ] {
            let texel = self.image.get_pixel(px, py);
            let alpha = f32::from(texel[3]) / 255. * weight;
            for channel in 0..3 {
                rgba[channel] += self.linear[texel[channel] as usize] * alpha;
            }
            rgba[3] += alpha;
        }
        rgba
    }
    fn triplanar(&self, frame: &Frame, p: Point, normal: Point) -> [f32; 4] {
        let total = normal.abs().sum();
        if total == 0. {
            return [0.; 4];
        }
        let mut rgba = [0.; 4];
        for (axis, &component) in normal.iter().enumerate() {
            if component == 0. {
                continue;
            }
            let sample = self.sample(frame.whole_uv(p, axis, component.signum()));
            let weight = (component.abs() / total) as f32;
            for i in 0..4 {
                rgba[i] += weight * sample[i];
            }
        }
        rgba
    }
    fn composite(&self, under: [u8; 4], rgba: [f32; 4]) -> [u8; 4] {
        let mut color = [255; 4];
        for i in 0..3 {
            let linear = rgba[i] + (1. - rgba[3].clamp(0., 1.)) * self.linear[under[i] as usize];
            color[i] = (linear_to_srgb(linear) * 255.).round() as u8;
        }
        color
    }
}

pub fn bake_projection(
    input: &ProjectionInput,
    image: &RgbaImage,
    params: &ProjectionParams,
    face_budget: usize,
    cancelled: &AtomicBool,
) -> Result<ProjectionBake, String> {
    check_cancelled(cancelled)?;
    if input.faces.len() > face_budget {
        return Err("Original mesh exceeds the available projection history budget".into());
    }
    if !(1..=MAX_EXTRUDER_SLOT).contains(&params.color_limit) {
        return Err("Choose 1–16 projection colors".into());
    }
    if input.faces.len() != input.face_colors.len()
        || (!input.hidden.is_empty() && input.faces.len() != input.hidden.len())
        || input.vertices.iter().flatten().any(|v| !v.is_finite())
        || input
            .faces
            .iter()
            .flatten()
            .any(|i| *i as usize >= input.vertices.len())
    {
        return Err("Invalid projection mesh or face data".into());
    }
    let frame = Frame::new(params, image)?;
    let visibility = if params.mode == ProjectionMode::Local {
        Some(Visibility::build(input, &frame, cancelled)?)
    } else {
        None
    };
    let wrap = match (params.mode, params.mirror) {
        (ProjectionMode::Local, _) => WrappingMode::ClampToEdge,
        (_, true) => WrappingMode::MirroredRepeat,
        (_, false) => WrappingMode::Repeat,
    };
    let sampler = Sampler {
        image,
        wrap,
        linear: std::array::from_fn(|i| srgb_to_linear(i as f32 / 255.)),
        detail: detail::Detail::new(image, cancelled)?,
    };
    if sampler.detail.uniform() && image.get_pixel(0, 0)[3] == 0 {
        return Err("Projection does not cover any faces".into());
    }
    let mesh = refine::refine(
        input,
        &frame,
        &sampler,
        visibility.as_ref(),
        face_budget,
        cancelled,
    )?;
    let mut face_colors = Vec::with_capacity(mesh.faces.len());
    let mut covered = Vec::with_capacity(mesh.faces.len());
    let mut samples = Vec::new();
    for (&face, &parent) in mesh.faces.iter().zip(&mesh.parents) {
        check_cancelled(cancelled)?;
        let under = input.face_colors[parent as usize];
        if visibility
            .as_ref()
            .is_some_and(|view| !view.can_receive(parent))
        {
            covered.push(false);
            face_colors.push(under);
            continue;
        }
        let [a, b, c] = corners(&mesh.vertices, face);
        let normal = (b - a).cross(&(c - a));
        let mut rgba = [0.; 4];
        if normal.norm_squared() > 0. {
            // Interior quadrature captures partial rectangle, alpha and occlusion coverage.
            for &[wa, wb, wc] in &SAMPLE_WEIGHTS {
                let p = a * wa + b * wb + c * wc;
                let sample = match &visibility {
                    Some(view) => {
                        let q = frame.local(p);
                        if !(0.0..=1.0).contains(&q.x)
                            || !(0.0..=1.0).contains(&q.y)
                            || !view.visible(parent, q)
                        {
                            continue;
                        }
                        sampler.sample([q.x, q.y])
                    }
                    None => sampler.triplanar(&frame, p, normal),
                };
                for i in 0..4 {
                    rgba[i] += sample[i] / SAMPLE_WEIGHTS.len() as f32;
                }
            }
        }
        let hit = rgba[3] > 0.;
        let color = if hit {
            sampler.composite(under, rgba)
        } else {
            under
        };
        if hit {
            samples.push(color);
        }
        covered.push(hit);
        face_colors.push(color);
    }
    if samples.is_empty() {
        return Err(if mesh.warning.is_some() {
        "Projection has no coverage at this mesh resolution. Enlarge the image or projection scale."
    } else { "Projection does not cover any faces" }.into());
    }
    let quantized = quantize_face_colors(&samples, usize::from(params.color_limit));
    check_cancelled(cancelled)?;
    let mut used = vec![false; quantized.palette.len()];
    let painted = face_colors
        .iter_mut()
        .zip(&covered)
        .filter_map(|(color, &hit)| hit.then_some(color));
    for (color, slot) in painted.zip(quantized.face_slots) {
        let index = usize::from(slot) - 1;
        let [r, g, b] = quantized.palette[index];
        *color = [r, g, b, 255];
        used[index] = true;
    }
    let palette = quantized
        .palette
        .into_iter()
        .zip(used)
        .filter_map(|(rgb, used)| used.then_some(rgb))
        .collect();
    Ok(ProjectionBake {
        vertices: mesh.vertices,
        faces: mesh.faces,
        parents: mesh.parents,
        warning: mesh.warning,
        previous_face_count: mesh.previous_face_count,
        covered,
        face_colors,
        palette,
    })
}

const SAMPLE_WEIGHTS: [[f64; 3]; 7] = [
    [0.75, 0.125, 0.125],
    [0.125, 0.75, 0.125],
    [0.125, 0.125, 0.75],
    [0.125, 0.4375, 0.4375],
    [0.4375, 0.125, 0.4375],
    [0.4375, 0.4375, 0.125],
    [1. / 3.; 3],
];

#[cfg(test)]
#[path = "projection_tests.rs"]
mod tests;
