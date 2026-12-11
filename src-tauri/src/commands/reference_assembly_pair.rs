use image::{imageops, GrayImage, Luma, RgbImage};
use std::collections::{BTreeMap, BTreeSet};
use std::fmt;

use super::reference_assembly_registration::PhotoParity;

#[derive(Clone, Copy, Debug)]
pub(crate) struct PairPlacement {
    pub owner_id: u32,
    pub sibling_group: u32,
    pub center: [f32; 3],
}

#[derive(Clone, Copy, Debug)]
pub(crate) struct PairAnchor {
    pub owner_id: u32,
    pub rgb: [u8; 3],
}

pub(crate) struct PairPhoto<'a> {
    pub image: &'a RgbImage,
    pub source_slot: usize,
    pub origin_id: u64,
    pub parity: PhotoParity,
}

#[derive(Clone, Debug)]
pub(crate) struct PairedWitness {
    pub owner_id: u32,
    pub source_slot: usize,
    pub point: [f64; 2],
    pub rgb: [u8; 3],
    pub bounds: [f64; 4],
    pub hue_distance: f64,
}

pub(super) struct RegisteredSide {
    pub owner_id: u32,
    pub observed_crop: Option<PairedWitness>,
}

#[derive(Debug, PartialEq, Eq)]
pub(crate) enum PairRegistrationError {
    InvalidPlacements,
    InvalidAnchors,
    TargetAnchor,
    AmbiguousTargetPair,
    AmbiguousAnchorFamilies,
}

const PHOTO_SIDE: u32 = 900;
// Re-encodes retain the same material footprint. A nearby swatch can still fall inside its rectangle.
const MIN_SAME_EXPOSURE_IOU: f64 = 2.0 / 3.0;
const TARGET_HUE_RADIUS: f64 = 9.0;
const CROSS_PHOTO_HUE_RADIUS: f64 = 8.0;

impl fmt::Display for PairRegistrationError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(match self {
            Self::InvalidPlacements => "Invalid authored object placements",
            Self::InvalidAnchors => "Invalid independent neighbor materials",
            Self::TargetAnchor => "An editable target cannot supply a neighbor material",
            Self::AmbiguousTargetPair => "No unique lateral target pair",
            Self::AmbiguousAnchorFamilies => "No unique pair of opposite anchor families",
        })
    }
}

impl std::error::Error for PairRegistrationError {}

struct AnchorFamily {
    screen_to_assembly: i8,
    hue: f64,
}

/// Two symmetric parts with independently anchored, mutually opposite photo evidence.
pub(crate) struct AssemblyPair {
    side_owner: [u32; 2],
    families: [AnchorFamily; 2],
}

impl AssemblyPair {
    pub(crate) fn new(
        placements: &[PairPlacement],
        target_owner_ids: &[u32],
        anchors: &[PairAnchor],
    ) -> Result<Self, PairRegistrationError> {
        let mut placed = BTreeMap::new();
        let mut siblings: BTreeMap<u32, Vec<&PairPlacement>> = BTreeMap::new();
        for item in placements {
            if item.owner_id == 0
                || !item.center.iter().all(|n| n.is_finite())
                || placed.insert(item.owner_id, item).is_some()
            {
                return Err(PairRegistrationError::InvalidPlacements);
            }
            siblings.entry(item.sibling_group).or_default().push(item);
        }
        let target: BTreeSet<_> = target_owner_ids.iter().copied().collect();
        if target.len() < 2
            || target.len() != target_owner_ids.len()
            || !target.iter().all(|owner| placed.contains_key(owner))
        {
            return Err(PairRegistrationError::InvalidPlacements);
        }
        let scope: Vec<_> = target.iter().map(|id| placed[id]).collect();
        if scope
            .iter()
            .any(|item| item.sibling_group != scope[0].sibling_group)
        {
            return Err(PairRegistrationError::InvalidPlacements);
        }
        let mut palette = BTreeMap::new();
        for anchor in anchors {
            if target.contains(&anchor.owner_id) {
                return Err(PairRegistrationError::TargetAnchor);
            }
            if !placed.contains_key(&anchor.owner_id)
                || palette.insert(anchor.owner_id, hsv(anchor.rgb)).is_some()
            {
                return Err(PairRegistrationError::InvalidAnchors);
            }
        }

        let mut endpoints = Vec::new();
        for (i, a) in scope.iter().enumerate() {
            for b in &scope[i + 1..] {
                let delta = minus(b.center.map(f64::from), a.center.map(f64::from));
                endpoints.push((delta[0].hypot(delta[1]), *a, *b, delta));
            }
        }
        endpoints.sort_by(|a, b| b.0.total_cmp(&a.0));
        let &(span, first, second, delta) = endpoints
            .first()
            .ok_or(PairRegistrationError::AmbiguousTargetPair)?;
        if span <= 1e-6
            || delta[2].abs() > span * 0.08
            || endpoints.get(1).is_some_and(|other| other.0 > span * 0.90)
        {
            return Err(PairRegistrationError::AmbiguousTargetPair);
        }
        let dominant = if delta[0].abs() >= delta[1].abs() {
            delta[0]
        } else {
            delta[1]
        };
        let axis = [
            delta[0] * dominant.signum() / span,
            delta[1] * dominant.signum() / span,
            0.0,
        ];
        let perpendicular = [axis[1], -axis[0], 0.0];
        let center = midpoint(first.center, second.center);
        let side_owner = if dominant > 0.0 {
            [first.owner_id, second.owner_id]
        } else {
            [second.owner_id, first.owner_id]
        };
        if scope.iter().any(|item| {
            !side_owner.contains(&item.owner_id)
                && dot(minus(item.center.map(f64::from), center), axis).abs() > span * 0.28
        }) {
            return Err(PairRegistrationError::AmbiguousTargetPair);
        }

        let mut inferred = Vec::new();
        for pair in siblings.values() {
            let [a, b] = pair.as_slice() else {
                continue;
            };
            let (Some(&left), Some(&right)) = (palette.get(&a.owner_id), palette.get(&b.owner_id))
            else {
                continue;
            };
            if left.s.min(right.s) < 50 || hue_gap(left.h.into(), right.h.into()) > 9.0 {
                continue;
            }
            let separation = minus(b.center.map(f64::from), a.center.map(f64::from));
            let offset = minus(midpoint(a.center, b.center), center);
            let lateral = dot(separation, axis).abs() / span;
            let longitudinal = dot(offset, perpendicular);
            if !(0.72..=1.22).contains(&lateral)
                || dot(separation, perpendicular).abs() > span * 0.10
                || separation[2].abs() > span * 0.10
                || longitudinal.abs() < span * 0.18
                || dot(offset, axis).abs() > span * 0.10
                || offset[2].abs() > span * 0.22
            {
                continue;
            }
            inferred.push(AnchorFamily {
                screen_to_assembly: if longitudinal > 0.0 { 1 } else { -1 },
                hue: circular_hue([left.h, right.h]),
            });
        }
        let families: [AnchorFamily; 2] = inferred
            .try_into()
            .map_err(|_| PairRegistrationError::AmbiguousAnchorFamilies)?;
        if families[0].screen_to_assembly == families[1].screen_to_assembly
            || hue_gap(families[0].hue, families[1].hue) < 33.0
        {
            return Err(PairRegistrationError::AmbiguousAnchorFamilies);
        }
        Ok(Self {
            side_owner,
            families,
        })
    }

    pub(crate) fn match_photos(&self, photos: &[PairPhoto<'_>]) -> Vec<PairedWitness> {
        if !(2..=5).contains(&photos.len())
            || photos
                .iter()
                .map(|p| p.source_slot)
                .collect::<BTreeSet<_>>()
                .len()
                != photos.len()
        {
            return Vec::new();
        }
        let verified: Vec<_> = photos
            .iter()
            .filter(|photo| photo.parity == PhotoParity::Direct && photo.origin_id != 0)
            .collect();
        if verified
            .iter()
            .map(|photo| photo.origin_id)
            .collect::<BTreeSet<_>>()
            .len()
            < 2
        {
            return Vec::new();
        }
        let views: Vec<_> = verified
            .into_iter()
            .filter_map(|photo| self.analyze(photo))
            .collect();
        let mut proposals = Vec::new();
        for (i, a) in views.iter().enumerate() {
            for b in &views[i + 1..] {
                if a.photo.origin_id == b.photo.origin_id
                    || a.photo.image == b.photo.image
                    || a.family == b.family
                    || a.side == b.side
                {
                    continue;
                }
                let mut shared = None;
                for left in &a.candidates {
                    for right in &b.candidates {
                        let gap = hue_gap(left.hue, right.hue);
                        if gap > CROSS_PHOTO_HUE_RADIUS
                            || self.families.iter().any(|anchor| {
                                hue_gap(left.hue, anchor.hue).min(hue_gap(right.hue, anchor.hue))
                                    <= CROSS_PHOTO_HUE_RADIUS
                            })
                        {
                            continue;
                        }
                        if shared.is_some() {
                            return Vec::new();
                        }
                        shared = Some((a, b, left, right, gap));
                    }
                }
                if let Some(proof) = shared {
                    proposals.push(proof);
                }
            }
        }
        let Some((a, b, left, right, gap)) =
            proposals.iter().min_by(|a, b| a.4.total_cmp(&b.4)).copied()
        else {
            return Vec::new();
        };
        if proposals.iter().any(|p| {
            hue_gap(p.2.hue, left.hue) > CROSS_PHOTO_HUE_RADIUS
                || hue_gap(p.3.hue, right.hue) > CROSS_PHOTO_HUE_RADIUS
        }) {
            return Vec::new();
        }
        [(a, left), (b, right)]
            .into_iter()
            .filter_map(|(view, candidate)| {
                view.witness(self.side_owner[usize::from(view.side > 0)], candidate, gap)
            })
            .collect()
    }

    pub(super) fn registered_side(
        &self,
        image: &RgbImage,
        source_slot: usize,
        gallery: &[RgbImage],
    ) -> Option<RegisteredSide> {
        let mapping = match_direct_origin_mapping(image, gallery)?;
        let archive = gallery.get(mapping.gallery_index)?;
        let crop = |image| {
            self.side_crop(&PairPhoto {
                image,
                source_slot,
                origin_id: mapping.origin,
                parity: PhotoParity::Direct,
            })
        };
        let archived = crop(archive)?;
        // Compare position in the same authenticated exposure. The color must still
        // come from the upload, so a repaint can pass but a moved patch cannot.
        let observed_crop = crop(image)
            .filter(|observed| {
                observed.witness.owner_id == archived.witness.owner_id
                    && same_exposure_crop(observed, &archived, mapping)
            })
            .map(|observed| observed.witness);
        Some(RegisteredSide {
            owner_id: archived.witness.owner_id,
            observed_crop,
        })
    }

    fn side_crop(&self, photo: &PairPhoto<'_>) -> Option<SideMaterial> {
        let view = self.analyze(photo)?;
        let mut candidates = view.candidates.iter().filter(|candidate| {
            self.families
                .iter()
                .all(|anchor| hue_gap(candidate.hue, anchor.hue) > CROSS_PHOTO_HUE_RADIUS)
        });
        let region = candidates.next()?;
        if candidates.next().is_some() {
            return None;
        }
        let witness = view.witness(self.side_owner[usize::from(view.side > 0)], region, 0.0)?;
        let mut footprint = GrayImage::new(view.size.width as u32, view.size.height as u32);
        let width = view.crop.size().width;
        for &member in &region.members {
            let x = (view.crop.left + member % width) as u32;
            let y = (view.crop.top + member / width) as u32;
            footprint.put_pixel(x, y, Luma([1]));
        }
        Some(SideMaterial { witness, footprint })
    }

    fn analyze<'a>(&self, photo: &'a PairPhoto<'a>) -> Option<PartnerView<'a>> {
        if photo.parity != PhotoParity::Direct
            || photo.source_slot == 0
            || photo.origin_id == 0
            || photo.image.width().min(photo.image.height()) < 32
        {
            return None;
        }
        let (resized, size) = thumbnail(photo.image, PHOTO_SIDE);
        let pixels: Vec<_> = resized.pixels().map(|pixel| hsv(pixel.0)).collect();
        let mut studies = self
            .families
            .iter()
            .enumerate()
            .filter_map(|(index, family)| {
                anchor_window(&pixels, size, family.hue).map(|a| (index, a))
            });
        let (family, (sign, crop)) = studies.next()?;
        if studies.next().is_some() {
            return None;
        }
        let side = sign * self.families[family].screen_to_assembly;
        let candidates = crop_candidates(&pixels, size, crop);
        Some(PartnerView {
            photo,
            size,
            family,
            side,
            crop,
            candidates,
        })
    }
}

struct SideMaterial {
    witness: PairedWitness,
    footprint: GrayImage,
}

fn same_exposure_crop(observed: &SideMaterial, archived: &SideMaterial, mapping: DirectOriginMapping) -> bool {
    let image = &observed.footprint;
    let archive = &archived.footprint;
    let uploaded_side = f64::from(image.width().max(image.height()));
    let archive_side = f64::from(archive.width().max(archive.height()));
    // The exposure transform is centered on the full photo, not on the colored region.
    let map_axis = |uploaded: u32, source: u32, offset: f64| -> Vec<u32> {
        let center = f64::from(uploaded - 1) * 0.5;
        let source_center = f64::from(source - 1) * 0.5;
        (0..uploaded)
            .map(|pixel| {
                let centered = (f64::from(pixel) - center) / uploaded_side;
                (((centered - offset) / mapping.scale) * archive_side + source_center).round()
                    as i32 as u32
            })
            .collect()
    };
    let columns = map_axis(image.width(), archive.width(), mapping.offset[0]);
    let rows = map_axis(image.height(), archive.height(), mapping.offset[1]);
    let archived_has = |x: u32, y: u32| {
        archive
            .get_pixel_checked(columns[x as usize], rows[y as usize])
            .is_some_and(|pixel| pixel.0[0] != 0)
    };
    let [x, y] = observed.witness.point;
    let x = (x * f64::from(image.width() - 1)).round() as u32;
    let y = (y * f64::from(image.height() - 1)).round() as u32;
    if x == 0 || y == 0 || x + 1 >= image.width() || y + 1 >= image.height()
        || !(y - 1..=y + 1).all(|row| (x - 1..=x + 1).all(|column| archived_has(column, row)))
    {
        return false;
    }
    let (mut intersection, mut union) = (0, 0);
    for (x, y, pixel) in image.enumerate_pixels() {
        let uploaded = pixel.0[0] != 0;
        let archived = archived_has(x, y);
        intersection += u32::from(uploaded && archived);
        union += u32::from(uploaded || archived);
    }
    union > 0 && f64::from(intersection) >= MIN_SAME_EXPOSURE_IOU * f64::from(union)
}

fn minus(a: [f64; 3], b: [f64; 3]) -> [f64; 3] {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}

fn dot(a: [f64; 3], b: [f64; 3]) -> f64 {
    a.into_iter().zip(b).map(|(x, y)| x * y).sum()
}

fn midpoint(a: [f32; 3], b: [f32; 3]) -> [f64; 3] {
    [
        (f64::from(a[0]) + f64::from(b[0])) * 0.5,
        (f64::from(a[1]) + f64::from(b[1])) * 0.5,
        (f64::from(a[2]) + f64::from(b[2])) * 0.5,
    ]
}

#[derive(Clone, Copy)]
pub(super) struct Hsv {
    pub h: u8,
    pub s: u8,
    pub v: u8,
}

pub(super) fn hsv(rgb: [u8; 3]) -> Hsv {
    let [r, g, b] = rgb.map(f64::from);
    let v = r.max(g).max(b);
    let delta = v - r.min(g).min(b);
    if delta == 0.0 {
        return Hsv {
            h: 0,
            s: 0,
            v: v as u8,
        };
    }
    let sector = if v == r {
        (g - b) / delta
    } else if v == g {
        2.0 + (b - r) / delta
    } else {
        4.0 + (r - g) / delta
    };
    Hsv {
        h: (sector * 30.0).round().rem_euclid(180.0) as u8,
        s: (255.0 * delta / v).round() as u8,
        v: v as u8,
    }
}

fn hue_gap(a: f64, b: f64) -> f64 {
    let gap = (a - b).abs();
    gap.min(180.0 - gap)
}

fn circular_hue(values: impl IntoIterator<Item = u8>) -> f64 {
    let (sin, cos) = values
        .into_iter()
        .fold((0.0, 0.0), |(sum_sin, sum_cos), h| {
            let (s, c) = (f64::from(h) * 2.0).to_radians().sin_cos();
            (sum_sin + s, sum_cos + c)
        });
    sin.atan2(cos).to_degrees().rem_euclid(360.0) * 0.5
}

#[derive(Clone, Copy)]
struct Size {
    width: usize,
    height: usize,
}

impl Size {
    fn len(self) -> usize {
        self.width * self.height
    }
}

#[derive(Clone, Copy)]
struct Rect {
    left: usize,
    top: usize,
    right: usize,
    bottom: usize,
}

impl Rect {
    fn size(self) -> Size {
        Size {
            width: self.right - self.left,
            height: self.bottom - self.top,
        }
    }
}

fn thumbnail(image: &RgbImage, max_size: u32) -> (RgbImage, Size) {
    let scale = (f64::from(max_size) / f64::from(image.width().max(image.height()))).min(1.0);
    let width = (f64::from(image.width()) * scale).round().max(1.0) as u32;
    let height = (f64::from(image.height()) * scale).round().max(1.0) as u32;
    let resized = imageops::resize(image, width, height, imageops::FilterType::Lanczos3);
    (
        resized,
        Size {
            width: width as usize,
            height: height as usize,
        },
    )
}

struct Component {
    bounds: Rect,
    center: [f64; 2],
    area: usize,
}

fn component(members: &[usize], size: Size) -> Component {
    let mut bounds = Rect {
        left: size.width,
        top: size.height,
        right: 0,
        bottom: 0,
    };
    let mut center = [0.0, 0.0];
    for &i in members {
        let x = i % size.width;
        let y = i / size.width;
        bounds.left = bounds.left.min(x);
        bounds.right = bounds.right.max(x + 1);
        bounds.top = bounds.top.min(y);
        bounds.bottom = bounds.bottom.max(y + 1);
        center[0] += x as f64;
        center[1] += y as f64;
    }
    let area = members.len();
    Component {
        bounds,
        center: center.map(|c| c / area as f64),
        area,
    }
}

fn visit_components(
    mut mask: Vec<u8>,
    size: Size,
    diagonal: bool,
    mut visit: impl FnMut(&[usize]),
) {
    let mut queue = Vec::new();
    for i in 0..mask.len() {
        if mask[i] == 0 {
            continue;
        }
        queue.clear();
        queue.push(i);
        mask[i] = 0;
        let mut count = 0;
        while count < queue.len() {
            let current = queue[count];
            count += 1;
            let x = current % size.width;
            let y = current / size.width;
            for dy in -1..=1 {
                for dx in -1..=1 {
                    if dx == 0 && dy == 0 || !diagonal && dx != 0 && dy != 0 {
                        continue;
                    }
                    let Some(next_x) = x.checked_add_signed(dx) else {
                        continue;
                    };
                    let Some(next_y) = y.checked_add_signed(dy) else {
                        continue;
                    };
                    if next_x >= size.width || next_y >= size.height {
                        continue;
                    }
                    let n = next_y * size.width + next_x;
                    if mask[n] != 0 {
                        mask[n] = 0;
                        queue.push(n);
                    }
                }
            }
        }
        visit(&queue);
    }
}

fn morphology(
    input: &[u8],
    lines: usize,
    length: usize,
    line_stride: usize,
    pixel_stride: usize,
    dilate: bool,
) -> Vec<u8> {
    let mut output = vec![0; input.len()];
    for row in 0..lines {
        let offset = row * line_stride;
        for i in 0..length {
            let interval = i.saturating_sub(2)..(i + 3).min(length);
            let index = offset + i * pixel_stride;
            output[index] = u8::from(if dilate {
                interval
                    .clone()
                    .any(|x| input[offset + x * pixel_stride] != 0)
            } else {
                interval
                    .clone()
                    .all(|x| input[offset + x * pixel_stride] != 0)
            });
        }
    }
    output
}

fn close(mask: Vec<u8>, size: Size) -> Vec<u8> {
    let a = morphology(&mask, size.height, size.width, size.width, 1, true);
    let b = morphology(&a, size.width, size.height, 1, size.width, true);
    let c = morphology(&b, size.height, size.width, size.width, 1, false);
    morphology(&c, size.width, size.height, 1, size.width, false)
}

fn anchor_window(data: &[Hsv], size: Size, hue: f64) -> Option<(i8, Rect)> {
    let w = size.width as f64;
    let h = size.height as f64;
    let mask = data
        .iter()
        .map(|&p| u8::from(hue_gap(p.h.into(), hue) <= 18.0 && p.s >= 50 && p.v >= 65))
        .collect();
    let mut components = Vec::new();
    visit_components(close(mask, size), size, true, |pixels| {
        if (pixels.len() as f64) < 0.006 * w * h {
            return;
        }
        let c = component(pixels, size);
        let dim = c.bounds.size();
        let (ww, hh) = (dim.width as f64, dim.height as f64);
        if hh >= 0.10 * h
            && (0.045 * w..=0.39 * w).contains(&ww)
            && (0.25..=1.3).contains(&(ww / hh))
            && c.center[1] >= 0.49 * h
            && c.bounds.left >= 2
            && c.bounds.top >= 2
            && c.bounds.right <= size.width - 2
            && c.bounds.bottom <= size.height - 2
        {
            components.push(c);
        }
    });
    let mut options = Vec::new();
    for (i, a) in components.iter().enumerate() {
        for b in &components[i + 1..] {
            let (left, right) = if a.center[0] < b.center[0] {
                (a, b)
            } else {
                (b, a)
            };
            let pixels = (left.area + right.area) as f64;
            if left.center[0] < 0.48 * w
                && right.center[0] > 0.52 * w
                && right.center[0] - left.center[0] >= 0.33 * w
                && (right.center[1] - left.center[1]).abs() <= 0.23 * h
                && pixels >= 0.03 * w * h
            {
                options.push((pixels, left, right));
            }
        }
    }
    options.sort_by(|a, b| b.0.total_cmp(&a.0));
    let &(total, left, right) = options.first()?;
    if options
        .get(1)
        .is_some_and(|competitor| total < 1.35 * competitor.0)
    {
        return None;
    }
    let (near, far, sign) = if left.area > right.area {
        (left, right, -1)
    } else {
        (right, left, 1)
    };
    let screen_offset = ((w - left.center[0] - right.center[0]) * 0.5 * f64::from(sign)) / w;
    if (near.area as f64) / (far.area as f64) < 1.75 || screen_offset < 0.055 {
        return None;
    }
    let span = near.bounds.size();
    let a = near.center[0] + f64::from(sign) * 0.45 * span.width as f64;
    let b = near.center[0] + f64::from(sign) * 2.05 * span.width as f64;
    let crop = Rect {
        left: a.min(b).round().clamp(0.0, w) as usize,
        right: a.max(b).round().clamp(0.0, w) as usize,
        top: (near.center[1] - 0.60 * span.height as f64)
            .round()
            .clamp(0.0, h) as usize,
        bottom: (near.center[1] + 0.60 * span.height as f64)
            .round()
            .clamp(0.0, h) as usize,
    };
    (crop.left < crop.right && crop.top < crop.bottom).then_some((sign, crop))
}

struct Candidate {
    members: Vec<usize>,
    bounds: Rect,
    hue: f64,
}

fn crop_candidates(data: &[Hsv], size: Size, crop: Rect) -> Vec<Candidate> {
    let grid = crop.size();
    let pixels: Vec<_> = (crop.top..crop.bottom)
        .flat_map(|y| &data[y * size.width + crop.left..y * size.width + crop.right])
        .copied()
        .collect();
    let chromatic: Vec<_> = pixels.iter().map(|p| p.s >= 64 && p.v >= 58).collect();
    let threshold = (grid.len() as f64 * 0.015).ceil().max(12.0) as usize;
    let mut possibilities = Vec::new();
    for hue in (0..180).step_by(5) {
        let mask = pixels
            .iter()
            .zip(&chromatic)
            .map(|(p, &ready)| {
                u8::from(ready && hue_gap(p.h.into(), f64::from(hue)) <= TARGET_HUE_RADIUS)
            })
            .collect();
        visit_components(mask, grid, false, |indices| {
            if indices.len() < threshold {
                return;
            }
            let c = component(indices, grid);
            let dim = c.bounds.size();
            if dim.width < 3 || dim.height < 3 {
                return;
            }
            let mut members = indices.to_vec();
            members.sort_unstable();
            possibilities.push(Candidate {
                bounds: c.bounds,
                hue: circular_hue(members.iter().map(|&i| pixels[i].h)),
                members,
            });
        });
    }
    possibilities.sort_by_key(|item| std::cmp::Reverse(item.members.len()));
    let mut filtered: Vec<Candidate> = Vec::new();
    for candidate in possibilities {
        let duplicate = filtered.iter().any(|earlier| {
            hue_gap(earlier.hue, candidate.hue) <= TARGET_HUE_RADIUS
                && shared_pixels(&earlier.members, &candidate.members) as f64
                    >= 0.62 * candidate.members.len() as f64
        });
        if !duplicate && interior_core(&candidate, grid).is_some() {
            filtered.push(candidate);
        }
    }
    filtered
}

fn shared_pixels(a: &[usize], b: &[usize]) -> usize {
    let (mut i, mut j, mut count) = (0, 0, 0);
    while i < a.len() && j < b.len() {
        match a[i].cmp(&b[j]) {
            std::cmp::Ordering::Less => i += 1,
            std::cmp::Ordering::Greater => j += 1,
            std::cmp::Ordering::Equal => {
                count += 1;
                i += 1;
                j += 1;
            }
        }
    }
    count
}

fn interior_core(candidate: &Candidate, outer: Size) -> Option<[usize; 2]> {
    let size = candidate.bounds.size();
    let mut distance = vec![0; size.len()];
    for &i in &candidate.members {
        let x = i % outer.width - candidate.bounds.left;
        let y = i / outer.width - candidate.bounds.top;
        distance[y * size.width + x] = size.width + size.height;
    }
    for y in 0..size.height {
        for x in 0..size.width {
            let i = y * size.width + x;
            let l = if x > 0 { distance[i - 1] } else { 0 };
            let u = if y > 0 { distance[i - size.width] } else { 0 };
            distance[i] = distance[i].min(1 + l.min(u));
        }
    }
    let mut best = (0, f64::INFINITY, None);
    for y in (0..size.height).rev() {
        for x in (0..size.width).rev() {
            let i = y * size.width + x;
            let r = if x + 1 < size.width {
                distance[i + 1]
            } else {
                0
            };
            let d = if y + 1 < size.height {
                distance[i + size.width]
            } else {
                0
            };
            distance[i] = distance[i].min(1 + r.min(d));
            let center = (x as f64 - (size.width - 1) as f64 * 0.5).powi(2)
                + (y as f64 - (size.height - 1) as f64 * 0.5).powi(2);
            if distance[i] > best.0 || (distance[i] == best.0 && center < best.1) {
                best = (
                    distance[i],
                    center,
                    Some([x + candidate.bounds.left, y + candidate.bounds.top]),
                );
            }
        }
    }
    best.2.filter(|_| best.0 >= 2)
}

struct PartnerView<'a> {
    photo: &'a PairPhoto<'a>,
    size: Size,
    family: usize,
    side: i8,
    crop: Rect,
    candidates: Vec<Candidate>,
}

impl PartnerView<'_> {
    fn witness(&self, owner_id: u32, region: &Candidate, gap: f64) -> Option<PairedWitness> {
        let [x, y] = interior_core(region, self.crop.size())?;
        let w = self.size.width as f64;
        let h = self.size.height as f64;
        let point = [
            (x + self.crop.left) as f64 / (w - 1.0),
            (y + self.crop.top) as f64 / (h - 1.0),
        ];
        let image = self.photo.image;
        let x = (point[0] * f64::from(image.width() - 1)).round() as u32;
        let y = (point[1] * f64::from(image.height() - 1)).round() as u32;
        let b = region.bounds;
        Some(PairedWitness {
            owner_id,
            source_slot: self.photo.source_slot,
            point,
            rgb: image[(x, y)].0,
            bounds: [
                (b.left + self.crop.left) as f64 / w,
                (b.top + self.crop.top) as f64 / h,
                (b.right + self.crop.left) as f64 / w,
                (b.bottom + self.crop.top) as f64 / h,
            ],
            hue_distance: gap * 2.0,
        })
    }
}

/// Match crops, resizes, or re-encodes of one authenticated original photograph.
/// The identifier is scoped to the caller's immutable, ordered gallery.
pub(crate) fn match_pair_origin(
    photo: &RgbImage,
    gallery: &[RgbImage],
) -> Option<(u64, PhotoParity)> {
    let evidence = match_gallery(photo, gallery, false)?;
    Some((evidence.origin, evidence.parity))
}

#[derive(Clone, Copy, Debug)]
pub(super) struct DirectOriginMapping {
    pub origin: u64,
    pub gallery_index: usize,
    pub scale: f64,
    pub offset: [f64; 2],
}

/// Map the winning gallery image into the upload in centered coordinates normalized by
/// each image's longer side. The gallery index can differ from the canonical origin ID.
pub(super) fn match_direct_origin_mapping(
    photo: &RgbImage,
    gallery: &[RgbImage],
) -> Option<DirectOriginMapping> {
    let evidence = match_gallery(photo, gallery, true)?;
    (evidence.parity == PhotoParity::Direct).then_some(DirectOriginMapping {
        origin: evidence.origin,
        gallery_index: evidence.index,
        scale: evidence.fit.scale,
        offset: [evidence.fit.offset_x, evidence.fit.offset_y],
    })
}

/// Resolve only the exposure's handedness. Local geometry still needs its own witness.
pub(super) fn certifies_direct_origin(photo: &RgbImage, gallery: &[RgbImage]) -> bool {
    if let Some(evidence) = match_gallery(photo, gallery, true) {
        return evidence.parity == PhotoParity::Direct;
    }
    if !(1..=24).contains(&gallery.len()) {
        return false;
    }

    let (normalized, exposure) = provenance_exposure(photo);
    let (normalized_gallery, exposure_levels): (Vec<_>, Vec<_>) =
        gallery.iter().map(provenance_exposure).unzip();
    let Some(evidence) = match_gallery(&normalized, &normalized_gallery, true) else {
        return false;
    };
    let archived = exposure_levels[evidence.index];
    let gain = exposure / archived;
    // Exposure compensation keeps the strict color-error limit. Require stronger
    // edge and direction agreement than for an unchanged photo.
    evidence.parity == PhotoParity::Direct
        && (0.75..=1.25).contains(&gain)
        && evidence.fit.error <= MAX_ORIGIN_ERROR
        && evidence.agreement >= 0.90
        && evidence.parity_margin >= 15.0
        && evidence.gallery_margin >= 12.0
}

fn provenance_exposure(photo: &RgbImage) -> (RgbImage, f64) {
    const SAMPLE_PERCENTILE: usize = 85;
    const NORMALIZED_HIGHLIGHT: f64 = 160.0;
    let (mut image, _) = thumbnail(photo, PROVENANCE_SIDE);
    let mut luminance: Vec<_> = image
        .pixels()
        .map(|pixel| grid_luma(pixel.0.map(f64::from)))
        .collect();
    if luminance.is_empty() {
        return (image, 0.0);
    }
    let rank = luminance.len() * SAMPLE_PERCENTILE / 100;
    let level = *luminance.select_nth_unstable_by(rank, f64::total_cmp).1;
    // Scale every channel by the same factor, preserving color ratios and gradient signs.
    let scale = NORMALIZED_HIGHLIGHT / level.max(64.0);
    for pixel in image.pixels_mut() {
        pixel.0 = pixel
            .0
            .map(|channel| (f64::from(channel) * scale).round() as u8);
    }
    (image, level)
}

const PROVENANCE_SIDE: u32 = 84;
const MAX_ORIGIN_ERROR: f64 = 8.0;
const MIN_ORIGIN_MARGIN: f64 = 5.0;
const MIN_PARITY_MARGIN: f64 = 8.0;

#[derive(Clone, Copy)]
struct ProvenanceSample {
    x: f64,
    y: f64,
    rgb: [f64; 3],
    gradient: [f64; 2],
}

struct ProvenanceImage {
    size: Size,
    features: Vec<ProvenanceSample>,
    pixels: Vec<[u8; 3]>,
}

impl ProvenanceImage {
    fn new(photo: &RgbImage) -> Option<Self> {
        if photo.width().min(photo.height()) < 32 {
            return None;
        }
        let (image, size) = thumbnail(photo, PROVENANCE_SIDE);
        let scale = size.width.max(size.height) as f64;
        let mut features = Vec::new();
        for y in (2..size.height - 2).step_by(2) {
            for x in (2..size.width - 2).step_by(2) {
                let read = |a: usize, b: usize| image[(a as u32, b as u32)].0;
                let center = read(x, y);
                let dx = rgb_error(read(x + 1, y), read(x - 1, y));
                let dy = rgb_error(read(x, y + 1), read(x, y - 1));
                if dx.max(dy) >= 14.0 || hsv(center).s >= 75 {
                    features.push(ProvenanceSample {
                        x: (x as f64 - (size.width - 1) as f64 * 0.5) / scale,
                        y: (y as f64 - (size.height - 1) as f64 * 0.5) / scale,
                        rgb: center.map(f64::from),
                        gradient: [
                            grid_luma(read(x + 1, y).map(f64::from))
                                - grid_luma(read(x - 1, y).map(f64::from)),
                            grid_luma(read(x, y + 1).map(f64::from))
                                - grid_luma(read(x, y - 1).map(f64::from)),
                        ],
                    });
                }
            }
        }
        let pixels = image.pixels().map(|p| p.0).collect();
        Some(Self {
            size,
            features,
            pixels,
        })
    }

    fn sample(&self, x: f64, y: f64) -> Option<[f64; 3]> {
        let scale = self.size.width.max(self.size.height) as f64;
        let u = x * scale + (self.size.width - 1) as f64 * 0.5;
        let v = y * scale + (self.size.height - 1) as f64 * 0.5;
        if u < 0.0
            || v < 0.0
            || u >= (self.size.width - 1) as f64
            || v >= (self.size.height - 1) as f64
        {
            return None;
        }
        let xx = u as usize;
        let yy = v as usize;
        let fx = u - xx as f64;
        let fy = v - yy as f64;
        let i = yy * self.size.width + xx;
        let [a, b, c, d] =
            [i, i + 1, i + self.size.width, i + self.size.width + 1].map(|j| self.pixels[j]);
        Some([0, 1, 2].map(|color| {
            let top = f64::from(a[color]) * (1.0 - fx) + f64::from(b[color]) * fx;
            let lower = f64::from(c[color]) * (1.0 - fx) + f64::from(d[color]) * fx;
            top * (1.0 - fy) + lower * fy
        }))
    }
}

fn grid_luma(rgb: [f64; 3]) -> f64 {
    0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
}

fn structure_agreement(
    source: &ProvenanceImage,
    reference: &ProvenanceImage,
    fit: ImageFit,
    sign: f64,
) -> f64 {
    let delta = fit.scale / source.size.width.max(source.size.height) as f64;
    let mut concordance = 0.0;
    let mut source_energy = 0.0;
    let mut photo_energy = 0.0;
    let mut count = 0;
    for sample in &source.features {
        let [u, v] = sample.gradient;
        if u.hypot(v) < 12.0 {
            continue;
        }
        let x = sign * sample.x * fit.scale + fit.offset_x;
        let y = sample.y * fit.scale + fit.offset_y;
        let (Some(l), Some(r), Some(t), Some(b)) = (
            reference.sample(x - sign * delta, y),
            reference.sample(x + sign * delta, y),
            reference.sample(x, y - delta),
            reference.sample(x, y + delta),
        ) else {
            continue;
        };
        let dx = grid_luma(r) - grid_luma(l);
        let dy = grid_luma(b) - grid_luma(t);
        concordance += u * dx + v * dy;
        source_energy += u * u + v * v;
        photo_energy += dx * dx + dy * dy;
        count += 1;
    }
    if count < 48 || source_energy * photo_energy <= 1.0 {
        return 0.0;
    }
    concordance / (source_energy * photo_energy).sqrt()
}

fn rgb_error(a: [u8; 3], b: [u8; 3]) -> f64 {
    a.into_iter()
        .zip(b)
        .map(|(p, q)| f64::from(p.abs_diff(q)))
        .sum::<f64>()
        / 3.0
}

#[derive(Clone, Copy)]
struct ImageFit {
    scale: f64,
    offset_x: f64,
    offset_y: f64,
    error: f64,
}

fn content_error(
    image: &ProvenanceImage,
    anchors: &[ProvenanceSample],
    fit: ImageFit,
    sign: f64,
) -> f64 {
    let mut valid = 0;
    let mut error = 0.0;
    for anchor in anchors {
        let Some(observed) = image.sample(
            sign * anchor.x * fit.scale + fit.offset_x,
            anchor.y * fit.scale + fit.offset_y,
        ) else {
            continue;
        };
        valid += 1;
        let diff = observed
            .into_iter()
            .zip(anchor.rgb)
            .map(|(a, b)| (a - b).abs())
            .sum::<f64>()
            / 3.0;
        error += diff.min(72.0);
    }
    if valid < 60 || (valid as f64) < anchors.len() as f64 * 0.82 {
        return f64::INFINITY;
    }
    error / valid as f64 + 16.0 * (1.0 - valid as f64 / anchors.len() as f64)
}

fn fit_provenance(
    image: &ProvenanceImage,
    source: &ProvenanceImage,
    sign: f64,
    refine: bool,
) -> ImageFit {
    if source.features.len() < 64 {
        return ImageFit {
            scale: 1.0,
            offset_x: 0.0,
            offset_y: 0.0,
            error: f64::INFINITY,
        };
    }
    let reduced: Vec<_> = source.features.iter().step_by(3).copied().collect();
    let coarse_samples = if reduced.len() >= 72 {
        &reduced
    } else {
        &source.features
    };
    let mut best = ImageFit {
        scale: 1.0,
        offset_x: 0.0,
        offset_y: 0.0,
        error: f64::INFINITY,
    };
    for scale_step in -4..=if refine { 6 } else { 4 } {
        for y in -5..=5 {
            for x in -5..=5 {
                let mut fit = ImageFit {
                    scale: 1.0 + f64::from(scale_step) * 0.04,
                    offset_x: f64::from(x) * 0.03,
                    offset_y: f64::from(y) * 0.03,
                    error: 0.0,
                };
                fit.error = content_error(image, coarse_samples, fit, sign);
                if fit.error < best.error {
                    best = fit;
                }
            }
        }
    }
    if !best.error.is_finite() {
        return best;
    }
    let center = best;
    best.error = f64::INFINITY;
    for scale_step in -3..=3 {
        for y in -3..=3 {
            for x in -3..=3 {
                let mut fit = ImageFit {
                    scale: center.scale + f64::from(scale_step) * 0.01,
                    offset_x: center.offset_x + f64::from(x) * 0.0075,
                    offset_y: center.offset_y + f64::from(y) * 0.0075,
                    error: 0.0,
                };
                fit.error = content_error(image, &source.features, fit, sign);
                if fit.error < best.error {
                    best = fit;
                }
            }
        }
    }
    if refine {
        let center = best;
        for scale_step in -3..=3 {
            for y in -3..=3 {
                for x in -3..=3 {
                    let mut fit = ImageFit {
                        scale: center.scale + f64::from(scale_step) * 0.0025,
                        offset_x: center.offset_x + f64::from(x) * 0.0025,
                        offset_y: center.offset_y + f64::from(y) * 0.0025,
                        error: 0.0,
                    };
                    fit.error = content_error(image, &source.features, fit, sign);
                    if fit.error < best.error {
                        best = fit;
                    }
                }
            }
        }
    }
    best
}

struct OriginMatch {
    origin: u64,
    parity: PhotoParity,
    index: usize,
    fit: ImageFit,
    agreement: f64,
    parity_margin: f64,
    gallery_margin: f64,
}

fn match_gallery(photo: &RgbImage, gallery: &[RgbImage], refine: bool) -> Option<OriginMatch> {
    if !(1..=24).contains(&gallery.len()) {
        return None;
    }
    let actual = ProvenanceImage::new(photo)?;
    let mut sources = Vec::new();
    for (index, picture) in gallery.iter().enumerate() {
        if gallery[..index].contains(picture) {
            continue;
        }
        if let Some(provenance) = ProvenanceImage::new(picture) {
            sources.push((index, provenance));
        }
    }
    let mut ratings: Vec<_> = sources
        .iter()
        .map(|(index, source)| {
            (
                *index,
                fit_provenance(&actual, source, 1.0, refine),
                fit_provenance(&actual, source, -1.0, refine),
            )
        })
        .collect();
    ratings.sort_by(|a, b| {
        a.1.error
            .min(a.2.error)
            .total_cmp(&b.1.error.min(b.2.error))
    });
    let &(index, positive, reflected) = ratings.first()?;
    let direct = positive.error < reflected.error;
    let fit = if direct { positive } else { reflected };
    let winning_error = fit.error;
    let parity_margin = (positive.error - reflected.error).abs();
    if winning_error > 15.0 || parity_margin < MIN_PARITY_MARGIN {
        return None;
    }
    let source = &sources.iter().find(|(i, _)| *i == index)?.1;
    let sign = if direct { 1.0 } else { -1.0 };
    let agreement = structure_agreement(source, &actual, fit, sign);
    if agreement < 0.78 {
        return None;
    }

    let mut gallery_margin = f64::INFINITY;
    let mut canonical_index = index;
    for &(other, forward, reverse) in &ratings[1..] {
        let error = forward.error.min(reverse.error);
        // A re-encoded copy may also win against the upload. Match the album
        // entries to one another before assigning them the same exposure ID.
        if error <= 15.0 && direct == (forward.error < reverse.error) {
            let candidate = &sources.iter().find(|(i, _)| *i == other)?.1;
            if same_exposure(source, candidate) && same_exposure(candidate, source) {
                canonical_index = canonical_index.min(other);
                continue;
            }
        }
        gallery_margin = gallery_margin.min(error - winning_error);
    }
    if gallery_margin < MIN_ORIGIN_MARGIN {
        return None;
    }
    // Exposure changes require especially strong local structure and margin.
    if winning_error > MAX_ORIGIN_ERROR
        && (agreement < 0.88 || parity_margin < 15.0 || gallery_margin < 15.0)
    {
        return None;
    }
    Some(OriginMatch {
        origin: canonical_index as u64 + 1,
        parity: if direct {
            PhotoParity::Direct
        } else {
            PhotoParity::Reflected
        },
        index,
        fit,
        agreement,
        parity_margin,
        gallery_margin,
    })
}

fn same_exposure(a: &ProvenanceImage, b: &ProvenanceImage) -> bool {
    let direct = fit_provenance(b, a, 1.0, false);
    if direct.error > 15.0 || structure_agreement(a, b, direct, 1.0) < 0.88 {
        return false;
    }
    let mirror = fit_provenance(b, a, -1.0, false);
    mirror.error - direct.error >= 15.0
}

#[cfg(test)]
mod tests {
    use super::*;

    const PLACEMENTS: [PairPlacement; 7] = [
        PairPlacement {
            owner_id: 100,
            sibling_group: 1,
            center: [-50.0, 0.0, 20.0],
        },
        PairPlacement {
            owner_id: 200,
            sibling_group: 1,
            center: [50.0, 0.0, 20.0],
        },
        PairPlacement {
            owner_id: 300,
            sibling_group: 1,
            center: [0.0, -27.0, 48.0],
        },
        PairPlacement {
            owner_id: 75,
            sibling_group: 2,
            center: [-46.0, -30.0, 20.0],
        },
        PairPlacement {
            owner_id: 340,
            sibling_group: 2,
            center: [46.0, -30.0, 20.0],
        },
        PairPlacement {
            owner_id: 145,
            sibling_group: 3,
            center: [-45.0, 26.0, 21.0],
        },
        PairPlacement {
            owner_id: 251,
            sibling_group: 3,
            center: [45.0, 26.0, 21.0],
        },
    ];
    const PALETTE: [PairAnchor; 4] = [
        PairAnchor {
            owner_id: 75,
            rgb: [229, 86, 145],
        },
        PairAnchor {
            owner_id: 340,
            rgb: [229, 86, 145],
        },
        PairAnchor {
            owner_id: 145,
            rgb: [244, 191, 11],
        },
        PairAnchor {
            owner_id: 251,
            rgb: [244, 191, 11],
        },
    ];

    fn photo(anchor: [u8; 3], patch: [u8; 3]) -> RgbImage {
        let mut result = RgbImage::from_pixel(260, 240, image::Rgb([238, 238, 236]));
        for (xs, ys, color) in [
            (67..118, 124..194, anchor),
            (208..240, 120..166, anchor),
            (34..47, 129..181, patch),
        ] {
            for x in xs {
                for y in ys.clone() {
                    result.put_pixel(x, y, image::Rgb(color));
                }
            }
        }
        result
    }

    #[test]
    fn single_side_needs_the_archived_footprint_even_with_the_same_bounds() {
        let analyzer = AssemblyPair::new(&PLACEMENTS, &[100, 200, 300], &PALETTE).unwrap();
        let blue = [48, 104, 214];
        let archive = photo(PALETTE[0].rgb, blue);
        let gallery = [archive.clone()];
        let mut changed = archive.clone();
        for x in 38..47 {
            for y in 134..176 {
                changed.put_pixel(x, y, image::Rgb([238, 238, 236]));
            }
        }

        let original = analyzer.registered_side(&archive, 1, &gallery).unwrap();
        assert_eq!(original.observed_crop.unwrap().rgb, blue);
        let changed = analyzer.registered_side(&changed, 1, &gallery).unwrap();
        assert_eq!(changed.owner_id, original.owner_id);
        assert!(changed.observed_crop.is_none());
    }

    #[test]
    fn direct_origin_recognizes_moderate_exposure_changes_without_overriding_handedness() {
        let mut original = RgbImage::from_pixel(256, 220, image::Rgb([211, 219, 223]));
        for (x, y, pixel) in original.enumerate_pixels_mut() {
            let left = (19..125).contains(&x) && (28..142).contains(&y);
            let right = (154..234).contains(&x) && (73..196).contains(&y);
            let notch = (107..177).contains(&x) && (20..56).contains(&y);
            if left || right || notch {
                let value = ((x / 11 + y / 13) % 4 * 20) as u8;
                *pixel = if left {
                    image::Rgb([100 + value, 42 + value, 30 + value])
                } else if right {
                    image::Rgb([20 + value, 59 + value, 113 + value])
                } else {
                    image::Rgb([58 + value, 88 + value, 36 + value])
                };
            }
        }
        let gallery = [original.clone()];
        let exposed = |gain: f64| {
            RgbImage::from_fn(original.width(), original.height(), |x, y| {
                image::Rgb(
                    original[(x, y)]
                        .0
                        .map(|v| (f64::from(v) * gain).round() as u8),
                )
            })
        };
        let darkened = exposed(0.81);

        assert!(certifies_direct_origin(&original, &gallery));
        assert!(certifies_direct_origin(&darkened, &gallery));
        assert!(!certifies_direct_origin(
            &imageops::flip_horizontal(&darkened),
            &gallery
        ));
        assert!(!certifies_direct_origin(&exposed(0.55), &gallery));
    }

    #[test]
    fn distinct_authored_sides_need_distinct_direct_photos_and_corresponding_material() {
        let analyzer = AssemblyPair::new(&PLACEMENTS, &[200, 300, 100], &PALETTE).unwrap();
        let blue = [48, 104, 214];
        let a = photo(PALETTE[0].rgb, blue);
        let b = photo(PALETTE[2].rgb, blue);
        let left = PairPhoto {
            image: &a,
            source_slot: 4,
            origin_id: 1,
            parity: PhotoParity::Direct,
        };
        let right = PairPhoto {
            image: &b,
            source_slot: 2,
            origin_id: 2,
            parity: PhotoParity::Direct,
        };
        let result = analyzer.match_photos(&[left, right]);
        assert_eq!(
            result
                .iter()
                .map(|o| (o.owner_id, o.source_slot))
                .collect::<Vec<_>>(),
            [(100, 4), (200, 2)]
        );
        assert!(result.iter().all(|w| w.rgb == blue && w.point[0] < 0.2));

        for (parity, origin) in [
            (PhotoParity::Direct, 1),
            (PhotoParity::Unknown, 2),
            (PhotoParity::Reflected, 2),
        ] {
            let a = PairPhoto {
                image: &a,
                source_slot: 4,
                origin_id: 1,
                parity: PhotoParity::Direct,
            };
            let b = PairPhoto {
                image: &b,
                source_slot: 2,
                origin_id: origin,
                parity,
            };
            assert!(analyzer.match_photos(&[a, b]).is_empty());
        }
    }

    #[test]
    fn fails_closed_when_targets_supply_their_palette_or_target_placement_is_wrong() {
        let mut palette = PALETTE.to_vec();
        palette.push(PairAnchor {
            owner_id: 300,
            rgb: [255, 50, 90],
        });
        assert_eq!(
            AssemblyPair::new(&PLACEMENTS, &[100, 200, 300], &palette).err(),
            Some(PairRegistrationError::TargetAnchor),
        );
        assert!(AssemblyPair::new(&PLACEMENTS, &[100, 9999], &PALETTE).is_err());
    }
    #[test]
    fn the_material_of_a_known_neighbor_cannot_be_reused_as_target_evidence() {
        let analyzer = AssemblyPair::new(&PLACEMENTS, &[100, 200, 300], &PALETTE).unwrap();
        let copied = PALETTE[2].rgb;
        let front = photo(PALETTE[0].rgb, copied);
        let rear = photo(PALETTE[2].rgb, copied);
        let left = PairPhoto {
            image: &front,
            source_slot: 1,
            origin_id: 1,
            parity: PhotoParity::Direct,
        };
        let right = PairPhoto {
            image: &rear,
            source_slot: 2,
            origin_id: 2,
            parity: PhotoParity::Direct,
        };
        assert!(analyzer.match_photos(&[left, right]).is_empty());
    }
}
