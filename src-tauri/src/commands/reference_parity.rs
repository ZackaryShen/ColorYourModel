//! Image orientation relative to a caller-trusted gallery.
//!
//! Inputs are displayed RGB pixels with orientation metadata already applied.
//! A match identifies the image and its horizontal parity. Camera viewpoint
//! and the mapping from image left to model left belong to the caller.

use image::{imageops, RgbImage};

const SIDE: u32 = 160;
const ROW_BYTES: usize = SIDE as usize * 3;
const PIXEL_BYTES: usize = ROW_BYTES * SIDE as usize;

// All errors are mean per-channel differences on the 0–255 RGB scale.
// Controlled originals, resizes and JPEG re-encodes scored below 1.2, while
// the measured original/reflection separation exceeded 14.7. The gates keep
// margin from those observations and abstain when multiple gallery entries fit.
const MAX_MATCH_ERROR: f64 = 3.0;
const MIN_PARITY_MARGIN: f64 = 8.0;
const MIN_GALLERY_MARGIN: f64 = 5.0;
// A log ratio is symmetric and allows about 2% aspect change from rounding.
const MAX_LOG_ASPECT_DIFFERENCE: f64 = 0.02;

#[derive(Clone, Debug)]
pub(crate) struct ReferenceThumbnail {
    log_aspect: f64,
    rgb: Box<[u8]>,
}

impl ReferenceThumbnail {
    pub(crate) fn from_image(image: &RgbImage) -> Option<Self> {
        let (width, height) = image.dimensions();
        if width == 0 || height == 0 {
            return None;
        }
        let normalized = imageops::resize(image, SIDE, SIDE, imageops::FilterType::Lanczos3);
        Some(Self {
            log_aspect: (f64::from(width) / f64::from(height)).ln(),
            rgb: normalized.into_raw().into_boxed_slice(),
        })
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub(crate) struct ParityEvidence {
    pub(crate) gallery_index: usize,
    pub(crate) mean_error: f64,
    /// Opposite-parity error minus the winning error.
    pub(crate) parity_margin: f64,
    /// Best error from another aspect-compatible gallery entry, minus the winning error.
    pub(crate) gallery_margin: Option<f64>,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub(crate) enum ReferenceParity {
    Direct(ParityEvidence),
    Reflected(ParityEvidence),
    Unknown,
}

pub(crate) fn match_reference(
    reference: &RgbImage,
    gallery: &[ReferenceThumbnail],
) -> ReferenceParity {
    if gallery.is_empty() {
        return ReferenceParity::Unknown;
    }
    let Some(reference) = ReferenceThumbnail::from_image(reference) else {
        return ReferenceParity::Unknown;
    };

    let mut best = None::<(bool, ParityEvidence)>;
    let mut runner_up = None::<f64>;
    for (gallery_index, thumbnail) in gallery.iter().enumerate() {
        if (reference.log_aspect - thumbnail.log_aspect).abs() > MAX_LOG_ASPECT_DIFFERENCE {
            continue;
        }
        let (direct_error, reflected_error) = compare(&reference, thumbnail);
        let mean_error = direct_error.min(reflected_error);
        let evidence = ParityEvidence {
            gallery_index,
            mean_error,
            parity_margin: (direct_error - reflected_error).abs(),
            gallery_margin: None,
        };
        if best.is_none_or(|(_, previous)| mean_error < previous.mean_error) {
            if let Some((_, previous)) = best.replace((direct_error <= reflected_error, evidence)) {
                runner_up = Some(previous.mean_error);
            }
        } else {
            runner_up = Some(runner_up.map_or(mean_error, |previous| previous.min(mean_error)));
        }
    }

    let Some((direct, mut evidence)) = best else {
        return ReferenceParity::Unknown;
    };
    evidence.gallery_margin = runner_up.map(|other| other - evidence.mean_error);
    if evidence.mean_error > MAX_MATCH_ERROR
        || evidence.parity_margin < MIN_PARITY_MARGIN
        || evidence
            .gallery_margin
            .is_some_and(|margin| margin < MIN_GALLERY_MARGIN)
    {
        return ReferenceParity::Unknown;
    }
    if direct {
        ReferenceParity::Direct(evidence)
    } else {
        ReferenceParity::Reflected(evidence)
    }
}

fn compare(reference: &ReferenceThumbnail, gallery: &ReferenceThumbnail) -> (f64, f64) {
    let mut direct_error = 0u32;
    let mut reflected_error = 0u32;
    for (reference_row, gallery_row) in reference
        .rgb
        .chunks_exact(ROW_BYTES)
        .zip(gallery.rgb.chunks_exact(ROW_BYTES))
    {
        let original = gallery_row.chunks_exact(3);
        let reflected = gallery_row.rchunks_exact(3);
        for ((actual, expected), mirror) in
            reference_row.chunks_exact(3).zip(original).zip(reflected)
        {
            for channel in 0..3 {
                direct_error += u32::from(actual[channel].abs_diff(expected[channel]));
                reflected_error += u32::from(actual[channel].abs_diff(mirror[channel]));
            }
        }
    }
    (
        f64::from(direct_error) / PIXEL_BYTES as f64,
        f64::from(reflected_error) / PIXEL_BYTES as f64,
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use image::{imageops, Rgb};

    fn asymmetric_photo() -> RgbImage {
        RgbImage::from_fn(200, 160, |x, y| {
            if x < 60 && y < 110 {
                Rgb([210, 90, 45])
            } else if x > 160 && y > 30 {
                Rgb([38, 100, 215])
            } else {
                Rgb([145, 155, 175])
            }
        })
    }

    fn signature(image: &RgbImage) -> ReferenceThumbnail {
        ReferenceThumbnail::from_image(image).unwrap()
    }

    #[test]
    fn picks_the_matching_gallery_index_and_reports_direct_evidence() {
        let photo = asymmetric_photo();
        let gallery = [
            signature(&RgbImage::from_pixel(200, 160, Rgb([0, 0, 0]))),
            signature(&photo),
        ];
        let ReferenceParity::Direct(evidence) = match_reference(&photo, &gallery) else {
            panic!("the supplied original image must match directly");
        };
        assert_eq!(evidence.gallery_index, 1);
        assert_eq!(evidence.mean_error, 0.0);
        assert!(evidence.parity_margin > 8.0);
        assert!(evidence.gallery_margin.unwrap() > 5.0);
    }

    #[test]
    fn detects_a_horizontal_reflection() {
        let photo = asymmetric_photo();
        let reflected = imageops::flip_horizontal(&photo);
        let ReferenceParity::Reflected(evidence) =
            match_reference(&reflected, &[signature(&photo)])
        else {
            panic!("the flipped photo must match the reflected gallery image");
        };
        assert_eq!(evidence.gallery_index, 0);
        assert!(evidence.mean_error < 0.1);
        assert_eq!(evidence.gallery_margin, None);
    }

    #[test]
    fn abstains_when_reflection_does_not_change_the_picture() {
        let photo = RgbImage::from_fn(200, 160, |_, y| Rgb([y as u8, 75, 125]));
        assert_eq!(
            match_reference(&photo, &[signature(&photo)]),
            ReferenceParity::Unknown
        );
    }

    #[test]
    fn abstains_when_two_gallery_entries_are_too_similar() {
        let photo = asymmetric_photo();
        let mut near_copy = photo.clone();
        near_copy.put_pixel(70, 70, Rgb([150, 160, 175]));
        let gallery = [signature(&photo), signature(&near_copy)];
        assert_eq!(match_reference(&photo, &gallery), ReferenceParity::Unknown);
    }

    #[test]
    fn abstains_after_shape_distortion_or_with_an_unrelated_photo() {
        let photo = asymmetric_photo();
        let distorted = imageops::resize(&photo, 190, 160, imageops::FilterType::Lanczos3);
        let gallery = [signature(&photo)];
        assert_eq!(
            match_reference(&distorted, &gallery),
            ReferenceParity::Unknown
        );
        let unrelated = RgbImage::from_pixel(200, 160, Rgb([255, 255, 255]));
        assert_eq!(
            match_reference(&unrelated, &gallery),
            ReferenceParity::Unknown
        );
    }

    #[test]
    fn empty_inputs_never_match() {
        let photo = asymmetric_photo();
        let empty = RgbImage::new(1, 0);
        assert!(ReferenceThumbnail::from_image(&empty).is_none());
        assert_eq!(
            match_reference(&empty, &[signature(&photo)]),
            ReferenceParity::Unknown
        );
        assert_eq!(match_reference(&photo, &[]), ReferenceParity::Unknown);
    }
}
