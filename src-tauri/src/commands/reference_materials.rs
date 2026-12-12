//! Vote side-photo colors onto CYM geometric regions in source-object space.
use super::reference_assembly_registration::{connected_component, raster_triangle, Size};
use crate::mesh::model::MeshModel;
use image::RgbaImage;
use serde::Serialize;
use std::collections::HashMap;

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct MaterialPatch {
    pub face_indices: Vec<u32>,
    pub opposite_faces: Vec<u32>,
    pub rgb: [u8; 3],
    pub point: [f64; 2],
    pub light: bool,
}

struct Foreground {
    pixels: RgbaImage,
    // Coordinates of the crop in the supplied reference.
    origin: [u32; 2],
    original: [u32; 2],
}

impl Foreground {
    fn extract(input: &RgbaImage) -> Option<Self> {
        let (w, h) = input.dimensions();
        let size = Size {
            width: w as usize,
            height: h as usize,
        };
        let mut mask: Vec<_> = input.pixels().map(|p| u8::from(p[3] >= 128)).collect();
        let count = mask.iter().filter(|&&m| m != 0).count();
        if count < 256 || count > mask.len() * 97 / 100 {
            return None;
        }
        let mut largest = Vec::new();
        let mut queue = Vec::new();
        for i in 0..mask.len() {
            if mask[i] == 0 {
                continue;
            }
            connected_component(i, &mut mask, size, &mut queue, true);
            if queue.len() > largest.len() {
                std::mem::swap(&mut queue, &mut largest);
            }
        }
        if largest.len() * 2 < count {
            return None;
        }
        let (mut left, mut top, mut right, mut bottom) = (w, h, 0, 0);
        for &i in &largest {
            let (x, y) = (i as u32 % w, i as u32 / w);
            left = left.min(x);
            top = top.min(y);
            right = right.max(x);
            bottom = bottom.max(y);
        }
        let mut pixels = RgbaImage::new(right - left + 1, bottom - top + 1);
        for i in largest {
            let (x, y) = (i as u32 % w, i as u32 / w);
            pixels.put_pixel(x - left, y - top, *input.get_pixel(x, y));
        }
        Some(Self {
            pixels,
            origin: [left, top],
            original: [w, h],
        })
    }

    fn normalized(&self, x: u32, y: u32) -> [f64; 2] {
        [
            (f64::from(x + self.origin[0]) + 0.5) / f64::from(self.original[0]),
            (f64::from(y + self.origin[1]) + 0.5) / f64::from(self.original[1]),
        ]
    }
}

const BACKGROUND: u32 = u32::MAX;
type Angle = (f64, f64);

fn render(mesh: &MeshModel, size: Size, (yaw, pitch): Angle) -> (Vec<u32>, f64) {
    let (sy, cy) = yaw.to_radians().sin_cos();
    let (sp, cp) = pitch.to_radians().sin_cos();
    let mins = mesh.bbox.min;
    let maxs = mesh.bbox.max;
    let distance = (0..3)
        .map(|i| f64::from(maxs[i] - mins[i]))
        .fold(0., f64::max)
        * 2.6;
    let mut lo = [f64::INFINITY; 2];
    let mut hi = [f64::NEG_INFINITY; 2];
    let mut projected: Vec<_> = mesh
        .vertices
        .iter()
        .map(|v| {
            let [x, y, z] =
                std::array::from_fn(|i| f64::from(v[i]) - 0.5 * f64::from(maxs[i] + mins[i]));
            let depth = x * sy * cp - y * cy * cp + z * sp;
            let scale = distance / (distance - depth);
            let p = [
                (x * cy + y * sy) * scale,
                (x * sy * sp - y * cy * sp - z * cp) * scale,
                depth,
            ];
            for i in 0..2 {
                lo[i] = lo[i].min(p[i]);
                hi[i] = hi[i].max(p[i]);
            }
            p
        })
        .collect();
    let span = [(hi[0] - lo[0]).max(1e-9), (hi[1] - lo[1]).max(1e-9)];
    for p in &mut projected {
        p[0] = (p[0] - lo[0]) * size.width as f64 / span[0];
        p[1] = (p[1] - lo[1]) * size.height as f64 / span[1];
    }
    let mut depth = vec![f64::NEG_INFINITY; size.width * size.height];
    let mut owners = vec![BACKGROUND; depth.len()];
    for (i, face) in mesh.faces.iter().enumerate() {
        raster_triangle(
            face.map(|v| projected[v as usize]),
            i as u32,
            size,
            &mut depth,
            &mut owners,
        );
    }
    (owners, span[0] / span[1])
}

fn register(mesh: &MeshModel, photo: &Foreground) -> Option<Angle> {
    let image = &photo.pixels;
    let ratio = f64::from(image.width()) / f64::from(image.height());
    if !(1.0..=3.5).contains(&ratio) {
        return None;
    }
    let size = Size {
        width: 120,
        height: (120. / ratio).round() as usize,
    };
    let small = image::imageops::resize(
        image,
        size.width as u32,
        size.height as u32,
        image::imageops::FilterType::Nearest,
    );
    let loss = |angles| {
        let (faces, aspect) = render(mesh, size, angles);
        let mut common = 0;
        let mut union = 0;
        for (owner, px) in faces.iter().zip(small.pixels()) {
            let (a, b) = (*owner != BACKGROUND, px[3] >= 128);
            common += usize::from(a && b);
            union += usize::from(a || b);
        }
        let iou = common as f64 / union.max(1) as f64;
        (1. - iou + 0.22 * (aspect / ratio).ln().abs(), iou)
    };
    let mut scores = Vec::new();
    for yaw in (0..360).step_by(45) {
        for pitch in [-12., 0., 12., 24.] {
            let pose = (f64::from(yaw), pitch);
            scores.push((loss(pose), pose));
        }
    }
    scores.sort_by(|a, b| a.0 .0.total_cmp(&b.0 .0));
    let ((seed_loss, _), seed) = scores[0];
    if seed_loss > 0.37 {
        return None;
    }
    let mut best = scores[0];
    for step in [6., 3.] {
        let previous = best.1;
        for dy in [-step, 0., step] {
            for dp in [-step, 0., step] {
                let pose = (previous.0 + dy, previous.1 + dp);
                let score = loss(pose);
                if score.0 < best.0 .0 {
                    best = (score, pose);
                }
            }
        }
    }
    let rival = scores
        .iter()
        .find(|s| ((s.1 .0 - seed.0 + 180.).rem_euclid(360.) - 180.).abs() >= 60.);
    (best.0 .1 >= 0.78 && rival.is_some_and(|v| v.0 .0 - best.0 .0 > 0.06)).then_some(best.1)
}

// The vivid hue must occupy a meaningful part of the foreground. Class zero is unclaimed.
fn hue(rgb: [u8; 3]) -> Option<usize> {
    let [r, g, b] = rgb.map(f64::from);
    let high = r.max(g).max(b);
    let low = r.min(g).min(b);
    let span = high - low;
    if span < 14. || span < high * 0.35 {
        return None;
    }
    let h = if high == r {
        (g - b) / span
    } else if high == g {
        2. + (b - r) / span
    } else {
        4. + (r - g) / span
    };
    Some(((h * 3.).round() as i32).rem_euclid(18) as usize)
}

fn accent_hue(photo: &RgbaImage) -> Option<usize> {
    let mut bins = [0usize; 18];
    let mut foreground = 0;
    for px in photo.pixels().filter(|p| p[3] >= 128) {
        foreground += 1;
        let rgb = [px[0], px[1], px[2]];
        // Dark metal reflects colored light. Only vivid, well-lit pixels establish a paint hue.
        let max = *rgb.iter().max().unwrap();
        let chroma = max - rgb.iter().min().unwrap();
        if max >= 85 && chroma >= 48 {
            if let Some(h) = hue(rgb) {
                bins[h] += 1;
            }
        }
    }
    (0..18)
        .max_by_key(|&i| bins[i])
        .filter(|&i| bins[i] >= 24 && bins[i] > foreground / 250)
}

fn dye(rgb: [u8; 3], dominant: usize) -> usize {
    if let Some(h) = hue(rgb) {
        let delta = h.abs_diff(dominant);
        if delta <= 1 || delta == 17 {
            return 1;
        }
    }
    let low = *rgb.iter().min().unwrap();
    let high = *rgb.iter().max().unwrap();
    if low > 155 && high - low < 43 {
        2
    } else {
        0
    }
}

fn area([a, b, c]: [[f32; 3]; 3]) -> f64 {
    let ab = std::array::from_fn::<_, 3, _>(|i| f64::from(b[i] - a[i]));
    let ac = std::array::from_fn::<_, 3, _>(|i| f64::from(c[i] - a[i]));
    (0..3)
        .map(|i| {
            let j = (i + 1) % 3;
            let k = (i + 2) % 3;
            (ab[j] * ac[k] - ab[k] * ac[j]).powi(2)
        })
        .sum::<f64>()
        .sqrt()
        * 0.5
}

fn prepare(mut plate: MeshModel) -> MeshModel {
    plate.compute_normals();
    plate.compute_bbox();
    plate.build_adjacency();
    plate.segment_labels.resize(plate.faces.len(), 0);
    plate
}

pub(super) fn geometry_labels(plate: MeshModel) -> Result<Vec<u32>, String> {
    crate::segment::geometry_fusion::reference_partition(&mut prepare(plate))
}

// Photo votes and opposite-side matching rely on the original CYM patches.
fn material_labels(plate: MeshModel) -> Result<Vec<u32>, String> {
    let mut plate = prepare(plate);
    let (geometry, _, _) =
        crate::segment::geometry_fusion::run_geometry_fusion(&mut plate, 2, 0, 5., &[], |_, _| {})?;
    Ok(geometry.segment_labels)
}

pub(super) fn suggestions(
    plate: MeshModel,
    mut assembly: MeshModel,
    input: &RgbaImage,
) -> Result<Vec<MaterialPatch>, String> {
    let Some(photo) = Foreground::extract(input) else {
        return Ok(vec![]);
    };
    let Some(dominant) = accent_hue(&photo.pixels) else {
        return Ok(vec![]);
    };
    assembly.compute_bbox();
    let Some(angles) = register(&assembly, &photo) else {
        return Ok(vec![]);
    };
    let labels = material_labels(plate)?;
    let (w, h) = photo.pixels.dimensions();
    let size = Size {
        width: w as usize,
        height: h as usize,
    };
    let (owners, _) = render(&assembly, size, angles);
    let mut votes = vec![[0u32; 3]; labels.len()];
    for (&f, p) in owners.iter().zip(photo.pixels.pixels()) {
        if f != BACKGROUND && p[3] >= 128 {
            votes[f as usize][dye([p[0], p[1], p[2]], dominant)] += 1;
        }
    }
    // Integrate by *surface area*. Dense wheel tread must not dominate a geometric patch by face count.
    let mut groups = HashMap::new();
    for (f, v) in votes.iter().enumerate() {
        let g = groups.entry(labels[f]).or_insert([0f64; 4]);
        let a = area(assembly.faces[f].map(|p| assembly.vertices[p as usize]));
        g[0] += a;
        let total = v.iter().sum::<u32>();
        if total > 0 {
            g[1] += a;
            for k in 1..=2 {
                g[k + 1] += a * f64::from(v[k]) / f64::from(total);
            }
        }
    }
    let select = |label: u32| {
        let [all, visible, chroma, light] = groups[&label];
        if visible <= 0. || visible / all < 0.12 {
            0
        } else if chroma / visible > 0.45 && chroma > 1.5 * light {
            1
        } else if light / visible > 0.65 && light > 1.5 * chroma {
            2
        } else {
            0
        }
    };
    let classes: Vec<_> = labels.iter().map(|&label| select(label)).collect();
    let mut opposite = super::reference_materials_mirror::opposite_faces(
        &mut assembly,
        angles.0,
        &classes,
        &votes,
    );
    let mut result = Vec::new();
    for k in 1..=2 {
        let face_indices: Vec<_> = classes
            .iter()
            .enumerate()
            .filter_map(|(i, &c)| (c == k).then_some(i as u32))
            .collect();
        if face_indices.is_empty() {
            continue;
        }
        let points: Vec<_> = owners
            .iter()
            .zip(photo.pixels.pixels())
            .enumerate()
            .filter_map(|(i, (&f, p))| {
                let rgb = [p[0], p[1], p[2]];
                (p[3] >= 128
                    && f != BACKGROUND
                    && classes[f as usize] == k
                    && dye(rgb, dominant) == k)
                    .then_some((i, rgb))
            })
            .collect();
        if points.len() < 24 {
            continue;
        }
        let average = std::array::from_fn::<_, 3, _>(|i| {
            points.iter().map(|p| u64::from(p.1[i])).sum::<u64>() as f64 / points.len() as f64
        });
        let (i, rgb) = points
            .iter()
            .min_by_key(|(_, rgb)| {
                (0..3)
                    .map(|k| (f64::from(rgb[k]) - average[k]).powi(2))
                    .sum::<f64>() as u64
            })
            .unwrap();
        result.push(MaterialPatch {
            face_indices,
            opposite_faces: std::mem::take(&mut opposite[k - 1]),
            rgb: *rgb,
            point: photo.normalized(*i as u32 % w, *i as u32 / w),
            light: k == 2,
        });
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    use image::Rgba;
    #[test]
    fn metal_shadows_cannot_establish_an_accent_but_may_support_an_existing_one() {
        let mut photo = RgbaImage::from_pixel(32, 32, Rgba([17, 43, 41, 255]));
        assert_eq!(accent_hue(&photo), None);
        for p in photo.pixels_mut().take(64) {
            *p = Rgba([155, 20, 32, 255]);
        }
        let red = accent_hue(&photo).unwrap();
        assert_eq!(dye([17, 43, 41], red), 0);
        assert_eq!(dye([66, 16, 22], red), 1);
        assert_eq!(dye([208, 210, 215], red), 2);
        assert!(Foreground::extract(&photo).is_none());
    }
    #[test]
    fn ignores_caption_islands_and_returns_uncropped_reference_coordinates() {
        let mut photo = RgbaImage::new(64, 40);
        for y in 4..25 {
            for x in 14..49 {
                photo.put_pixel(x, y, Rgba([200, 200, 200, 255]));
            }
        }
        for x in 1..10 {
            photo.put_pixel(x, 34, Rgba([255, 0, 0, 255]));
        }
        let fg = Foreground::extract(&photo).unwrap();
        assert_eq!(fg.pixels.dimensions(), (35, 21));
        assert_eq!(fg.normalized(0, 0), [14.5 / 64., 4.5 / 40.]);
    }
}
