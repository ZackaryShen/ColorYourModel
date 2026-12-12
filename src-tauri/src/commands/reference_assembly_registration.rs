use base64::{engine::general_purpose::STANDARD, Engine};
use image::{imageops, RgbImage};
use rayon::prelude::*;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::fmt;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum PhotoParity {
    Direct,
    Reflected,
    Unknown,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct AssemblyAnchor {
    pub owner_id: u32,
    pub rgb: [u8; 3],
}

#[derive(Debug, PartialEq, Eq)]
pub(crate) enum RegistrationError {
    InvalidMesh,
    InvalidOwners,
    InvalidAnchors,
    TargetAnchor,
}

#[derive(Clone, Debug)]
pub(crate) struct AssemblyCrop {
    pub owner_id: u32,
    /// Normalized x/y centers in the full photograph.
    pub point: [f64; 2],
    pub rgb: [u8; 3],
    /// Normalized half-open bounds of the observed color component.
    pub bounds: [f64; 4],
    pub overlap: f64,
    pub pose_margin: f64,
    pub stability: f64,
    pub source_region: AssemblySourceRegion,
}

#[derive(Clone, Debug, Serialize)]
pub(crate) struct AssemblySourceRegion {
    size: [usize; 2],
    bounds: [usize; 4],
    mask: String,
}

pub(crate) struct PhotoRegistration {
    pub toward_camera: [f64; 2],
    pub parts: Vec<AssemblyCrop>,
    pub side_crop_overlap: Option<f64>,
}

#[derive(Clone, Copy)]
pub(super) struct SideCrop {
    pub owner_id: u32,
    pub point: [f64; 2],
    pub bounds: [f64; 4],
}

const RASTER_SIZE: Size = Size {
    width: 450,
    height: 390,
};
const PHOTO_SIDE: u32 = 380;
const MIN_OVERLAP: f64 = 0.30;
const MIN_ORIENTATION_MARGIN: f64 = 0.03;
const MIN_LOCAL_MARGIN: f64 = 0.10;
const POSE_BAND: f64 = 0.035;
const MIN_STABLE_OVERLAP: f64 = 0.20;
const MIN_STABILITY: f64 = 0.60;
const MAX_PLAUSIBLE_POSES: usize = 20;
const CLOSE_PAIR_SCORE_BAND: f64 = 0.025;

impl fmt::Display for RegistrationError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::InvalidMesh => "Invalid assembled mesh",
            Self::InvalidOwners => "Invalid assembled owner scope",
            Self::InvalidAnchors => "Incomplete independent assembly anchors",
            Self::TargetAnchor => "An editable target cannot supply its own material anchor",
        })
    }
}

impl std::error::Error for RegistrationError {}

/// An upright, direct photograph of the original assembly is required. A photo's
/// source and parity belong to the caller; the bank compares camera poses.
pub(crate) struct AssemblyRegistration<'a> {
    targets: Vec<(u32, u16)>,
    materials: Vec<[u8; 3]>,
    label_materials: Vec<Option<usize>>,
    views: Vec<RenderedView>,
    mesh: (&'a [[f32; 3]], &'a [[u32; 3]]),
    dense_faces: Vec<u16>,
}

impl<'a> AssemblyRegistration<'a> {
    /// Build the neutral z-buffer bank from the original Z-up assembly.
    /// Owner labels are source object IDs, independent of rendered UI ordinals.
    pub(crate) fn new(
        vertices: &'a [[f32; 3]],
        faces: &'a [[u32; 3]],
        face_owners: &[u32],
        target_owners: &[u32],
        anchors: &[AssemblyAnchor],
    ) -> Result<Self, RegistrationError> {
        if vertices.is_empty()
            || faces.is_empty()
            || faces.len() != face_owners.len()
            || vertices.iter().flatten().any(|v| !v.is_finite())
            || faces
                .iter()
                .flatten()
                .any(|&v| v as usize >= vertices.len())
        {
            return Err(RegistrationError::InvalidMesh);
        }

        let owners: BTreeSet<_> = face_owners.iter().copied().collect();
        let target_set: BTreeSet<_> = target_owners.iter().copied().collect();
        if owners.contains(&0)
            || owners.len() > u16::MAX as usize
            || target_set.is_empty()
            || target_set.len() != target_owners.len()
            || !target_set.is_subset(&owners)
        {
            return Err(RegistrationError::InvalidOwners);
        }
        let labels: BTreeMap<_, _> = owners.into_iter().zip(1..).collect();
        let targets = target_owners
            .iter()
            .map(|&owner| (owner, labels[&owner]))
            .collect();
        let dense_faces: Vec<_> = face_owners.iter().map(|owner| labels[owner]).collect();

        let mut materials = Vec::new();
        let mut label_materials = vec![None; labels.len() + 1];
        for anchor in anchors {
            if target_set.contains(&anchor.owner_id) {
                return Err(RegistrationError::TargetAnchor);
            }
            let Some(&label) = labels.get(&anchor.owner_id) else {
                return Err(RegistrationError::InvalidAnchors);
            };
            if label_materials[label as usize].is_some() {
                return Err(RegistrationError::InvalidAnchors);
            }
            let material = materials
                .iter()
                .position(|rgb| rgb == &anchor.rgb)
                .unwrap_or_else(|| {
                    materials.push(anchor.rgb);
                    materials.len() - 1
                });
            label_materials[label as usize] = Some(material);
        }
        if materials.len() < 2 {
            return Err(RegistrationError::InvalidAnchors);
        }

        let views = registration_angles()
            .par_iter()
            .filter_map(|&(yaw, pitch)| render_view(vertices, faces, &dense_faces, yaw, pitch))
            .collect();
        Ok(Self {
            targets,
            materials,
            label_materials,
            views,
            mesh: (vertices, faces),
            dense_faces,
        })
    }

    #[cfg(test)]
    pub(crate) fn match_photo(&self, photo: &RgbImage, parity: PhotoParity) -> Vec<AssemblyCrop> {
        self.register_photo(photo, parity, None, false, false)
            .map_or_else(Vec::new, |proof| proof.parts)
    }

    pub(crate) fn register_photo(
        &self,
        photo: &RgbImage,
        parity: PhotoParity,
        side_crop: Option<SideCrop>,
        allow_whole_fallbacks: bool,
        archived_direct: bool,
    ) -> Option<PhotoRegistration> {
        if parity != PhotoParity::Direct || photo.width().min(photo.height()) < 16 {
            return None;
        }
        let prepared = PreparedPhoto::new(photo, &self.materials);
        let Some(bounds) = Bounds::from_mask(&prepared.occupied, prepared.size) else {
            return None;
        };
        let mut poses: Vec<_> = self
            .views
            .par_iter()
            .filter_map(|view| fit_pose(view, &prepared, bounds, &self.label_materials))
            .collect();
        poses.sort_by(|a, b| b.score.total_cmp(&a.score));
        let Some(best) = poses.first() else {
            return None;
        };
        let Some(rival) = poses
            .iter()
            .find(|r| angular_distance(r.view.yaw, best.view.yaw) >= 35)
        else {
            return None;
        };
        let pose_margin = best.score - rival.score;
        if !can_locate_view(best.score, pose_margin, best.supported_materials) {
            if archived_direct {
                let single = self.archive_visible_side(photo, &prepared, &poses, pose_margin);
                if single.is_some() {
                    return single;
                }
            }
            return allow_whole_fallbacks
                .then(|| self.register_close_pair(photo, &prepared, bounds, best))
                .flatten();
        }
        let yaw = f64::from(best.view.yaw).to_radians();
        let toward_camera = [yaw.sin(), -yaw.cos()];
        let side_crop_overlap = side_crop.and_then(|crop| {
            let &(_, label) = self.targets.iter().find(|&&(id, _)| id == crop.owner_id)?;
            stable_side_crop(&poses, prepared.size, label, crop)
        });
        // A strong silhouette plus one swatch can rule out the opposite view.
        // Locating an individual part still needs two independent material cues.
        if best.supported_materials < 2 {
            return Some(PhotoRegistration {
                toward_camera,
                parts: Vec::new(),
                side_crop_overlap,
            });
        }
        let plausible: Vec<_> = poses
            .iter()
            .take(MAX_PLAUSIBLE_POSES)
            .take_while(|p| p.score >= best.score - POSE_BAND)
            .map(|p| p.warp(prepared.size))
            .collect();
        // The owner comes from the projection; scan all hues for the visible pixels.
        let regions = chromatic_regions(&prepared.hsv, prepared.size);

        let claims = self
            .targets
            .iter()
            .filter_map(|&(owner, label)| {
                corroborated_crop(
                    photo,
                    prepared.size,
                    owner,
                    label,
                    &regions,
                    &plausible,
                    pose_margin,
                )
            })
            .collect();
        let mut parts = distinct_claims(claims);
        if parts.is_empty() && allow_whole_fallbacks {
            if let &[(owner, label)] = self.targets.as_slice() {
                parts.extend(corroborated_dark_crop(
                    photo,
                    &prepared,
                    owner,
                    label,
                    &plausible,
                    pose_margin,
                ));
            }
        }
        Some(PhotoRegistration {
            toward_camera,
            parts,
            side_crop_overlap,
        })
    }

    fn archive_visible_side(
        &self,
        image: &RgbImage,
        photo: &PreparedPhoto,
        poses: &[Pose<'_>],
        margin: f64,
    ) -> Option<PhotoRegistration> {
        let best = poses.first()?;
        // Archive authentication establishes handedness. An independent pose and
        // at least four neighboring swatches must still locate a single visible part.
        if self.targets.len() != 2 || best.supported_materials < 4 || margin < 0.02 {
            return None;
        }
        let near: Vec<_> = poses
            .iter()
            .take_while(|p| p.score >= best.score - CLOSE_PAIR_SCORE_BAND)
            .filter(|p| {
                angular_distance(p.view.yaw, best.view.yaw) <= 20 && p.supported_materials >= 4
            })
            .map(|p| p.warp(photo.size))
            .collect();
        if near.len() < 2 {
            return None;
        }
        let regions = chromatic_regions(&photo.hsv, photo.size);
        let parts = distinct_claims(
            self.targets
                .iter()
                .filter_map(|&(owner, label)| {
                    corroborated_crop(image, photo.size, owner, label, &regions, &near, margin)
                })
                .collect(),
        );
        if parts.len() != 1 {
            return None;
        }
        let yaw = f64::from(best.view.yaw).to_radians();
        Some(PhotoRegistration {
            toward_camera: [yaw.sin(), -yaw.cos()],
            parts,
            side_crop_overlap: None,
        })
    }

    pub(super) fn register_archived_side(
        &self,
        image: &RgbImage,
        archive: &RgbImage,
        scale: f64,
        offset: [f64; 2],
    ) -> Option<PhotoRegistration> {
        let matched = self.register_photo(archive, PhotoParity::Direct, None, false, true)?;
        let [part] = matched.parts.as_slice() else {
            return None;
        };
        let source = &part.source_region;
        let mask = STANDARD.decode(&source.mask).ok()?;
        let [left, top, width, height] = source.bounds;
        let prepared = PreparedPhoto::new(image, &[]);
        let size = prepared.size;
        let old_side = source.size[0].max(source.size[1]) as f64;
        let new_side = size.width.max(size.height) as f64;
        let archive_axis = |axis: usize, pixels: usize| {
            let center = (pixels - 1) as f64 * 0.5;
            let origin = (source.size[axis] - 1) as f64 * 0.5;
            (0..pixels)
                .map(|pixel| {
                    let normalized = (pixel as f64 - center) / new_side;
                    ((normalized - offset[axis]) * old_side / scale + origin).round() as isize
                })
                .collect::<Vec<_>>()
        };
        let columns = archive_axis(0, size.width);
        let rows = archive_axis(1, size.height);
        let color = hsv(part.rgb);
        let mut observed = vec![0; size.len()];
        let mut pixels = Vec::new();
        for (i, pixel) in prepared.hsv.iter().enumerate() {
            let x = columns[i % size.width] - left as isize;
            let y = rows[i / size.width] - top as isize;
            if !(0..width as isize).contains(&x) || !(0..height as isize).contains(&y) {
                continue;
            }
            let bit = y as usize * width + x as usize;
            if mask[bit >> 3] & (1 << (bit & 7)) != 0
                && hue_distance(color.h, pixel.h) <= 9.0
                && pixel.s >= 53.0
                && pixel.v >= 56.0
            {
                pixels.push(i);
                observed[i] = 1;
            }
        }
        // A matching exposure is insufficient if the user hid or repainted the local region.
        let expected_area: u32 = mask.iter().map(|byte| byte.count_ones()).sum();
        let expected_area = f64::from(expected_area) * (scale * new_side / old_side).powi(2);
        if (pixels.len() as f64) < expected_area * (2.0 / 3.0) {
            return None;
        }
        let part = assembly_crop(
            image,
            size,
            part.owner_id,
            &pixels,
            &observed,
            [part.overlap, part.pose_margin, part.stability],
        )?;
        Some(PhotoRegistration {
            toward_camera: matched.toward_camera,
            parts: vec![part],
            side_crop_overlap: None,
        })
    }

    fn register_close_pair(
        &self,
        photo: &RgbImage,
        prepared: &PreparedPhoto,
        bounds: Bounds,
        best_orthographic: &Pose<'_>,
    ) -> Option<PhotoRegistration> {
        let &[first, second] = self.targets.as_slice() else {
            return None;
        };
        if best_orthographic.supported_materials < 2 {
            return None;
        }
        let regions = hue_regions(&prepared.hsv, prepared.size, 16.0, 70.0);
        if regions.len() < 2 {
            return None;
        }
        let centers: Vec<_> = regions
            .iter()
            .map(|region| center_of_pixels(&region.members, prepared.size))
            .collect();
        let hues: Vec<_> = regions
            .iter()
            .map(|region| region_hue(region, &prepared.hsv))
            .collect();
        let (vertices, faces) = self.mesh;
        let lenses = close_pair_lenses(vertices);
        // Drop each raster after scoring. Only views with paired evidence require a retained projection.
        let candidates: Vec<_> = registration_angles()
            .into_par_iter()
            .flat_map_iter(|(yaw, pitch)| lenses.into_iter().map(move |lens| (yaw, pitch, lens)))
            .filter_map(|(yaw, pitch, lens)| {
                let view = render_assembly_view(
                    vertices,
                    faces,
                    &self.dense_faces,
                    yaw,
                    pitch,
                    Some(lens),
                )?;
                let pose = fit_pose(&view, prepared, bounds, &self.label_materials)?;
                if pose.supported_materials < 2
                    || pose.score < best_orthographic.score - CLOSE_PAIR_SCORE_BAND
                {
                    return None;
                }
                let pair = match_close_pair(
                    &pose,
                    prepared,
                    [first.1, second.1],
                    &regions,
                    &centers,
                    &hues,
                );
                Some((pose.score, pair))
            })
            .collect();
        let score = candidates
            .iter()
            .map(|(score, _)| *score)
            .fold(best_orthographic.score, f64::max);
        let mut pairs: Vec<_> = candidates
            .into_iter()
            .filter(|(raw, _)| *raw >= score - CLOSE_PAIR_SCORE_BAND)
            .filter_map(|(_, pair)| pair)
            .collect();
        pairs.sort_by(|a, b| b.rank.total_cmp(&a.rank));
        let best = pairs.first()?;
        if pairs.len() < 2
            || pairs.iter().any(|pair| {
                pair.indices != best.indices || angular_distance(pair.yaw, best.yaw) > 20
            })
        {
            return None;
        }
        let mut parts = Vec::with_capacity(2);
        for (index, (owner, label)) in [first, second].into_iter().enumerate() {
            let common: Vec<_> = regions[best.indices[index]]
                .members
                .iter()
                .copied()
                .filter(|&pixel| pairs.iter().all(|pair| pair.labels[pixel] == label))
                .collect();
            let bright = bright_interior_mask(&prepared.hsv, prepared.size, &common)?;
            let pixels = bright
                .iter()
                .enumerate()
                .filter_map(|(i, &v)| (v != 0).then_some(i))
                .collect::<Vec<_>>();
            parts.push(assembly_crop(
                photo,
                prepared.size,
                owner,
                &pixels,
                &bright,
                [best.overlaps[index], 0.0, 1.0],
            )?);
        }
        let yaw = f64::from(best.yaw).to_radians();
        Some(PhotoRegistration {
            toward_camera: [yaw.sin(), -yaw.cos()],
            parts,
            side_crop_overlap: None,
        })
    }
}

fn registration_angles() -> Vec<(i32, i32)> {
    (-180..180)
        .step_by(10)
        .flat_map(|yaw| {
            [4, 12, 20, 28, 36]
                .into_iter()
                .map(move |pitch| (yaw, pitch))
        })
        .collect()
}

fn can_locate_view(score: f64, margin: f64, supported_materials: usize) -> bool {
    match supported_materials {
        0 => false,
        1 => score >= 0.69 && margin >= 0.12,
        _ => margin >= MIN_ORIENTATION_MARGIN,
    }
}

fn stable_side_crop(poses: &[Pose<'_>], size: Size, label: u16, crop: SideCrop) -> Option<f64> {
    let best = poses.first()?;
    // The two neighboring views may be off by one bank step. Require the photo's
    // whole crop and its exact sample to agree with the same owner at both poses.
    let mut overlaps = poses
        .iter()
        .take(MAX_PLAUSIBLE_POSES)
        .take_while(|pose| pose.score >= best.score - 0.045)
        .filter(|pose| angular_distance(pose.view.yaw, best.view.yaw) <= 20)
        .filter_map(|pose| side_crop_overlap(&pose.warp(size), size, label, crop))
        .collect::<Vec<_>>();
    overlaps.sort_by(|a, b| b.total_cmp(a));
    overlaps.get(1).copied()
}

fn side_crop_overlap(labels: &[u16], size: Size, label: u16, crop: SideCrop) -> Option<f64> {
    let [x, y] = [
        (crop.point[0] * size.width.saturating_sub(1) as f64).round() as usize,
        (crop.point[1] * size.height.saturating_sub(1) as f64).round() as usize,
    ];
    if x == 0 || y == 0 || x + 1 >= size.width || y + 1 >= size.height {
        return None;
    }
    let support = (y - 1..=y + 1)
        .flat_map(|row| &labels[row * size.width + x - 1..=row * size.width + x + 1])
        .filter(|&&owner| owner == label)
        .count();
    if labels[y * size.width + x] != label || support < 5 {
        return None;
    }
    let [left, top, right, bottom] = std::array::from_fn(|i| {
        let dimension = if i % 2 == 0 { size.width } else { size.height };
        (crop.bounds[i] * dimension as f64).round() as usize
    });
    let common = (top..bottom)
        .flat_map(|row| &labels[row * size.width + left..row * size.width + right])
        .filter(|&&owner| owner == label)
        .count();
    let projected = labels.iter().filter(|&&owner| owner == label).count();
    let area = (right - left) * (bottom - top);
    let overlap = ratio(common, area + projected - common);
    (overlap >= MIN_OVERLAP && common * 2 >= area).then_some(overlap)
}

// One visible patch cannot serve as the witness for two distinct objects.
fn distinct_claims(claims: Vec<(usize, AssemblyCrop)>) -> Vec<AssemblyCrop> {
    let mut counts = BTreeMap::new();
    for (index, _) in &claims {
        *counts.entry(*index).or_insert(0usize) += 1;
    }
    claims
        .into_iter()
        .filter_map(|(index, crop)| (counts[&index] == 1).then_some(crop))
        .collect()
}

#[derive(Clone, Copy)]
pub(super) struct Size {
    pub(super) width: usize,
    pub(super) height: usize,
}

impl Size {
    fn len(self) -> usize {
        self.width * self.height
    }
}

#[derive(Clone, Copy)]
struct Bounds {
    left: usize,
    top: usize,
    right: usize,
    bottom: usize,
}

impl Bounds {
    fn width(self) -> usize {
        self.right - self.left
    }

    fn height(self) -> usize {
        self.bottom - self.top
    }

    fn from_mask<T: Copy + Default + PartialEq>(mask: &[T], size: Size) -> Option<Self> {
        Self::from_indices(
            mask.iter()
                .enumerate()
                .filter_map(|(i, &v)| (v != T::default()).then_some(i)),
            size,
        )
    }

    fn from_indices(indices: impl IntoIterator<Item = usize>, size: Size) -> Option<Self> {
        let mut out = Self {
            left: size.width,
            top: size.height,
            right: 0,
            bottom: 0,
        };
        for i in indices {
            let x = i % size.width;
            let y = i / size.width;
            out.left = out.left.min(x);
            out.top = out.top.min(y);
            out.right = out.right.max(x + 1);
            out.bottom = out.bottom.max(y + 1);
        }
        (out.left < out.right && out.top < out.bottom).then_some(out)
    }

    fn normalized(self, size: Size) -> [f64; 4] {
        [
            self.left as f64 / size.width as f64,
            self.top as f64 / size.height as f64,
            self.right as f64 / size.width as f64,
            self.bottom as f64 / size.height as f64,
        ]
    }
}

#[derive(Clone, Copy, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct LockedAssemblyCamera {
    /// Column-major projection times view, in original assembly coordinates.
    pub(crate) clip_from_world: [f64; 16],
    pub(crate) width: usize,
    pub(crate) height: usize,
}

impl LockedAssemblyCamera {
    pub(crate) fn rasterize(
        &self,
        vertices: &[[f32; 3]],
        faces: &[[u32; 3]],
        owners: &[u32],
        isolated_owners: &[u32],
    ) -> Option<(Vec<u32>, Vec<(u32, usize)>)> {
        let [width, height] = [self.width, self.height];
        let m = self.clip_from_world;
        if !(32..=640).contains(&width)
            || !(32..=640).contains(&height)
            || m.iter().any(|coordinate| !coordinate.is_finite())
            || [m[3], m[7], m[11], m[15]] != [0., 0., 0., 1.]
            || faces.is_empty()
            || faces.len() != owners.len()
            || faces
                .iter()
                .flatten()
                .any(|&index| index as usize >= vertices.len())
        {
            return None;
        }
        let size = Size { width, height };
        let mut projected = Vec::with_capacity(vertices.len());
        for &vertex in vertices {
            let [x, y, z] = vertex.map(f64::from);
            let clip: [f64; 3] = std::array::from_fn(|row| {
                m[row] * x + m[row + 4] * y + m[row + 8] * z + m[row + 12]
            });
            if clip.iter().any(|coordinate| !coordinate.is_finite()) || clip[2].abs() > 1.0 {
                return None;
            }
            projected.push([
                (clip[0] + 1.0) * width as f64 * 0.5,
                (1.0 - clip[1]) * height as f64 * 0.5,
                -clip[2],
            ]);
        }

        let mut depth = vec![f64::NEG_INFINITY; size.len()];
        let mut labels = vec![0; size.len()];
        let mut isolated: BTreeMap<_, Vec<_>> = isolated_owners
            .iter()
            .map(|&owner| (owner, Vec::new()))
            .collect();
        for (&face, &owner) in faces.iter().zip(owners) {
            let triangle = face.map(|index| projected[index as usize]);
            raster_triangle(triangle, owner, size, &mut depth, &mut labels);
            if let Some(items) = isolated.get_mut(&owner) {
                items.push(triangle);
            }
        }
        let mut local = vec![0; size.len()];
        let counts = isolated
            .into_iter()
            .map(|(owner, triangles)| {
                depth.fill(f64::NEG_INFINITY);
                local.fill(0);
                for triangle in triangles {
                    raster_triangle(triangle, owner, size, &mut depth, &mut local);
                }
                (owner, local.iter().filter(|&&label| label != 0).count())
            })
            .collect();
        Some((labels, counts))
    }
}

struct RenderedView {
    yaw: i32,
    labels: Vec<u16>,
    bounds: Bounds,
}

fn angular_distance(a: i32, b: i32) -> i32 {
    ((a - b + 180).rem_euclid(360) - 180).abs()
}

fn render_view(
    vertices: &[[f32; 3]],
    faces: &[[u32; 3]],
    owners: &[u16],
    yaw: i32,
    pitch: i32,
) -> Option<RenderedView> {
    render_assembly_view(vertices, faces, owners, yaw, pitch, None)
}

#[derive(Clone, Copy)]
struct AssemblyLens {
    aim: [f64; 3],
    distance: f64,
}

fn close_pair_lenses(vertices: &[[f32; 3]]) -> [AssemblyLens; 3] {
    let mut min = [f64::INFINITY; 3];
    let mut max = [f64::NEG_INFINITY; 3];
    for vertex in vertices {
        for (axis, value) in vertex.map(f64::from).into_iter().enumerate() {
            min[axis] = min[axis].min(value);
            max[axis] = max[axis].max(value);
        }
    }
    let aim = std::array::from_fn(|axis| (min[axis] + max[axis]) * 0.5);
    let longest = (0..3).map(|axis| max[axis] - min[axis]).fold(0.0, f64::max);
    // Cover close product photography without entering the assembly bounds.
    [1.05, 1.35, 1.75].map(|scale| AssemblyLens {
        aim,
        distance: longest * scale,
    })
}

fn render_assembly_view(
    vertices: &[[f32; 3]],
    faces: &[[u32; 3]],
    owners: &[u16],
    yaw: i32,
    pitch: i32,
    lens: Option<AssemblyLens>,
) -> Option<RenderedView> {
    let (sin_yaw, cos_yaw) = f64::from(yaw).to_radians().sin_cos();
    let (sin_pitch, cos_pitch) = f64::from(pitch).to_radians().sin_cos();
    let mut projected = Vec::with_capacity(vertices.len());
    let mut min = [f64::INFINITY; 2];
    let mut max = [f64::NEG_INFINITY; 2];
    for vertex in vertices {
        let aim = lens.map_or([0.0; 3], |lens| lens.aim);
        let [x, y, z] = std::array::from_fn(|axis| f64::from(vertex[axis]) - aim[axis]);
        let plane = -x * sin_yaw + y * cos_yaw;
        let mut p = [
            x * cos_yaw + y * sin_yaw,
            -plane * sin_pitch - z * cos_pitch,
            -plane * cos_pitch + z * sin_pitch,
        ];
        if let Some(lens) = lens {
            let distance = lens.distance - p[2];
            if distance <= 1e-9 {
                return None;
            }
            let scale = lens.distance / distance;
            p = [p[0] * scale, p[1] * scale, distance.recip()];
        }
        for j in 0..2 {
            min[j] = min[j].min(p[j]);
            max[j] = max[j].max(p[j]);
        }
        projected.push(p);
    }
    let span = [max[0] - min[0], max[1] - min[1]];
    if span[0] <= 0.0 || span[1] <= 0.0 {
        return None;
    }
    let w = RASTER_SIZE.width as f64;
    let h = RASTER_SIZE.height as f64;
    let scale = ((w - 20.0) / span[0]).min((h - 20.0) / span[1]);
    for p in &mut projected {
        p[0] = (p[0] - (max[0] + min[0]) * 0.5) * scale + w * 0.5;
        p[1] = (p[1] - (max[1] + min[1]) * 0.5) * scale + h * 0.5;
    }

    let mut depth = vec![f64::NEG_INFINITY; RASTER_SIZE.len()];
    let mut labels = vec![0; RASTER_SIZE.len()];
    for (&face, &owner) in faces.iter().zip(owners) {
        raster_triangle(
            face.map(|v| projected[v as usize]),
            owner,
            RASTER_SIZE,
            &mut depth,
            &mut labels,
        );
    }
    let bounds = Bounds::from_mask(&labels, RASTER_SIZE)?;
    Some(RenderedView {
        yaw,
        labels,
        bounds,
    })
}

pub(super) fn raster_triangle<T: Copy>(
    [a, b, c]: [[f64; 3]; 3],
    owner: T,
    size: Size,
    depth: &mut [f64],
    labels: &mut [T],
) {
    let p_x = b[1] - c[1];
    let p_y = c[0] - b[0];
    let q_x = c[1] - a[1];
    let q_y = a[0] - c[0];
    let determinant = p_x * (a[0] - c[0]) + p_y * (a[1] - c[1]);
    if determinant.abs() < 1e-9 {
        return;
    }
    let inv_det = determinant.recip();
    let left = a[0].min(b[0]).min(c[0]).floor().max(0.0) as usize;
    let top = a[1].min(b[1]).min(c[1]).floor().max(0.0) as usize;
    let right = a[0].max(b[0]).max(c[0]).ceil().min(size.width as f64 - 1.0) as usize;
    let bottom = a[1]
        .max(b[1])
        .max(c[1])
        .ceil()
        .min(size.height as f64 - 1.0) as usize;
    for y in top..=bottom {
        let dy = y as f64 + 0.5 - c[1];
        for x in left..=right {
            let dx = x as f64 + 0.5 - c[0];
            let u = (p_x * dx + p_y * dy) * inv_det;
            let v = (q_x * dx + q_y * dy) * inv_det;
            let w = 1.0 - u - v;
            if u >= 0.0 && v >= 0.0 && w >= 0.0 {
                let z = u * a[2] + v * b[2] + w * c[2];
                let i = y * size.width + x;
                if z > depth[i] {
                    depth[i] = z;
                    labels[i] = owner;
                }
            }
        }
    }
}

/// Identify a separate upper piece spanning a broad body with a sustained recess.
pub(super) fn recessed_assembly_top(
    vertices: &[[f32; 3]],
    faces: &[[u32; 3]],
    owners: &[u32],
    targets: &[u32],
) -> Option<u32> {
    let mut bounds = BTreeMap::<u32, ([f32; 3], [f32; 3])>::new();
    for (face, &owner) in faces.iter().zip(owners) {
        let (min, max) = bounds
            .entry(owner)
            .or_insert(([f32::INFINITY; 3], [f32::NEG_INFINITY; 3]));
        for &index in face {
            let vertex = vertices.get(index as usize)?;
            for axis in 0..3 {
                min[axis] = min[axis].min(vertex[axis]);
                max[axis] = max[axis].max(vertex[axis]);
            }
        }
    }
    let (&top, &(low, high)) = bounds
        .iter()
        .max_by(|(_, (lo_a, _)), (_, (lo_b, _))| lo_a[2].total_cmp(&lo_b[2]))?;
    if !targets.contains(&top)
        || bounds
            .iter()
            .any(|(&id, (_, limit))| id != top && limit[2] >= low[2])
    {
        return None;
    }
    let footprint = |(lo, hi): &([f32; 3], [f32; 3])| (hi[0] - lo[0]) * (hi[1] - lo[1]);
    let (_, (body_low, body_high)) = bounds
        .iter()
        .filter(|(&id, _)| id != top)
        .max_by(|a, b| footprint(a.1).total_cmp(&footprint(b.1)))?;
    let body_height = body_high[2] - body_low[2];
    let size: [f32; 3] = std::array::from_fn(|i| high[i] - low[i]);
    // Allow a small exploded-view gap while requiring overlap along both body axes.
    if body_height <= 0.0
        || size.iter().any(|&extent| extent <= 0.0)
        || low[2] - body_high[2] > 0.35 * body_height
        || !(0..2).all(|i| {
            let width = body_high[i] - body_low[i];
            let overlap = high[i].min(body_high[i]) - low[i].max(body_low[i]);
            width > 0.0 && overlap >= 0.55 * width
        })
    {
        return None;
    }

    const SIDE: usize = 64;
    let grid = Size {
        width: SIDE,
        height: SIDE,
    };
    let mut depth = vec![f64::NEG_INFINITY; grid.len()];
    let mut labels = vec![false; grid.len()];
    for (face, _) in faces.iter().zip(owners).filter(|(_, owner)| **owner == top) {
        let triangle = face.map(|index| {
            let [x, y, z] = vertices[index as usize];
            [
                f64::from((x - low[0]) / size[0]) * SIDE as f64,
                f64::from((y - low[1]) / size[1]) * SIDE as f64,
                f64::from(z),
            ]
        });
        raster_triangle(triangle, true, grid, &mut depth, &mut labels);
    }
    let min_drop = f64::from(size[2]) * 0.2;
    // Compare the middle band of the grid with both shoulders over consecutive sections.
    [false, true]
        .into_iter()
        .any(|transposed| {
            let mut run = 0;
            (8..SIDE - 8).any(|row| {
                let read = |column| {
                    if transposed {
                        depth[column * SIDE + row]
                    } else {
                        depth[row * SIDE + column]
                    }
                };
                let left = [16, 19, 22]
                    .into_iter()
                    .map(read)
                    .fold(f64::INFINITY, f64::min);
                let right = [41, 44, 47]
                    .into_iter()
                    .map(read)
                    .fold(f64::INFINITY, f64::min);
                let center = [27, 31, 36].into_iter().map(read);
                if left.is_finite()
                    && right.is_finite()
                    && center
                        .into_iter()
                        .all(|value| value.is_finite() && left.min(right) - value >= min_drop)
                {
                    run += 1;
                } else {
                    run = 0;
                }
                run >= SIDE / 5
            })
        })
        .then_some(top)
}

#[derive(Clone, Copy)]
struct Hsv {
    h: f64,
    s: f64,
    v: f64,
}

fn hsv([r, g, b]: [u8; 3]) -> Hsv {
    let [r, g, b] = [r, g, b].map(f64::from);
    let v = r.max(g).max(b);
    let delta = v - r.min(g).min(b);
    if delta == 0.0 {
        return Hsv { h: 0.0, s: 0.0, v };
    }
    let sector = if v == r {
        (g - b) / delta
    } else if v == g {
        2.0 + (b - r) / delta
    } else {
        4.0 + (r - g) / delta
    };
    Hsv {
        h: (sector * 30.0).round().rem_euclid(180.0),
        s: (delta / v * 255.0).round(),
        v,
    }
}

fn hue_distance(a: f64, b: f64) -> f64 {
    let gap = (a - b).abs();
    gap.min(180.0 - gap)
}

struct PreparedPhoto {
    size: Size,
    hsv: Vec<Hsv>,
    occupied: Vec<u8>,
    color_masks: Vec<Vec<u8>>,
    color_counts: Vec<usize>,
}

impl PreparedPhoto {
    fn new(image: &RgbImage, materials: &[[u8; 3]]) -> Self {
        let factor = (PHOTO_SIDE as f64 / f64::from(image.width().max(image.height()))).min(1.0);
        let w = (f64::from(image.width()) * factor).round().max(1.0) as u32;
        let h = (f64::from(image.height()) * factor).round().max(1.0) as u32;
        let size = Size {
            width: w as usize,
            height: h as usize,
        };
        let resized = imageops::resize(image, w, h, imageops::FilterType::Lanczos3);
        let hues: Vec<_> = resized.pixels().map(|p| hsv(p.0)).collect();
        let occupied = foreground(&resized, &hues, size);
        let color_masks: Vec<_> = materials
            .iter()
            .map(|&rgb| {
                let sample = hsv(rgb);
                let mask: Vec<_> = hues
                    .iter()
                    .zip(&occupied)
                    .map(|(pixel, &inside)| {
                        let matches = if sample.s < 60.0 {
                            pixel.s < 100.0
                                && if sample.v < 105.0 {
                                    pixel.v <= 110.0
                                } else {
                                    pixel.v >= 145.0_f64.min(sample.v * 0.75)
                                }
                        } else {
                            hue_distance(sample.h, pixel.h) < 17.0
                                && pixel.s >= 60.0
                                && pixel.v >= 58.0
                        };
                        u8::from(matches && inside != 0)
                    })
                    .collect();
                close(&mask, size, 1)
            })
            .collect();
        let color_counts = color_masks
            .iter()
            .map(|m| m.iter().map(|&v| usize::from(v)).sum())
            .collect();
        Self {
            size,
            hsv: hues,
            occupied,
            color_masks,
            color_counts,
        }
    }
}

fn edge_profile(image: &RgbImage, range: std::ops::Range<usize>) -> Vec<[f64; 3]> {
    let mut profile = Vec::with_capacity(image.height() as usize);
    for y in 0..image.height() {
        let channels = [0, 1, 2].map(|c| {
            let mut samples: Vec<_> = range.clone().map(|x| image[(x as u32, y)][c]).collect();
            samples.sort_unstable();
            let mid = samples.len() / 2;
            if samples.len() % 2 == 0 {
                0.5 * (f64::from(samples[mid - 1]) + f64::from(samples[mid]))
            } else {
                f64::from(samples[mid])
            }
        });
        profile.push(channels);
    }
    let sigma = image.height() as f64 * 0.022;
    let radius = (sigma * 4.0).round() as i32;
    let kernel: Vec<_> = (-radius..=radius)
        .map(|offset| (-0.5 * (f64::from(offset) / sigma).powi(2)).exp())
        .collect();
    let mass: f64 = kernel.iter().sum();
    (0..profile.len())
        .map(|row| {
            let mut average = [0.0; 3];
            for (offset, &weight) in (-radius..=radius).zip(&kernel) {
                let i = (row as i32 + offset).clamp(0, profile.len() as i32 - 1) as usize;
                for (total, sample) in average.iter_mut().zip(profile[i]) {
                    *total += sample * weight / mass;
                }
            }
            average
        })
        .collect()
}

fn foreground(image: &RgbImage, hues: &[Hsv], size: Size) -> Vec<u8> {
    let w = size.width as f64;
    let lo = (w * 0.018).round() as usize;
    let hi = ((w * 0.055).round() as usize).max(lo + 1);
    let left = edge_profile(image, lo..hi);
    let right = edge_profile(image, size.width - hi..size.width - lo);
    let mut baseline_samples = Vec::with_capacity(size.len() * 3);
    let mut baseline = Vec::with_capacity(size.len());
    let mut delta_sq = Vec::with_capacity(size.len());
    let margin = ((size.width.min(size.height) as f64) * 0.017).round() as usize;
    for (i, pixel) in image.pixels().enumerate() {
        let x = i % size.width;
        let y = i / size.width;
        let fraction = x as f64 / (w - 1.0).max(1.0);
        let pixel = pixel.0.map(f64::from);
        let bg = [0, 1, 2].map(|c| left[y][c] * (1.0 - fraction) + right[y][c] * fraction);
        baseline_samples.extend(bg);
        baseline.push(
            x >= margin && y >= margin && x + margin < size.width && y + margin < size.height,
        );
        delta_sq.push(
            pixel
                .iter()
                .zip(bg)
                .map(|(&a, b)| (a - b) * (a - b))
                .sum::<f64>(),
        );
    }
    let median = select_fraction(&mut baseline_samples, 0.50);
    let light_floor = (select_fraction(&mut baseline_samples, 0.95) + 42.0).clamp(88.0, 144.0);
    let mask = baseline
        .iter()
        .enumerate()
        .map(|(i, &inside)| {
            let ch = hues[i];
            let positive = if median < 85.0 {
                ch.v >= light_floor
            } else {
                delta_sq[i] >= 625.0 || (ch.s >= 60.0 && ch.v >= 64.0)
            };
            u8::from(inside && positive)
        })
        .collect::<Vec<_>>();
    let radius = ((size.width.min(size.height) as f64) * 0.014).round() as usize;
    let connected = close(&mask, size, radius);
    largest_filled_component(&connected, size)
}

fn select_fraction(values: &mut [f64], fraction: f64) -> f64 {
    let index = ((values.len() - 1) as f64 * fraction).round() as usize;
    *values.select_nth_unstable_by(index, f64::total_cmp).1
}

fn close(mask: &[u8], size: Size, radius: usize) -> Vec<u8> {
    if radius == 0 {
        return mask.to_vec();
    }
    let a = morphology_axis(mask, size.height, size.width, size.width, 1, radius, true);
    let b = morphology_axis(&a, size.width, size.height, 1, size.width, radius, true);
    let c = morphology_axis(&b, size.height, size.width, size.width, 1, radius, false);
    morphology_axis(&c, size.width, size.height, 1, size.width, radius, false)
}

fn morphology_axis(
    mask: &[u8],
    lines: usize,
    length: usize,
    stride: usize,
    step: usize,
    radius: usize,
    grow: bool,
) -> Vec<u8> {
    let mut result = vec![0; mask.len()];
    for line in 0..lines {
        let offset = line * stride;
        let mut begin = 0;
        let mut end = (radius + 1).min(length);
        let mut sum: usize = (begin..end)
            .map(|i| usize::from(mask[offset + i * step]))
            .sum();
        for index in 0..length {
            result[offset + index * step] =
                u8::from(if grow { sum > 0 } else { sum == end - begin });
            let next_begin = (index + 1).saturating_sub(radius);
            let next_end = (index + radius + 2).min(length);
            if next_begin > begin {
                sum -= usize::from(mask[offset + begin * step]);
                begin = next_begin;
            }
            if next_end > end {
                sum += usize::from(mask[offset + end * step]);
                end = next_end;
            }
        }
    }
    result
}

pub(super) fn connected_component(
    seed: usize,
    remaining: &mut [u8],
    size: Size,
    queue: &mut Vec<usize>,
    diagonals: bool,
) {
    queue.clear();
    queue.push(seed);
    remaining[seed] = 0;
    let mut head = 0;
    while head < queue.len() {
        let index = queue[head];
        head += 1;
        let x = index % size.width;
        let y = index / size.width;
        for dy in -1..=1 {
            for dx in -1..=1 {
                if dx == 0 && dy == 0 || !diagonals && dx != 0 && dy != 0 {
                    continue;
                }
                let Some(px) = x.checked_add_signed(dx) else {
                    continue;
                };
                let Some(py) = y.checked_add_signed(dy) else {
                    continue;
                };
                if px >= size.width || py >= size.height {
                    continue;
                }
                let next = py * size.width + px;
                if remaining[next] != 0 {
                    remaining[next] = 0;
                    queue.push(next);
                }
            }
        }
    }
}

fn largest_filled_component(mask: &[u8], size: Size) -> Vec<u8> {
    let mut left = mask.to_vec();
    let mut queue = Vec::new();
    let mut largest = Vec::new();
    for i in 0..left.len() {
        if left[i] != 0 {
            connected_component(i, &mut left, size, &mut queue, true);
            if queue.len() > largest.len() {
                std::mem::swap(&mut largest, &mut queue);
            }
        }
    }
    let mut outside = vec![1; mask.len()];
    for i in largest {
        outside[i] = 0;
    }
    for y in 0..size.height {
        for x in 0..size.width {
            if x == 0 || y == 0 || x + 1 == size.width || y + 1 == size.height {
                let i = y * size.width + x;
                if outside[i] != 0 {
                    connected_component(i, &mut outside, size, &mut queue, false);
                    for &j in &queue {
                        left[j] = 1;
                    }
                }
            }
        }
    }
    for value in &mut left {
        *value = u8::from(*value == 0);
    }
    left
}

struct Pose<'a> {
    view: &'a RenderedView,
    score: f64,
    supported_materials: usize,
    sx: f64,
    sy: f64,
    tx: f64,
    ty: f64,
}

impl Pose<'_> {
    fn warped_labels(&self, size: Size) -> impl Iterator<Item = u16> + '_ {
        let rows: Vec<_> = (0..size.height)
            .map(|y| ((y as f64 - self.ty) / self.sy).round() as isize)
            .collect();
        let columns: Vec<_> = (0..size.width)
            .map(|x| ((x as f64 - self.tx) / self.sx).round() as isize)
            .collect();
        (0..size.len()).map(move |i| {
            let x = columns[i % size.width];
            let y = rows[i / size.width];
            if x < 0 || y < 0 || x as usize >= RASTER_SIZE.width || y as usize >= RASTER_SIZE.height
            {
                0
            } else {
                self.view.labels[y as usize * RASTER_SIZE.width + x as usize]
            }
        })
    }

    fn warp(&self, size: Size) -> Vec<u16> {
        self.warped_labels(size).collect()
    }
}

fn fit_pose<'a>(
    view: &'a RenderedView,
    photo: &PreparedPhoto,
    bounds: Bounds,
    materials: &[Option<usize>],
) -> Option<Pose<'a>> {
    let sx = bounds.width() as f64 / view.bounds.width() as f64;
    let sy = bounds.height() as f64 / view.bounds.height() as f64;
    if !(0.75..=1.33).contains(&(sx / sy)) {
        return None;
    }
    let mut pose = Pose {
        view,
        score: 0.0,
        supported_materials: 0,
        sx,
        sy,
        tx: bounds.left as f64 - sx * view.bounds.left as f64,
        ty: bounds.top as f64 - sy * view.bounds.top as f64,
    };
    let mut total = 0;
    let mut common = 0;
    let mut projected = vec![0; photo.color_masks.len()];
    let mut agreement = vec![0; photo.color_masks.len()];
    for (i, label) in pose.warped_labels(photo.size).enumerate() {
        let model_inside = label != 0;
        let observed_inside = photo.occupied[i] != 0;
        total += usize::from(model_inside || observed_inside);
        common += usize::from(model_inside && observed_inside);
        if let Some(c) = materials[label as usize] {
            projected[c] += 1;
            agreement[c] += usize::from(photo.color_masks[c][i] != 0);
        }
    }
    let silhouette = ratio(common, total);
    if silhouette < 0.45 {
        return None;
    }
    let area = photo.size.len() as f64;
    let mut color_sum = 0.0;
    let mut color_count = 0;
    for (&real, (&model, &hits)) in photo
        .color_counts
        .iter()
        .zip(projected.iter().zip(&agreement))
    {
        if (real.min(model) as f64) < area * 0.004 && (real.max(model) as f64) < area * 0.023 {
            continue;
        }
        let coverage = ((real + model) as f64 / (area * 0.085)).min(1.0);
        let overlap = ratio(hits * 2, real + model);
        if real.min(model) as f64 >= area * 0.004 && overlap >= 0.15 {
            pose.supported_materials += 1;
        }
        color_sum += coverage * overlap;
        color_count += 1;
    }
    if color_count == 0 {
        return None;
    }
    pose.score = 0.44 * silhouette + 0.56 * color_sum / f64::from(color_count);
    Some(pose)
}

fn ratio(numerator: usize, denominator: usize) -> f64 {
    numerator as f64 / denominator.max(1) as f64
}

struct ColorRegion {
    members: Vec<usize>,
    closed_area: usize,
}

struct ClosePairMatch {
    yaw: i32,
    rank: f64,
    indices: [usize; 2],
    overlaps: [f64; 2],
    labels: Vec<u16>,
}

fn center_of_pixels(pixels: &[usize], size: Size) -> [f64; 2] {
    let sums = pixels.iter().fold([0, 0], |[x, y], pixel| {
        [x + pixel % size.width, y + pixel / size.width]
    });
    sums.map(|total| total as f64 / pixels.len().max(1) as f64)
}

fn region_hue(region: &ColorRegion, photo: &[Hsv]) -> f64 {
    let [sin, cos] = region.members.iter().fold([0.0, 0.0], |[s, c], &pixel| {
        let (sin, cos) = (photo[pixel].h * 2.0).to_radians().sin_cos();
        [s + sin, c + cos]
    });
    (sin.atan2(cos).to_degrees() * 0.5).rem_euclid(180.0)
}

fn match_close_pair(
    pose: &Pose<'_>,
    photo: &PreparedPhoto,
    owners: [u16; 2],
    regions: &[ColorRegion],
    centers: &[[f64; 2]],
    hues: &[f64],
) -> Option<ClosePairMatch> {
    let labels = pose.warp(photo.size);
    let projected = owners.map(|owner| {
        labels
            .iter()
            .enumerate()
            .filter_map(|(i, &value)| (value == owner).then_some(i))
            .collect::<Vec<_>>()
    });
    if projected.iter().any(Vec::is_empty) {
        return None;
    }
    let [a, b] = projected
        .each_ref()
        .map(|pixels| center_of_pixels(pixels, photo.size));
    let [dx, dy] = [b[0] - a[0], b[1] - a[1]];
    let gap = dx.hypot(dy);
    if gap == 0.0 {
        return None;
    }
    let overlaps: Vec<[f64; 2]> = regions
        .iter()
        .map(|region| {
            let mut common = [0, 0];
            for &i in &region.members {
                common[0] += usize::from(labels[i] == owners[0]);
                common[1] += usize::from(labels[i] == owners[1]);
            }
            std::array::from_fn(|i| {
                ratio(
                    common[i],
                    projected[i].len() + region.members.len() - common[i],
                )
            })
        })
        .collect();

    let mut best = None;
    for (first, &[first_iou, first_cross]) in overlaps.iter().enumerate() {
        if first_iou < 0.25 {
            continue;
        }
        for (second, &[second_cross, second_iou]) in overlaps.iter().enumerate() {
            if first == second
                || second_iou < 0.25
                || first_cross > 0.30 * second_iou
                || second_cross > 0.30 * first_iou
            {
                continue;
            }
            let [u, v] = [
                centers[second][0] - centers[first][0],
                centers[second][1] - centers[first][1],
            ];
            let span = u.hypot(v);
            if !(0.70..=1.40).contains(&(span / gap))
                || (dx * u + dy * v) < 0.85 * gap * span
                || hue_distance(hues[first], hues[second]) > 14.0
            {
                continue;
            }
            let rank =
                pose.score + 0.20 * first_iou.min(second_iou) + 0.05 * (first_iou + second_iou);
            if best.is_none_or(|(prior, _, _)| prior < rank) {
                best = Some((rank, [first, second], [first_iou, second_iou]));
            }
        }
    }
    let (rank, indices, overlaps) = best?;
    Some(ClosePairMatch {
        yaw: pose.view.yaw,
        rank,
        indices,
        overlaps,
        labels,
    })
}

fn bright_interior_mask(photo: &[Hsv], size: Size, common: &[usize]) -> Option<Vec<u8>> {
    if common.is_empty() {
        return None;
    }
    // A component can extend onto a shadowed bevel. Sample its well-lit interior.
    let mut values: Vec<_> = common.iter().map(|&i| photo[i].v).collect();
    let upper = values.len() * 3 / 5;
    let threshold = *values.select_nth_unstable_by(upper, f64::total_cmp).1;
    let mut left = vec![0; size.len()];
    for &i in common {
        left[i] = u8::from(photo[i].v >= threshold);
    }
    let mut queue = Vec::new();
    let mut largest = Vec::new();
    for i in 0..left.len() {
        if left[i] != 0 {
            connected_component(i, &mut left, size, &mut queue, false);
            if queue.len() > largest.len() {
                std::mem::swap(&mut largest, &mut queue);
            }
        }
    }
    for i in largest {
        left[i] = 1;
    }
    interior_sample(&left, size)?;
    Some(left)
}

fn chromatic_regions(photo: &[Hsv], size: Size) -> Vec<ColorRegion> {
    hue_regions(photo, size, 9.0, 53.0)
}

fn hue_regions(photo: &[Hsv], size: Size, half_band: f64, saturation: f64) -> Vec<ColorRegion> {
    let mut regions = Vec::new();
    let mut queue = Vec::new();
    for hue in (0..180).step_by(6) {
        let matching: Vec<_> = photo
            .iter()
            .map(|p| {
                u8::from(
                    hue_distance(p.h, f64::from(hue)) <= half_band
                        && p.s >= saturation
                        && p.v >= 56.0,
                )
            })
            .collect();
        let mut remaining = close(&matching, size, 1);
        for i in 0..remaining.len() {
            if remaining[i] == 0 {
                continue;
            }
            connected_component(i, &mut remaining, size, &mut queue, true);
            let area = queue.len();
            if (area as f64) < (size.len() as f64 * 0.001).max(16.0)
                || (area as f64) > size.len() as f64 * 0.23
            {
                continue;
            }
            let Some(bounds) = Bounds::from_indices(queue.iter().copied(), size) else {
                continue;
            };
            if bounds.width().min(bounds.height()) < 4
                || bounds.left < 2
                || bounds.top < 2
                || bounds.right >= size.width - 2
                || bounds.bottom >= size.height - 2
            {
                continue;
            }
            let mut members: Vec<_> = queue
                .iter()
                .copied()
                .filter(|&j| matching[j] != 0)
                .collect();
            members.sort_unstable();
            if !members.is_empty() {
                regions.push(ColorRegion {
                    members,
                    closed_area: area,
                });
            }
        }
    }
    regions.sort_by_key(|r| std::cmp::Reverse(r.closed_area));
    let mut unique: Vec<ColorRegion> = Vec::new();
    for region in regions {
        let duplicate = unique.iter().any(|old| {
            let threshold = (0.64 * region.closed_area.min(old.closed_area) as f64) as usize + 1;
            let mut common = 0;
            let mut a = region.members.iter().peekable();
            let mut b = old.members.iter().peekable();
            while let (Some(x), Some(y)) = (a.peek(), b.peek()) {
                match x.cmp(y) {
                    std::cmp::Ordering::Less => {
                        a.next();
                    }
                    std::cmp::Ordering::Greater => {
                        b.next();
                    }
                    std::cmp::Ordering::Equal => {
                        a.next();
                        b.next();
                        common += 1;
                    }
                }
                if common >= threshold {
                    return true;
                }
            }
            false
        });
        if !duplicate {
            unique.push(region);
        }
    }
    unique
}

fn corroborated_crop(
    image: &RgbImage,
    size: Size,
    owner_id: u32,
    label: u16,
    regions: &[ColorRegion],
    poses: &[Vec<u16>],
    pose_margin: f64,
) -> Option<(usize, AssemblyCrop)> {
    let best = poses.first()?;
    let coverage: Vec<_> = poses
        .iter()
        .map(|view| view.iter().filter(|&&v| v == label).count())
        .collect();
    let projected = coverage[0];
    if projected == 0 {
        return None;
    }
    let mut candidates: Vec<_> = regions
        .iter()
        .enumerate()
        .filter_map(|(index, region)| {
            let common = region.members.iter().filter(|&&i| best[i] == label).count();
            if common == 0 {
                return None;
            }
            Some((
                ratio(common, projected + region.members.len() - common),
                index,
                region,
            ))
        })
        .collect();
    candidates.sort_by(|a, b| b.0.total_cmp(&a.0));
    let (overlap, index, selected) = *candidates.first()?;
    let next = candidates.get(1).map_or(0.0, |r| r.0);
    if overlap < MIN_OVERLAP || overlap - next < MIN_LOCAL_MARGIN {
        return None;
    }
    let passing = poses
        .iter()
        .zip(coverage)
        .filter(|(view, projected)| {
            let common = selected
                .members
                .iter()
                .filter(|&&i| view[i] == label)
                .count();
            ratio(common, *projected + selected.members.len() - common) >= MIN_STABLE_OVERLAP
        })
        .count();
    let stability = ratio(passing, poses.len());
    if stability < MIN_STABILITY {
        return None;
    }

    let mut observed = vec![0; size.len()];
    for &i in &selected.members {
        observed[i] = u8::from(best[i] == label);
    }
    let crop = assembly_crop(
        image,
        size,
        owner_id,
        &selected.members,
        &observed,
        [overlap, pose_margin, stability],
    )?;
    Some((index, crop))
}

fn assembly_crop(
    image: &RgbImage,
    size: Size,
    owner_id: u32,
    material: &[usize],
    observed: &[u8],
    [overlap, pose_margin, stability]: [f64; 3],
) -> Option<AssemblyCrop> {
    let bounds = Bounds::from_indices(material.iter().copied(), size)?;
    let i = interior_sample(observed, size)?;
    let point = [
        (i % size.width) as f64 / (size.width - 1).max(1) as f64,
        (i / size.width) as f64 / (size.height - 1).max(1) as f64,
    ];
    let x = (point[0] * f64::from(image.width() - 1)).round() as u32;
    let y = (point[1] * f64::from(image.height() - 1)).round() as u32;
    // The component has survived owner association and the pose stability check.
    // Keep its exact material pixels so points on background inside its bounds cannot substitute.
    let width = bounds.width();
    let height = bounds.height();
    let mut bits = vec![0u8; (width * height).div_ceil(8)];
    for &i in material {
        let bit = (i / size.width - bounds.top) * width + i % size.width - bounds.left;
        bits[bit >> 3] |= 1 << (bit & 7);
    }
    Some(AssemblyCrop {
        owner_id,
        point,
        rgb: image[(x, y)].0,
        bounds: bounds.normalized(size),
        overlap,
        pose_margin,
        stability,
        source_region: AssemblySourceRegion {
            size: [size.width, size.height],
            bounds: [bounds.left, bounds.top, width, height],
            mask: STANDARD.encode(bits),
        },
    })
}

struct FilledOutline {
    pixels: Vec<u8>,
    normalized: Vec<u8>,
    bounds: Bounds,
}

impl FilledOutline {
    fn new(mask: &[u8], size: Size) -> Option<Self> {
        let pixels = largest_filled_component(mask, size);
        let bounds = Bounds::from_mask(&pixels, size)?;
        let normalized = (0..32)
            .flat_map(|y| {
                let row = (bounds.top + (2 * y + 1) * bounds.height() / 64) * size.width;
                let pixels = &pixels;
                (0..64).map(move |x| pixels[row + bounds.left + (2 * x + 1) * bounds.width() / 128])
            })
            .collect();
        Some(Self {
            pixels,
            normalized,
            bounds,
        })
    }

    fn compare(&self, candidate: &Self) -> Option<f64> {
        let ratio_ok = |a: usize, b: usize| (0.60..=1.65).contains(&(a as f64 / b as f64));
        if !ratio_ok(self.bounds.width(), candidate.bounds.width())
            || !ratio_ok(self.bounds.height(), candidate.bounds.height())
            || mask_iou(&self.pixels, &candidate.pixels) < 0.32
        {
            return None;
        }
        let aligned = mask_iou(&self.normalized, &candidate.normalized);
        (aligned >= 0.86).then_some(aligned)
    }
}

fn mask_iou(a: &[u8], b: &[u8]) -> f64 {
    let (mut common, mut union) = (0, 0);
    for (&x, &y) in a.iter().zip(b) {
        common += usize::from(x != 0 && y != 0);
        union += usize::from(x != 0 || y != 0);
    }
    ratio(common, union)
}

fn corroborated_dark_crop(
    image: &RgbImage,
    photo: &PreparedPhoto,
    owner: u32,
    label: u16,
    poses: &[Vec<u16>],
    pose_margin: f64,
) -> Option<AssemblyCrop> {
    let size = photo.size;
    // The camera bank already matched independent materials. Allow local perspective scale
    // differences, but require the dark outline to match several nearby visible poses.
    let outlines: Vec<_> = poses
        .iter()
        .map(|pose| {
            if !pose.contains(&label) {
                return None;
            }
            let visible: Vec<_> = pose.iter().map(|&owner| u8::from(owner == label)).collect();
            FilledOutline::new(&visible, size)
        })
        .collect();
    let dark: Vec<_> = photo
        .hsv
        .iter()
        .map(|p| u8::from(p.s <= 110.0 && p.v <= 88.0))
        .collect();
    let mut remaining = close(&dark, size, 1);
    let mut queue = Vec::new();
    let mut crop = None;
    for i in 0..remaining.len() {
        if remaining[i] == 0 {
            continue;
        }
        connected_component(i, &mut remaining, size, &mut queue, true);
        if !(size.len() / 60..=size.len() / 7).contains(&queue.len()) {
            continue;
        }
        let bounds = Bounds::from_indices(queue.iter().copied(), size)?;
        if bounds.left < 2
            || bounds.top < 2
            || bounds.right > size.width - 2
            || bounds.bottom > size.height - 2
        {
            continue;
        }
        let mut component = vec![0; size.len()];
        for &i in &queue {
            component[i] = 1;
        }
        let outline = FilledOutline::new(&component, size)?;
        let matches: Vec<_> = outlines
            .iter()
            .flatten()
            .filter_map(|projection| projection.compare(&outline))
            .collect();
        let stability = ratio(matches.len(), poses.len());
        if matches.len() < 2 || stability < MIN_STABILITY {
            continue;
        }
        if crop.is_some() {
            return None;
        }
        let material: Vec<_> = queue.iter().copied().filter(|&i| dark[i] != 0).collect();
        let mut core = vec![0; size.len()];
        for &i in &material {
            core[i] = u8::from(photo.hsv[i].v <= 66.0);
        }
        let overlap = matches.into_iter().fold(0.0, f64::max);
        crop = assembly_crop(
            image,
            size,
            owner,
            &material,
            &core,
            [overlap, pose_margin, stability],
        );
    }
    crop
}

fn interior_sample(mask: &[u8], size: Size) -> Option<usize> {
    let mut distances: Vec<usize> = mask
        .iter()
        .map(|&pixel| {
            if pixel == 0 {
                0
            } else {
                size.width + size.height
            }
        })
        .collect();
    for y in 0..size.height {
        for x in 0..size.width {
            let i = y * size.width + x;
            let left = if x > 0 { distances[i - 1] } else { 0 };
            let top = if y > 0 { distances[i - size.width] } else { 0 };
            distances[i] = distances[i].min(1 + left.min(top));
        }
    }
    let mut best = None;
    let mut best_distance = 0;
    for y in (0..size.height).rev() {
        for x in (0..size.width).rev() {
            let i = y * size.width + x;
            let right = if x + 1 < size.width {
                distances[i + 1]
            } else {
                0
            };
            let lower = if y + 1 < size.height {
                distances[i + size.width]
            } else {
                0
            };
            distances[i] = distances[i].min(1 + right.min(lower));
            if distances[i] >= best_distance && distances[i] != 0 {
                best_distance = distances[i];
                best = Some(i);
            }
        }
    }
    best.filter(|_| best_distance >= 2)
}

#[cfg(test)]
mod tests {
    use super::*;

    const VERTICES: [[f32; 3]; 3] = [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 1.0]];
    const FACES: [[u32; 3]; 3] = [[0, 1, 2], [0, 2, 1], [2, 1, 0]];
    const OWNERS: [u32; 3] = [70_004, 77, 900];

    #[test]
    fn paired_sample_uses_lit_interior_instead_of_the_deeper_shadow() {
        let size = Size {
            width: 24,
            height: 16,
        };
        let photo = (0..size.len())
            .map(|i| Hsv {
                h: 28.0,
                s: 210.0,
                v: if i % size.width < 10 { 220.0 } else { 110.0 },
            })
            .collect::<Vec<_>>();
        let members = (2..14)
            .flat_map(|y| (2..22).map(move |x| y * size.width + x))
            .collect::<Vec<_>>();
        let selected = bright_interior_mask(&photo, size, &members).unwrap();
        assert!(interior_sample(&selected, size).unwrap() % size.width < 10);
        assert!(members.iter().any(|&i| selected[i] == 0));
        assert!(interior_sample(&selected, size).is_some());
    }

    #[test]
    fn locked_raster_uses_image_coordinates_depth_and_original_owners() {
        let clip_from_world = [
            1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1.,
        ];
        let camera = LockedAssemblyCamera {
            clip_from_world,
            width: 32,
            height: 48,
        };
        let vertices = [
            [-0.5, 0.1, 0.5],
            [0.5, 0.1, 0.5],
            [0.0, 0.7, 0.5],
            [-0.5, 0.1, -0.5],
            [0.5, 0.1, -0.5],
            [0.0, 0.7, -0.5],
        ];
        let faces = [[0, 1, 2], [3, 4, 5]];
        let (owners, alone) = camera
            .rasterize(&vertices, &faces, &[70_004, 90_008], &[70_004, 90_008])
            .unwrap();
        assert_eq!(owners[16 * 32 + 16], 90_008);
        assert_eq!(owners[32 * 32 + 16], 0);
        assert_eq!(alone[0].1, alone[1].1);
        assert!(alone[0].1 > 80);
        let mut invalid = camera;
        invalid.clip_from_world[11] = 0.5;
        assert!(invalid
            .rasterize(&vertices, &faces, &[70_004, 90_008], &[70_004])
            .is_none());
    }

    #[test]
    fn one_color_only_certifies_a_strongly_separated_assembly_direction() {
        assert!(can_locate_view(0.728, 0.152, 1));
        assert!(!can_locate_view(0.459, 0.03, 1));
        assert!(!can_locate_view(0.73, 0.09, 1));
        assert!(!can_locate_view(0.79, 0.19, 0));
        assert!(can_locate_view(0.635, 0.126, 3));
    }

    #[test]
    fn side_crop_requires_the_same_visible_owner_at_the_sample_and_across_the_crop() {
        let size = Size {
            width: 24,
            height: 20,
        };
        let crop = SideCrop {
            owner_id: 77,
            point: [0.34, 0.47],
            bounds: [0.25, 0.30, 0.46, 0.65],
        };
        let mut labels = vec![0; size.len()];
        for y in 6..13 {
            for x in 6..11 {
                labels[y * size.width + x] = 2;
            }
        }
        assert_eq!(side_crop_overlap(&labels, size, 2, crop), Some(1.0));
        assert!(side_crop_overlap(&labels, size, 3, crop).is_none());
        for y in 8..=10 {
            for x in 7..=9 {
                labels[y * size.width + x] = 3;
            }
        }
        assert!(side_crop_overlap(&labels, size, 2, crop).is_none());
        assert!(side_crop_overlap(&labels, size, 3, crop).is_none());
    }

    #[test]
    fn target_material_is_not_an_anchor() {
        let anchors = [
            AssemblyAnchor {
                owner_id: 70_004,
                rgb: [90, 180, 24],
            },
            AssemblyAnchor {
                owner_id: 77,
                rgb: [20, 20, 20],
            },
        ];
        assert_eq!(
            AssemblyRegistration::new(&VERTICES, &FACES, &OWNERS, &[70_004], &anchors).err(),
            Some(RegistrationError::TargetAnchor),
        );
    }

    #[test]
    fn edited_scope_uses_native_owner_ids_and_requires_direct_photo_parity() {
        let anchors = [
            AssemblyAnchor {
                owner_id: 77,
                rgb: [21, 20, 20],
            },
            AssemblyAnchor {
                owner_id: 900,
                rgb: [220, 221, 220],
            },
        ];
        let model =
            AssemblyRegistration::new(&VERTICES, &FACES, &OWNERS, &[70_004], &anchors).unwrap();
        let photo = RgbImage::from_pixel(80, 60, image::Rgb([140, 77, 11]));
        assert!(model.match_photo(&photo, PhotoParity::Reflected).is_empty());
        assert!(model.match_photo(&photo, PhotoParity::Unknown).is_empty());
    }
    #[test]
    fn raster_keeps_the_near_surface_when_two_owners_overlap() {
        let vertices = [
            [0.0, 1.0, 0.0],
            [1.0, 1.0, 0.0],
            [0.0, 1.0, 1.0],
            [0.0, -1.0, 0.0],
            [1.0, -1.0, 0.0],
            [0.0, -1.0, 1.0],
        ];
        let faces = [[0, 1, 2], [3, 4, 5]];
        let front = render_view(&vertices, &faces, &[1, 2], 0, 0).unwrap();
        let rear = render_view(&vertices, &faces, &[1, 2], 180, 0).unwrap();
        assert!(front.labels.contains(&2));
        assert!(!front.labels.contains(&1));
        assert!(rear.labels.contains(&1));
        assert!(!rear.labels.contains(&2));
    }

    #[test]
    fn equal_competing_patches_abstain_and_hidden_owner_has_no_witness() {
        let size = Size {
            width: 30,
            height: 30,
        };
        let pixels = |left| -> Vec<usize> {
            (6..14)
                .flat_map(|y| (left..left + 7).map(move |x| y * size.width + x))
                .collect()
        };
        let photo = RgbImage::from_pixel(30, 30, image::Rgb([155, 110, 4]));
        let real = pixels(4);
        let decoy = pixels(17);
        let mut labels = vec![0; size.len()];
        for &i in real.iter().chain(&decoy) {
            labels[i] = 1;
        }
        let poses = vec![labels];
        let similar = [
            ColorRegion {
                closed_area: real.len(),
                members: real,
            },
            ColorRegion {
                closed_area: decoy.len(),
                members: decoy,
            },
        ];
        assert!(corroborated_crop(&photo, size, 140, 1, &similar, &poses, 0.08).is_none());
        assert!(corroborated_crop(&photo, size, 281, 2, &similar[..1], &poses, 0.08).is_none());
        let (_, safe) =
            corroborated_crop(&photo, size, 140, 1, &similar[..1], &poses, 0.08).unwrap();
        assert_eq!(safe.owner_id, 140);
        assert_eq!(safe.rgb, [155, 110, 4]);
        assert!(safe.point[0] > 4.0 / 29.0 && safe.point[0] < 10.0 / 29.0);
    }

    #[test]
    fn dark_material_pin_requires_a_matching_visible_outline_and_avoids_bright_holes() {
        let size = Size {
            width: 110,
            height: 80,
        };
        let image = RgbImage::from_fn(110, 80, |x, y| {
            let outline = (12..65).contains(&x) && (20..47).contains(&y);
            let bright_inset = (29..43).contains(&x) && (26..41).contains(&y);
            let decoy = (73..95).contains(&x) && (46..63).contains(&y);
            image::Rgb(if outline && !bright_inset || decoy {
                [38, 36, 34]
            } else {
                [233, 226, 220]
            })
        });
        let photo = PreparedPhoto::new(&image, &[]);
        let projected: Vec<u16> = image
            .enumerate_pixels()
            .map(|(x, y, _)| {
                if (19..61).contains(&x) && (24..45).contains(&y) {
                    4
                } else {
                    0
                }
            })
            .collect();
        let poses = vec![projected.clone(), projected, vec![0; size.len()]];
        let result = corroborated_dark_crop(&image, &photo, 16, 4, &poses, 0.08).unwrap();
        assert_eq!(result.owner_id, 16);
        assert_eq!(result.rgb, [38, 36, 34]);
        assert!(
            (0.12..=0.64).contains(&result.point[0]) && (0.28..=0.67).contains(&result.point[1])
        );
        assert!(corroborated_dark_crop(&image, &photo, 18, 1, &poses, 0.08).is_none());
        let flat = RgbImage::from_pixel(110, 80, image::Rgb([195, 191, 188]));
        assert!(corroborated_dark_crop(
            &flat,
            &PreparedPhoto::new(&flat, &[]),
            16,
            4,
            &poses,
            0.08
        )
        .is_none());
    }

    #[test]
    fn shared_chromatic_patch_cannot_name_two_owners() {
        let crop = |owner_id| AssemblyCrop {
            owner_id,
            point: [0.5, 0.5],
            rgb: [138, 92, 9],
            bounds: [0.4, 0.4, 0.6, 0.6],
            overlap: 0.51,
            pose_margin: 0.09,
            stability: 1.0,
            source_region: AssemblySourceRegion {
                size: [1, 1],
                bounds: [0, 0, 1, 1],
                mask: "AQ==".into(),
            },
        };
        let valid = distinct_claims(vec![(2, crop(11)), (3, crop(12)), (2, crop(13))]);
        assert_eq!(
            valid.iter().map(|crop| crop.owner_id).collect::<Vec<_>>(),
            [12]
        );
    }

    #[test]
    fn finds_the_recessed_top_above_the_main_body_without_selecting_the_side_caps() {
        let mut vertices = Vec::new();
        let mut faces = Vec::new();
        let mut owners = Vec::new();
        let mut add_panel = |owner, [left, right]: [f32; 2], [bottom, top]: [f32; 2], z| {
            let i = vertices.len() as u32;
            vertices.extend([
                [left, bottom, z],
                [right, bottom, z],
                [right, top, z],
                [left, top, z],
            ]);
            faces.extend([[i, i + 1, i + 2], [i, i + 2, i + 3]]);
            owners.extend([owner; 2]);
        };
        add_panel(1, [-45., 45.], [-32., 32.], 0.);
        add_panel(1, [-45., 45.], [-32., 32.], 30.);
        add_panel(2, [-34., -10.], [-23., 23.], 48.);
        add_panel(2, [-10., 10.], [-23., 23.], 39.);
        add_panel(2, [10., 34.], [-23., 23.], 48.);
        add_panel(3, [-60., -48.], [17., 28.], 23.);
        add_panel(4, [48., 60.], [17., 28.], 22.);
        assert_eq!(
            recessed_assembly_top(&vertices, &faces, &owners, &[2]),
            Some(2)
        );
        assert_eq!(
            recessed_assembly_top(&vertices, &faces, &owners, &[3, 4]),
            None
        );
        let i = vertices.len() as u32;
        vertices.extend([
            [-34., -23., 48.],
            [34., -23., 48.],
            [34., 23., 48.],
            [-34., 23., 48.],
        ]);
        faces.extend([[i, i + 1, i + 2], [i, i + 2, i + 3]]);
        owners.extend([2; 2]);
        assert_eq!(
            recessed_assembly_top(&vertices, &faces, &owners, &[2]),
            None
        );
    }
}
