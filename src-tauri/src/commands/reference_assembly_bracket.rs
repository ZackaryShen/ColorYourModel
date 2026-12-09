use base64::{engine::general_purpose::STANDARD, Engine};
use image::RgbImage;
use serde::Serialize;
use std::ops::Range;

use super::reference_assembly_badge::{
    check_archive_local_pin, check_archive_region, components, luma, mask_for, morphology,
    normalized_overlap, photo_foreground, thumbnail, Bounds, Map, Mask,
};
use super::reference_assembly_pair::{hsv, match_direct_origin_mapping, DirectOriginMapping, Hsv};
use super::reference_assembly_registration::{AssemblyAnchor, LockedAssemblyCamera};

const MAX_VISIBLE_FACES: usize = 12_000;
const CANONICAL_SIDE: usize = 640;
const MAX_FRONT_DEPTH_SHARE: f64 = 0.06;
const LOWER_FRONT_DEPTH_SHARE: f64 = 0.09;
const LOWER_SIDE_INSET_SHARE: f64 = 0.08;
const LOWER_START_ANCHOR_HEIGHT: f64 = 0.24;
const LOWER_END_ANCHOR_HEIGHT: f64 = 0.92;
const MAX_SIDE_OVERRUN: f64 = 0.13;
const SOURCE_POINT_TOLERANCE: f64 = 0.022;
const WORLD_UP: [f64; 3] = [0., 0., 1.];

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct BracketReliefSource {
    pub(crate) image: usize,
    pub(crate) point: [f64; 2],
    size: [usize; 2],
    bounds: [usize; 4],
    compatible_mask: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    verified_anchor: Option<bool>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum ReliefKind {
    Upper,
    Lower,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct BracketReliefProof {
    pub(crate) kind: ReliefKind,
    pub(crate) faces: Vec<u32>,
    // The visible locked region is known even when no photograph supports it.
    pub(crate) sources: Vec<BracketReliefSource>,
}

#[derive(Clone)]
pub(crate) struct BracketAssembly<'a> {
    pub(crate) vertices: &'a [[f32; 3]],
    pub(crate) faces: &'a [[u32; 3]],
    pub(crate) owners: &'a [u32],
    pub(crate) active: Range<usize>,
    pub(crate) anchors: &'a [AssemblyAnchor],
    pub(crate) camera: LockedAssemblyCamera,
}

pub(crate) fn find_bracket_relief(
    assembly: BracketAssembly<'_>,
    photos: &[(usize, RgbImage, bool)],
    gallery: &[RgbImage],
) -> Option<BracketReliefProof> {
    find_relief(assembly, photos, gallery, ReliefKind::Upper)
}

pub(crate) fn find_chin_relief(
    assembly: BracketAssembly<'_>,
    photos: &[(usize, RgbImage, bool)],
    gallery: &[RgbImage],
) -> Option<BracketReliefProof> {
    find_relief(assembly, photos, gallery, ReliefKind::Lower)
}

fn find_relief(
    assembly: BracketAssembly<'_>,
    photos: &[(usize, RgbImage, bool)],
    gallery: &[RgbImage],
    kind: ReliefKind,
) -> Option<BracketReliefProof> {
    let lock = LockedBracket::new(assembly, kind)?;
    let sources = if photos.len() <= 5 && (1..=24).contains(&gallery.len()) {
        photos
            .iter()
            .filter_map(|(slot, photo, _)| lock.match_photo(*slot, photo, gallery))
            .collect()
    } else {
        Vec::new()
    };
    Some(BracketReliefProof {
        kind,
        faces: lock.faces,
        sources,
    })
}

struct LockedBracket {
    kind: ReliefKind,
    faces: Vec<u32>,
    lower: Mask,
    upper: Mask,
    hue: u8,
}

impl LockedBracket {
    fn new(input: BracketAssembly<'_>, kind: ReliefKind) -> Option<Self> {
        let BracketAssembly {
            vertices,
            faces,
            owners,
            active,
            anchors,
            camera,
        } = input;
        let active_owners = owners.get(active.clone())?;
        let &body_owner = active_owners.first()?;
        if body_owner == 0
            || active_owners.iter().any(|&id| id != body_owner)
            || faces.len() != owners.len()
            || faces.len() > 250_000
            || anchors.len() > 32
        {
            return None;
        }
        // Face labels preserve original mesh indexing through native first-hit rasterization.
        let labels: Vec<_> = (1..=faces.len() as u32).collect();
        let (first_hit, _) = camera.rasterize(vertices, faces, &labels, &[])?;
        let size = [camera.width, camera.height];
        let for_owner = |raster: &[u32], size, owner| {
            Mask::from_pixels(
                size,
                raster
                    .iter()
                    .map(move |&id| u8::from(id > 0 && owners[id as usize - 1] == owner)),
            )
        };
        let body = for_owner(&first_hit, size, body_owner);
        let body_pixels = body.area();
        let [body_width, _] = body.bounds()?.extent();
        if body_pixels < 1600 {
            return None;
        }
        let mut dark: Vec<_> = anchors
            .iter()
            .filter(|anchor| anchor.owner_id != body_owner && luma(anchor.rgb) <= 72)
            .filter_map(|anchor| {
                let mask = for_owner(&first_hit, size, anchor.owner_id);
                let area = mask.area();
                let [width, _] = mask.bounds()?.extent();
                (area * 100 >= 17 * body_pixels && width >= 0.50 * body_width).then_some((
                    area,
                    anchor.owner_id,
                    mask,
                ))
            })
            .collect();
        dark.sort_by_key(|(area, _, _)| std::cmp::Reverse(*area));
        if dark
            .get(1)
            .is_some_and(|second| dark[0].0 * 100 < second.0 * 135)
        {
            return None;
        }
        let (_, low_id, lower) = dark.into_iter().next()?;
        let low_box = lower.bounds()?;
        let [lower_width, lower_height] = low_box.extent();
        let [_, lower_center_y] = lower.center()?;
        let mut above = anchors.iter().filter_map(|anchor| {
            let h = hsv(anchor.rgb);
            if anchor.owner_id == body_owner || h.s < 105 {
                return None;
            }
            let mask = for_owner(&first_hit, size, anchor.owner_id);
            let upper_box = mask.bounds()?;
            let [width, _] = upper_box.extent();
            let [_, y] = mask.center()?;
            let overlap = upper_box
                .right
                .min(low_box.right)
                .saturating_sub(upper_box.left.max(low_box.left));
            (width >= 0.53 * lower_width
                && y < lower_center_y - 0.45 * lower_height
                && overlap as f64 >= 0.58 * width.min(lower_width)
                && mask.area() * 100 >= 13 * body_pixels)
                .then_some((anchor.owner_id, h.h, mask))
        });
        let (high_id, hue, upper) = above.next()?;
        if above.next().is_some() {
            return None;
        }

        let midpoint = |owner| -> Option<[f64; 3]> {
            let mut minimum = [f64::INFINITY; 3];
            let mut maximum = [f64::NEG_INFINITY; 3];
            for (triangle, _) in faces.iter().zip(owners).filter(|&(_, &id)| id == owner) {
                for &index in triangle {
                    for (axis, value) in vertices
                        .get(index as usize)?
                        .map(f64::from)
                        .into_iter()
                        .enumerate()
                    {
                        minimum[axis] = minimum[axis].min(value);
                        maximum[axis] = maximum[axis].max(value);
                    }
                }
            }
            let point = [0, 1, 2].map(|i| (minimum[i] + maximum[i]) * 0.5);
            point.iter().all(|x| x.is_finite()).then_some(point)
        };
        let mut direction = difference(midpoint(low_id)?, midpoint(body_owner)?);
        direction[2] = 0.0;
        let direction = unit(direction)?;
        // Orthographic WebGL clip Z goes away from the camera.
        let m = camera.clip_from_world;
        let forward = unit([-m[2], -m[6], -m[10]])?;
        if dot(forward, direction) < 0.68 {
            return None;
        }

        // Define one physical frontal strip independent of the current user rotation, then
        // cut its face set by the original first-visible IDs at the current viewport.
        let canonical = canonical_camera(vertices, direction)?;
        let (fixed, _) = canonical.rasterize(vertices, faces, owners, &[])?;
        let silhouette = [canonical.width, canonical.height];
        let fixed_lower = Mask::from_pixels(
            silhouette,
            fixed.iter().map(|&owner| u8::from(owner == low_id)),
        );
        let lower_edge = ColumnEdge::new(&fixed_lower, kind == ReliefKind::Lower)?;
        let [_, fixed_lower_height] = fixed_lower.bounds()?.extent();
        let upper_edge = ColumnEdge::new(
            &Mask::from_pixels(silhouette, fixed.iter().map(|&o| u8::from(o == high_id))),
            true,
        )?;
        let limit = |depths: &[f64]| {
            let min = depths.iter().copied().fold(f64::INFINITY, f64::min);
            let max = depths.iter().copied().fold(f64::NEG_INFINITY, f64::max);
            let depth_share = match kind {
                ReliefKind::Upper => MAX_FRONT_DEPTH_SHARE,
                ReliefKind::Lower => LOWER_FRONT_DEPTH_SHARE,
            };
            max - depth_share * (max - min)
        };
        let depths: Vec<_> = faces[active.clone()]
            .iter()
            .flatten()
            .map(|&v| dot(vertices[v as usize].map(f64::from), direction))
            .collect();
        let front_limit = limit(&depths);
        let start_face = active.start;
        let mut included = vec![false; active.len()];
        for (local, face) in faces[active].iter().enumerate() {
            let [a, b, c] = face.map(|v| vertices[v as usize].map(f64::from));
            let center = [0, 1, 2].map(|i| (a[i] + b[i] + c[i]) / 3.0);
            if dot(center, direction) < front_limit {
                continue;
            }
            let Some(normal) = unit(cross(difference(b, a), difference(c, a))) else {
                continue;
            };
            if dot(normal, direction) < 0.25 {
                continue;
            }
            let [x, y] = in_screen(&canonical, center);
            let is_bracket = match kind {
                ReliefKind::Upper => {
                    let margin = MAX_SIDE_OVERRUN * lower_edge.span();
                    x >= lower_edge.first as f64 - margin
                        && x <= lower_edge.last as f64 + margin
                        && y <= lower_edge.at(x)
                        && y >= upper_edge.at(x)
                }
                ReliefKind::Lower => {
                    // Leave clearance for the painted accent below the carrier and
                    // the outer shell panels on either side of the lower molding.
                    let inset = LOWER_SIDE_INSET_SHARE * lower_edge.span();
                    let gap = y - lower_edge.at(x);
                    x >= lower_edge.first as f64 + inset
                        && x <= lower_edge.last as f64 - inset
                        && (LOWER_START_ANCHOR_HEIGHT * fixed_lower_height
                            ..=LOWER_END_ANCHOR_HEIGHT * fixed_lower_height)
                            .contains(&gap)
                }
            };
            if !is_bracket {
                continue;
            }
            included[local] = true;
        }
        let mut seen = vec![false; included.len()];
        let mut pixel_count = 0;
        for &id in &first_hit {
            if let Some(local) = (id as usize).checked_sub(start_face + 1) {
                if included.get(local) == Some(&true) {
                    seen[local] = true;
                    pixel_count += 1;
                }
            }
        }
        let found: Vec<_> = seen
            .iter()
            .enumerate()
            .filter_map(|(i, &visible)| visible.then_some(i as u32))
            .collect();
        if found.len() < 45
            || found.len() > MAX_VISIBLE_FACES
            || pixel_count * 1000 < 35 * body_pixels
            || pixel_count * 100 > 30 * body_pixels
        {
            return None;
        }
        Some(Self {
            kind,
            faces: found,
            lower: lower.filled()?,
            upper: upper.filled()?,
            hue,
        })
    }

    fn match_photo(
        &self,
        slot: usize,
        original: &RgbImage,
        gallery: &[RgbImage],
    ) -> Option<BracketReliefSource> {
        let photo = thumbnail(original);
        if photo.width().min(photo.height()) < 64 {
            return None;
        }
        let colors: Vec<_> = photo.pixels().map(|p| hsv(p.0)).collect();
        let direct = self.source_surface(&photo, &colors);
        let origin = match_direct_origin_mapping(&photo, gallery)?;
        let archive = thumbnail(gallery.get(origin.gallery_index)?);
        let canonical = if self.kind == ReliefKind::Lower || direct.is_none() {
            let colors: Vec<_> = archive.pixels().map(|p| hsv(p.0)).collect();
            self.source_surface(&archive, &colors)
        } else {
            None
        };
        let size = [photo.width() as usize, photo.height() as usize];
        let map = map_archive_to_photo(size, &archive, origin);
        let region = match direct {
            Some(mask) => mask,
            None => recover_same_exposure(&photo, canonical.as_ref()?, map, &colors)?,
        };
        if !check_archive_region(&photo, &archive, origin, &region, 28.0) {
            return None;
        }
        let point = if self.kind == ReliefKind::Lower {
            let [x, y] = canonical?.interior()?.point;
            let point = [x, y].map(|value| value as f64 + 0.5);
            let point = [0, 1].map(|i| (point[i] * map.scale[i] + map.offset[i]) / size[i] as f64);
            // Keep the pin on the archived feature when a change erases its interior in the upload.
            if !check_archive_local_pin(&photo, &archive, origin, &region, point) {
                return None;
            }
            point
        } else {
            let [x, y] = region.interior()?.point;
            [
                (x as f64 + 0.5) / size[0] as f64,
                (y as f64 + 0.5) / size[1] as f64,
            ]
        };
        let mut evidence = encode_source(slot, point, &region, &colors)?;
        evidence.verified_anchor = (self.kind == ReliefKind::Lower).then_some(true);
        Some(evidence)
    }

    fn source_surface(&self, photo: &RgbImage, chroma: &[Hsv]) -> Option<Mask> {
        let subject = photo_foreground(photo, chroma)?;
        let size = subject.size;
        let area = subject.area();
        let grayscale: Vec<_> = photo.pixels().map(|p| luma(p.0)).collect();
        let cap = Mask::from_pixels(
            size,
            chroma.iter().zip(&subject.values).map(|(h, &fg)| {
                let delta = (i16::from(h.h) - i16::from(self.hue) + 90).rem_euclid(180) - 90;
                u8::from(fg != 0 && h.s >= 105 && h.v >= 68 && delta.abs() <= 16)
            }),
        );
        let cap = close(&cap, 1);
        let mut upper = Vec::new();
        components(&cap, |indices| {
            if indices.len() * 1000 >= 55 * area {
                upper.push(mask_for(size, indices));
            }
        });
        let [model_w, model_h] = self.lower.bounds()?.extent();
        let lower_center = self.lower.center()?;
        let upper_center = self.upper.center()?;
        let model_shift = (upper_center[0] - lower_center[0]) / model_w;
        let mut best = None::<(f64, Mask, usize)>;
        for level in [27, 40, 53, 66, 79, 92, 105] {
            let raw = Mask::from_pixels(
                size,
                grayscale
                    .iter()
                    .zip(&subject.values)
                    .map(|(&v, &fg)| u8::from(fg != 0 && v < level)),
            );
            let raw = close(&raw, 2);
            components(&raw, |ids| {
                if ids.len() * 100 < 5 * area || ids.len() * 100 > 55 * area {
                    return;
                }
                let Some(lower) = mask_for(size, ids).filled() else {
                    return;
                };
                let Some(bounds) = lower.bounds() else {
                    return;
                };
                let [w, h] = bounds.extent();
                if !(0.55..=1.55).contains(&(w * model_h / (h * model_w)))
                    || ids.len() * 100 < 59 * lower.area()
                {
                    return;
                }
                let low_score = shape_agreement(&self.lower, &lower);
                if low_score < 0.79 {
                    return;
                }
                let Some([lx, ly]) = lower.center() else {
                    return;
                };
                let mut candidate = None;
                for (index, cap) in upper.iter().enumerate() {
                    let Some([cx, cy]) = cap.center() else {
                        continue;
                    };
                    let Some([cw, _]) = cap.bounds().map(Bounds::extent) else {
                        continue;
                    };
                    let photo_shift = (cx - lx) / w;
                    // The upper anchor shifts relative to the closer lower anchor in a side view.
                    // Loose magnitude bounds accommodate the author assembly's exploded spacing.
                    let same_side = if model_shift.abs() < 0.10 {
                        photo_shift.abs() < 0.14
                    } else {
                        (0.28..=1.95).contains(&(photo_shift / model_shift))
                    };
                    if !same_side {
                        continue;
                    }
                    if !(0.52..=1.49).contains(&(cw / w))
                        || cy >= ly - 0.35 * h
                        || (cx - lx).abs() > 0.40 * w
                    {
                        continue;
                    }
                    let Some(filled) = cap.filled() else {
                        continue;
                    };
                    let upper_score = shape_agreement(&self.upper, &filled);
                    let joint = 0.63 * low_score + 0.37 * upper_score;
                    if upper_score >= 0.66
                        && joint >= 0.79
                        && candidate.is_none_or(|(score, _)| joint > score)
                    {
                        candidate = Some((joint, index));
                    }
                }
                if let Some((fit, index)) = candidate {
                    if best.as_ref().is_none_or(|(value, _, _)| fit > *value) {
                        best = Some((fit, lower, index));
                    }
                }
            });
        }
        let (_, lower, i) = best?;
        let upper = &upper[i];
        if self.kind == ReliefKind::Lower {
            return lower_source_surface(&subject, &lower, chroma, &grayscale);
        }
        let dark = ColumnEdge::new(&lower, false)?;
        let high = ColumnEdge::new(upper, true)?;
        let width = size[0];
        let span = dark.span();
        let seen = Mask::from_pixels(
            size,
            subject.values.iter().enumerate().map(|(i, &fg)| {
                let x = (i % width) as f64;
                let y = (i / width) as f64;
                u8::from(
                    fg != 0
                        && x >= dark.first as f64 - 0.08 * span
                        && x <= dark.last as f64 + 0.08 * span
                        && y <= dark.at(x)
                        && y >= high.at(x)
                        && y >= dark.at(x) - 0.23 * span
                        && chroma[i].s <= 65
                        && grayscale[i] >= 145
                        && lower.values[i] == 0
                        && upper.values[i] == 0,
                )
            }),
        );
        let mut support = vec![0; size[0] * size[1]];
        components(&close(&seen, 1), |region| {
            if region.len() as f64 <= 0.008 * span * span {
                return;
            }
            let touches = region
                .iter()
                .filter(|&&i| (i / width) as f64 >= dark.at((i % width) as f64) - 0.046 * span)
                .count();
            if touches as f64 > 0.002 * span * span {
                for &i in region {
                    if seen.values[i] != 0 {
                        support[i] = 1;
                    }
                }
            }
        });
        let result = Mask {
            size,
            values: support,
        };
        let [spread, _] = result.bounds()?.extent();
        (spread >= 0.58 * span && result.area() as f64 <= 0.18 * span * span).then_some(result)
    }
}

fn map_archive_to_photo(
    [w, h]: [usize; 2],
    archive: &RgbImage,
    origin: DirectOriginMapping,
) -> Map {
    let lens = w.max(h) as f64;
    let ratio = origin.scale * lens / f64::from(archive.width().max(archive.height()));
    Map {
        scale: [ratio; 2],
        offset: [
            w as f64 * 0.5 - f64::from(archive.width()) * ratio * 0.5 + origin.offset[0] * lens,
            h as f64 * 0.5 - f64::from(archive.height()) * ratio * 0.5 + origin.offset[1] * lens,
        ],
    }
}

fn recover_same_exposure(
    photo: &RgbImage,
    canonical: &Mask,
    map: Map,
    chroma: &[Hsv],
) -> Option<Mask> {
    let [w, h] = [photo.width() as usize, photo.height() as usize];
    let mapped = canonical.warp([w, h], map);
    let fg = photo_foreground(photo, chroma)?;
    let actual = Mask::from_pixels(
        [w, h],
        mapped
            .values
            .iter()
            .zip(&fg.values)
            .zip(chroma)
            .map(|((&inside, &foreground), h)| {
                u8::from(inside != 0 && foreground != 0 && h.s <= 67 && h.v >= 142)
            }),
    );
    let count = actual.area();
    (count >= 1000 && count as f64 >= 0.78 * canonical.area() as f64 * map.scale[0] * map.scale[1])
        .then_some(actual)
}

// The original photograph has to show a pale surface after a distinct, continuous
// darker accent below the lower anchor. Paint on the carrier is outside this band.
fn lower_source_surface(
    subject: &Mask,
    anchor: &Mask,
    chroma: &[Hsv],
    grayscale: &[u8],
) -> Option<Mask> {
    let edge = ColumnEdge::new(anchor, true)?;
    let [_, arc_height] = anchor.bounds()?.extent();
    let span = edge.span();
    let [width, height] = subject.size;
    let dark = Mask::from_pixels(
        subject.size,
        subject.values.iter().enumerate().map(|(i, &fg)| {
            let (x, y) = ((i % width) as f64, (i / width) as f64);
            let gap = y - edge.at(x);
            u8::from(
                fg != 0
                    && anchor.values[i] == 0
                    && x >= edge.first as f64
                    && x <= edge.last as f64
                    && (0.025 * arc_height..=0.48 * arc_height).contains(&gap)
                    && chroma[i].s <= 105
                    && grayscale[i] <= 111,
            )
        }),
    );
    let mut accent = None;
    let mut largest = 0;
    components(&close(&dark, 1), |indices| {
        if indices.len() <= largest {
            return;
        }
        let mask = mask_for(subject.size, indices);
        let Some(bounds) = mask.bounds() else {
            return;
        };
        let [w, h] = bounds.extent();
        if w >= 0.56 * span
            && h <= 0.86 * arc_height
            && (indices.len() as f64) <= 0.25 * span * arc_height
            && indices.len() as f64 >= 0.016 * span * arc_height
        {
            largest = indices.len();
            accent = Some(mask);
        }
    });
    let barrier = ColumnEdge::new(&accent?, true)?;
    let seen = Mask::from_pixels(
        subject.size,
        subject.values.iter().enumerate().map(|(i, &fg)| {
            let (x, y) = ((i % width) as f64, (i / width) as f64);
            let gap = y - barrier.at(x);
            u8::from(
                fg != 0
                    && x >= barrier.first as f64
                    && x <= barrier.last as f64
                    && (1.0..=0.33 * arc_height).contains(&gap)
                    && chroma[i].s <= 68
                    && grayscale[i] >= 144,
            )
        }),
    );
    let mut support = vec![0; width * height];
    components(&close(&seen, 1), |region| {
        if region.len() as f64 <= 0.018 * span * arc_height {
            return;
        }
        for &i in region {
            support[i] = seen.values[i];
        }
    });
    let mask = Mask {
        size: subject.size,
        values: support,
    };
    let [w, _] = mask.bounds()?.extent();
    (w >= 0.49 * span && mask.area() as f64 <= 0.37 * span * span).then_some(mask)
}

fn close(mask: &Mask, radius: usize) -> Mask {
    morphology(&morphology(mask, radius, true), radius, false)
}

fn difference(a: [f64; 3], b: [f64; 3]) -> [f64; 3] {
    [0, 1, 2].map(|i| a[i] - b[i])
}

fn dot(a: [f64; 3], b: [f64; 3]) -> f64 {
    a.into_iter().zip(b).map(|(x, y)| x * y).sum()
}

fn cross([x, y, z]: [f64; 3], [a, b, c]: [f64; 3]) -> [f64; 3] {
    [y * c - z * b, z * a - x * c, x * b - y * a]
}

fn unit(v: [f64; 3]) -> Option<[f64; 3]> {
    let norm = dot(v, v).sqrt();
    (norm > 1e-10 && norm.is_finite()).then(|| v.map(|x| x / norm))
}

fn canonical_camera(vertices: &[[f32; 3]], forward: [f64; 3]) -> Option<LockedAssemblyCamera> {
    // A slight pitch separates depth ties in horizontal trim while retaining the physical front.
    let (rise, flat) = 0.04_f64.sin_cos();
    let toward = [forward[0] * flat, forward[1] * flat, rise];
    let right = unit(cross(WORLD_UP, toward))?;
    let vertical = cross(toward, right);
    let basis = [right, vertical, toward];
    let mut lo = [f64::INFINITY; 3];
    let mut hi = [f64::NEG_INFINITY; 3];
    for v in vertices {
        for i in 0..3 {
            let coordinate = dot(v.map(f64::from), basis[i]);
            lo[i] = lo[i].min(coordinate);
            hi[i] = hi[i].max(coordinate);
        }
    }
    let extent = (0..3).map(|i| hi[i] - lo[i]).fold(0., f64::max);
    if !extent.is_finite() || extent <= 1e-8 {
        return None;
    }
    let scale = [1.7 / extent, 1.7 / extent, -1. / extent];
    let mut m = [0.; 16];
    for row in 0..3 {
        for col in 0..3 {
            m[col * 4 + row] = basis[row][col] * scale[row];
        }
        m[12 + row] = -(hi[row] + lo[row]) * 0.5 * scale[row];
    }
    m[15] = 1.;
    Some(LockedAssemblyCamera {
        clip_from_world: m,
        width: CANONICAL_SIDE,
        height: CANONICAL_SIDE,
    })
}

fn in_screen(camera: &LockedAssemblyCamera, point: [f64; 3]) -> [f64; 2] {
    let m = camera.clip_from_world;
    let clip =
        [0, 1].map(|i| m[i] * point[0] + m[i + 4] * point[1] + m[i + 8] * point[2] + m[i + 12]);
    [
        (clip[0] + 1.) * camera.width as f64 * 0.5,
        (1. - clip[1]) * camera.height as f64 * 0.5,
    ]
}

struct ColumnEdge {
    first: usize,
    last: usize,
    columns: Vec<f64>,
}

impl ColumnEdge {
    fn new(mask: &Mask, bottom: bool) -> Option<Self> {
        let [w, _] = mask.size;
        let mut support = vec![None; w];
        for [x, y] in mask.points() {
            if bottom || support[x].is_none() {
                support[x] = Some(y);
            }
        }
        let anchors: Vec<_> = support
            .iter()
            .enumerate()
            .filter_map(|(x, &y)| y.map(|y| (x, y)))
            .collect();
        if anchors.len() < 4 {
            return None;
        }
        let &(first, initial) = anchors.first()?;
        let &(last, final_y) = anchors.last()?;
        let mut columns = vec![initial as f64; w];
        for adjacent in anchors.windows(2) {
            let [(x1, y1), (x2, y2)] = [adjacent[0], adjacent[1]];
            for (delta, out) in columns[x1..x2].iter_mut().enumerate() {
                let t = delta as f64 / (x2 - x1) as f64;
                *out = y1 as f64 * (1. - t) + y2 as f64 * t;
            }
        }
        columns[last..].fill(final_y as f64);
        Some(Self {
            first,
            last,
            columns,
        })
    }

    fn span(&self) -> f64 {
        (self.last - self.first) as f64
    }

    fn at(&self, x: f64) -> f64 {
        self.columns[x.round().clamp(self.first as f64, self.last as f64) as usize]
    }
}

fn shape_agreement(a: &Mask, b: &Mask) -> f64 {
    let established = normalized_overlap(a, b, false).unwrap_or_default();
    if established < 0.66 || established > 0.92 {
        return established;
    }
    let Some((a_box, b_box)) = a.bounds().zip(b.bounds()) else {
        return established;
    };
    let reference_frame = Bounds {
        left: 8,
        top: 8,
        right: 88,
        bottom: 88,
    };
    let ref_image = a.warp([96, 96], Map::between(a_box, reference_frame));
    let reference = ref_image.points().collect::<Vec<_>>();
    let sample = b.warp([96, 96], Map::between(b_box, reference_frame));
    let sample_area = sample.area();
    let mut best = established;
    // Coarse axis stretch and shear in normalized silhouette space. No photo-space
    // location or colors participate in the anchor's outline agreement.
    for scale in [0.94, 1.0, 1.06] {
        for shear in [-0.10, 0., 0.10] {
            for y_offset in [-3., 0., 3.] {
                let overlap = reference
                    .iter()
                    .filter(|&&[x, y]| {
                        let u = (x as f64 - 48.) * scale + 48.;
                        let v =
                            (y as f64 - 48.) * scale + shear * (x as f64 - 48.) + 48. + y_offset;
                        sample.get([u, v]) != 0
                    })
                    .count();
                let union = sample_area + reference.len() - overlap;
                best = best.max(overlap as f64 / union.max(1) as f64);
            }
        }
    }
    best
}

fn encode_source(
    slot: usize,
    point: [f64; 2],
    region: &Mask,
    chroma: &[Hsv],
) -> Option<BracketReliefSource> {
    let size = region.size;
    let [w, h] = size;
    let radius = (SOURCE_POINT_TOLERANCE * w.min(h) as f64).ceil() as usize;
    let window = region.bounds()?.expanded(radius, size);
    let width = window.right - window.left;
    let height = window.bottom - window.top;
    let mut bits = vec![0u8; (width * height).div_ceil(8)];
    if bits.len() > 36_000 {
        return None;
    }
    let mut distance: Vec<_> = region
        .values
        .iter()
        .enumerate()
        .map(|(i, &x)| {
            if x == 0 {
                u16::MAX / 2
            } else if chroma[i].s <= 110 && chroma[i].v >= 95 {
                0
            } else {
                u16::MAX / 2
            }
        })
        .collect();
    for y in 1..h - 1 {
        for x in 1..w - 1 {
            let i = y * w + x;
            distance[i] = distance[i]
                .min(distance[i - 1] + 10)
                .min(distance[i - w] + 10)
                .min(distance[i - w - 1] + 14)
                .min(distance[i - w + 1] + 14);
        }
    }
    for y in (1..h - 1).rev() {
        for x in (1..w - 1).rev() {
            let i = y * w + x;
            distance[i] = distance[i]
                .min(distance[i + 1] + 10)
                .min(distance[i + w] + 10)
                .min(distance[i + w + 1] + 14)
                .min(distance[i + w - 1] + 14);
        }
    }
    for y in window.top..window.bottom {
        for x in window.left..window.right {
            let i = y * w + x;
            if usize::from(distance[i]) <= radius * 10 && chroma[i].s <= 110 && chroma[i].v >= 95 {
                let bit = (y - window.top) * width + x - window.left;
                bits[bit >> 3] |= 1 << (bit & 7);
            }
        }
    }
    Some(BracketReliefSource {
        image: slot,
        point,
        size,
        bounds: [window.left, window.top, width, height],
        compatible_mask: STANDARD.encode(bits),
        verified_anchor: None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::{Path, PathBuf};

    fn words(path: &Path) -> Vec<u32> {
        std::fs::read(path)
            .unwrap()
            .chunks_exact(4)
            .map(|x| u32::from_le_bytes(x.try_into().unwrap()))
            .collect()
    }

    fn lock(path: &Path, name: &str) -> LockedAssemblyCamera {
        let path = path.join(format!("{name}-camera.f64"));
        let bytes = std::fs::read(path).unwrap();
        let v: Vec<_> = bytes
            .chunks_exact(8)
            .map(|x| f64::from_le_bytes(x.try_into().unwrap()))
            .collect();
        LockedAssemblyCamera {
            clip_from_world: v[..16].try_into().unwrap(),
            width: v[16] as usize,
            height: v[17] as usize,
        }
    }

    #[test]
    #[ignore = "requires real raw images, recorded viewport and independent scoring files"]
    fn real_white_bracket_respects_view_and_independent_photo_mask() {
        let d = PathBuf::from(std::env::var_os("CYM_BRACKET_FIXTURES").unwrap());
        let photos_dir = d.clone();
        let gallery_dir = PathBuf::from(std::env::var_os("CYM_BRACKET_GALLERY").unwrap());
        let gallery: Vec<_> = (0..4)
            .map(|i| {
                image::open(gallery_dir.join(format!("author-{i}.png")))
                    .unwrap()
                    .into_rgb8()
            })
            .collect();
        let vertices: Vec<_> = words(&d.join("assembled-vertices.f32"))
            .chunks_exact(3)
            .map(|v| {
                [
                    f32::from_bits(v[0]),
                    f32::from_bits(v[1]),
                    f32::from_bits(v[2]),
                ]
            })
            .collect();
        let faces: Vec<_> = words(&d.join("assembled-faces.u32"))
            .chunks_exact(3)
            .map(|v| [v[0], v[1], v[2]])
            .collect();
        let owners = words(&d.join("assembled-owners.u32"));
        let anchors: Vec<_> = [
            (4, [254, 198, 0]),
            (6, [0, 128, 0]),
            (8, [254, 198, 0]),
            (10, [254, 198, 0]),
            (12, [232, 175, 207]),
            (14, [232, 175, 207]),
            (16, [0, 0, 0]),
            (18, [0, 128, 0]),
            (20, [0, 128, 0]),
        ]
        .into_iter()
        .map(|(owner_id, rgb)| AssemblyAnchor { owner_id, rgb })
        .collect();
        let assemble = |camera: LockedAssemblyCamera| BracketAssembly {
            vertices: &vertices,
            faces: &faces,
            owners: &owners,
            anchors: &anchors,
            active: 0..55426,
            camera,
        };
        let photo = |n: usize| {
            (
                1,
                image::ImageReader::open(photos_dir.join(format!("{n}.png")))
                    .unwrap()
                    .with_guessed_format()
                    .unwrap()
                    .decode()
                    .unwrap()
                    .into_rgb8(),
                false,
            )
        };
        for (name, n) in [("front", 2), ("oblique", 1), ("oblique", 5)] {
            let proof = find_bracket_relief(assemble(lock(&d, name)), &[photo(n)], &gallery)
                .unwrap_or_else(|| panic!("expected {name} photo {n}"));
            let expected = words(&d.join(format!("positive-{name}-reference.u32")));
            assert!(proof.faces.len() <= MAX_VISIBLE_FACES);
            assert_eq!(proof.sources[0].image, 1);
            assert!(proof.sources[0].compatible_mask.len() < 24_000);
            let shared = proof
                .faces
                .iter()
                .filter(|face| expected.binary_search(face).is_ok())
                .count();
            assert!(shared * 100 >= expected.len() * 96);
            let truth = image::open(d.join(format!("mask-{n}.png")))
                .unwrap()
                .into_luma8();
            let source = &proof.sources[0];
            let x = (source.point[0] * f64::from(truth.width())) as u32;
            let y = (source.point[1] * f64::from(truth.height())) as u32;
            eprintln!(
                "{name}-{n} faces {} photo {:?}",
                proof.faces.len(),
                source.point
            );
            assert_ne!(truth.get_pixel(x, y).0[0], 0);
        }
        let mut reflected = photo(2);
        reflected.1 = image::imageops::flip_horizontal(&reflected.1);
        let frontal = find_bracket_relief(assemble(lock(&d, "front")), &[photo(2)], &gallery)
            .expect("front geometry and photo");
        for photos in [&[][..], &[reflected], &[photo(3)]] {
            let unverified = find_bracket_relief(assemble(lock(&d, "front")), photos, &gallery)
                .expect("the same upper geometry without a usable source");
            assert_eq!(unverified.faces, frontal.faces);
            assert!(unverified.sources.is_empty());
        }
        let duplicate_gallery_crop = vec![photo(1), (2, photo(5).1, false)];
        let grouped = find_bracket_relief(
            assemble(lock(&d, "oblique")),
            &duplicate_gallery_crop,
            &gallery,
        )
        .expect("same-exposure recrop does not duplicate the geometry");
        assert_eq!(
            grouped
                .sources
                .iter()
                .map(|source| source.image)
                .collect::<Vec<_>>(),
            [1, 2]
        );
        assert_eq!(
            grouped.faces.iter().filter(|&&face| face < 55426).count(),
            grouped.faces.len()
        );
        for (name, n) in [
            ("oblique", 4),
            ("rear-lock", 2),
            ("oblique", 2),
            ("front", 1),
        ] {
            assert!(
                find_bracket_relief(assemble(lock(&d, name)), &[photo(n)], &gallery)
                    .is_none_or(|proof| proof.sources.is_empty()),
                "false match {name} {n}"
            );
        }
    }
    #[test]
    #[ignore = "requires original P6 assembly, photo and independently marked locked-view fixtures"]
    fn real_chin_preserves_exact_owner_and_requires_a_visible_white_source() {
        let d = PathBuf::from(std::env::var_os("CYM_CHIN_FIXTURES").unwrap());
        let gallery_path = PathBuf::from(std::env::var_os("CYM_BRACKET_GALLERY").unwrap());
        let gallery = (0..4)
            .map(|i| {
                image::open(gallery_path.join(format!("author-{i}.png")))
                    .unwrap()
                    .into_rgb8()
            })
            .collect::<Vec<_>>();
        let vertices = words(&d.join("assembled-vertices.f32"))
            .chunks_exact(3)
            .map(|v| {
                [
                    f32::from_bits(v[0]),
                    f32::from_bits(v[1]),
                    f32::from_bits(v[2]),
                ]
            })
            .collect::<Vec<_>>();
        let faces = words(&d.join("assembled-faces.u32"))
            .chunks_exact(3)
            .map(|v| [v[0], v[1], v[2]])
            .collect::<Vec<_>>();
        let owners = words(&d.join("assembled-owners.u32"));
        let anchors = [
            (4, [254, 198, 0]),
            (6, [0, 128, 0]),
            (8, [254, 198, 0]),
            (10, [254, 198, 0]),
            (12, [232, 175, 207]),
            (14, [232, 175, 207]),
            (16, [0, 0, 0]),
            (18, [0, 128, 0]),
            (20, [0, 128, 0]),
        ]
        .into_iter()
        .map(|(owner_id, rgb)| AssemblyAnchor { owner_id, rgb })
        .collect::<Vec<_>>();
        let photo = |file: &str| image::open(d.join(file)).unwrap().into_rgb8();
        let run_image = |name: &str, image: RgbImage| {
            find_chin_relief(
                BracketAssembly {
                    vertices: &vertices,
                    faces: &faces,
                    owners: &owners,
                    anchors: &anchors,
                    active: 0..55426,
                    camera: lock(&d, name),
                },
                &[(1, image, false)],
                &gallery,
            )
        };
        let run = |name: &str, file: &str| run_image(name, photo(file));
        for (name, n) in [("front", 2), ("oblique", 1), ("oblique", 5)] {
            let proof = run(name, &format!("{n}.png")).unwrap_or_else(|| {
                panic!("expected independently witnessed chin on {name} photo {n}")
            });
            assert_eq!(proof.kind, ReliefKind::Lower);
            assert!(proof.faces.iter().all(|&id| owners[id as usize] == 2));
            let mut truth = words(&d.join("chin-independent-scores.u32"));
            truth.sort_unstable();
            let hit = words(&d.join(format!("{name}-first-hit.u32")));
            let (intersection, union) = hit.into_iter().fold((0usize, 0usize), |(i, u), hit| {
                if hit == u32::MAX {
                    return (i, u);
                }
                let a = proof.faces.binary_search(&hit).is_ok();
                let b = truth.binary_search(&hit).is_ok();
                (i + usize::from(a && b), u + usize::from(a || b))
            });
            eprintln!(
                "chin {name} photo {n}: {} faces, visible IoU {:.3}",
                proof.faces.len(),
                intersection as f64 / union as f64
            );
            assert!(union > 1000 && 100 * intersection >= 60 * union);
            let mask = image::open(d.join(format!("chin-mask-{n}.png")))
                .unwrap()
                .into_luma8();
            let [x, y] = proof.sources[0].point;
            eprintln!("locked source point: [{x:.4}, {y:.4}]");
            if n == 1 || n == 2 {
                assert_eq!(proof.sources[0].verified_anchor, Some(true));
            }
            assert_ne!(
                mask.get_pixel(
                    (x * mask.width() as f64) as u32,
                    (y * mask.height() as f64) as u32
                )
                .0[0],
                0
            );
        }
        let oblique = run("oblique", "1.png").expect("oblique geometry and photo");
        let mut patched = photo("1.png");
        let [x, y] = oblique.sources[0].point;
        let (width, height) = patched.dimensions();
        let (cx, cy) = (x * f64::from(width), y * f64::from(height));
        let radius = 0.02 * f64::from(width.min(height));
        for (x, y, pixel) in patched.enumerate_pixels_mut() {
            if (f64::from(x) - cx).hypot(f64::from(y) - cy) <= radius {
                *pixel = image::Rgb([69; 3]);
            }
        }
        let obscured = run_image("oblique", patched).expect("locked geometry still exists");
        assert_eq!(obscured.faces, oblique.faces);
        assert!(obscured.sources.is_empty());
        let frontal = run("front", "2.png").expect("front geometry and photo");
        for image in ["3.png", "white-chin-occluded.png", "1.png"] {
            let unverified =
                run("front", image).expect("the same lower geometry without a usable source");
            assert_eq!(unverified.faces, frontal.faces);
            assert!(unverified.sources.is_empty());
        }
        assert!(run("rear-lock", "2.png").is_none());
        assert!(run("oblique", "2.png").is_none_or(|proof| proof.sources.is_empty()));
    }
}
