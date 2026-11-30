use super::*;
use image::{Rgba, RgbaImage};
use std::sync::atomic::AtomicBool;

fn params(mode: ProjectionMode) -> ProjectionParams {
    ProjectionParams {
        mode,
        anchor: [2., 2., 0.],
        right: [1., 0., 0.],
        up: [0., 1., 0.],
        width_mm: 1.0,
        rotation_deg: 0.0,
        mirror: false,
        color_limit: 16,
    }
}
fn plate() -> ProjectionInput<'static> {
    ProjectionInput {
        vertices: &[[0., 0., 0.], [8., 0., 0.], [8., 8., 0.], [0., 8., 0.]],
        faces: &[[0, 1, 2], [0, 2, 3]],
        face_colors: &[[0, 0, 0, 255]; 2],
        hidden: &[],
    }
}
fn bake(
    input: &ProjectionInput,
    img: &RgbaImage,
    params: &ProjectionParams,
    limit: usize,
) -> Result<ProjectionBake, String> {
    bake_projection(input, img, params, limit, &AtomicBool::new(false))
}
#[test]
fn small_decal_inside_coarse_faces_refines_and_clips_without_cracking_shared_edge() {
    let result = bake(
        &plate(),
        &RgbaImage::from_pixel(1, 1, Rgba([255, 0, 0, 255])),
        &params(ProjectionMode::Local),
        200_000,
    )
    .unwrap();
    assert!(result.covered.contains(&true) && result.covered.contains(&false));
    let mut edges = std::collections::HashMap::new();
    for face in &result.faces {
        for (a, b) in [(face[0], face[1]), (face[1], face[2]), (face[2], face[0])] {
            *edges.entry((a.min(b), a.max(b))).or_insert(0) += 1;
        }
    }
    for ((a, b), count) in edges {
        let a = result.vertices[a as usize];
        let b = result.vertices[b as usize];
        let boundary = (0..2).any(|axis| a[axis] == b[axis] && (a[axis] == 0. || a[axis] == 8.));
        assert_eq!(count, if boundary { 1 } else { 2 });
    }
    for ((face, covered), color) in result
        .faces
        .iter()
        .zip(&result.covered)
        .zip(&result.face_colors)
    {
        if *covered {
            for axis in 0..2 {
                let center = face
                    .iter()
                    .map(|i| result.vertices[*i as usize][axis])
                    .sum::<f32>()
                    / 3.;
                assert!((1.35..=2.65).contains(&center));
            }
        } else {
            assert_eq!(*color, [0, 0, 0, 255]);
        }
    }
}
#[test]
fn local_only_hits_first_visible_surface_even_with_two_nearly_touching_shells() {
    let mut input = plate();
    let vertices = [
        input.vertices,
        &[
            [0., 0., 0.000001],
            [8., 0., 0.000001],
            [8., 8., 0.000001],
            [0., 8., 0.000001],
        ],
    ]
    .concat();
    let faces = [input.faces, &[[4, 5, 6], [4, 6, 7]]].concat();
    input.vertices = &vertices;
    input.faces = &faces;
    input.face_colors = &[[0, 0, 0, 255]; 4];
    let img = RgbaImage::from_pixel(1, 1, Rgba([255, 255, 255, 128]));
    let result = bake(&input, &img, &params(ProjectionMode::Local), 200_000).unwrap();
    assert!(result
        .covered
        .iter()
        .zip(&result.parents)
        .all(|(covered, p)| !*covered || *p >= 2));
    assert!(result.face_colors.contains(&[188, 188, 188, 255]));
    input.hidden = &[false, false, true, true];
    let visible = bake(&input, &img, &params(ProjectionMode::Local), 200_000).unwrap();
    assert!(visible
        .covered
        .iter()
        .zip(&visible.parents)
        .all(|(covered, p)| !*covered || *p < 2));
    let whole = bake(&input, &img, &params(ProjectionMode::Whole), 200_000).unwrap();
    assert!(whole.covered.iter().all(|covered| *covered));
}
#[test]
fn rejected_images_zero_coverage_and_cancelled_jobs_have_no_result() {
    let transparent = RgbaImage::from_pixel(1, 1, Rgba([255, 0, 0, 0]));
    assert!(bake(
        &plate(),
        &transparent,
        &params(ProjectionMode::Local),
        200_000
    )
    .is_err());
    assert!(decode_projection_image(b"not a picture").is_err());
    assert!(bake_projection(
        &plate(),
        &transparent,
        &params(ProjectionMode::Local),
        200_000,
        &AtomicBool::new(true)
    )
    .unwrap_err()
    .contains("cancel"));
}

#[test]
fn fine_geometry_is_spent_on_color_boundaries_before_flat_interiors() {
    // Two equal, disjoint faces in one tile. The first samples solid white,
    // while every texel in the second half of the tile alternates black/white.
    let image = RgbaImage::from_fn(128, 128, |x, _| {
        let v = if x >= 64 && x % 2 == 0 { 0 } else { 255 };
        Rgba([v, v, v, 255])
    });
    let input = ProjectionInput {
        vertices: &[
            [8., -8., 0.],
            [40., -8., 0.],
            [8., -40., 0.],
            [80., -8., 0.],
            [112., -8., 0.],
            [80., -40., 0.],
        ],
        faces: &[[0, 2, 1], [3, 5, 4]],
        face_colors: &[[0, 0, 0, 255]; 2],
        hidden: &[],
    };
    let mut p = params(ProjectionMode::Whole);
    p.width_mm = 128.;
    let result = bake(&input, &image, &p, 200_000).unwrap();
    assert_eq!(result.parents.iter().filter(|&&p| p == 0).count(), 1);
    assert!(result.parents.iter().filter(|&&p| p == 1).count() > 100);
}

fn probes(points: &[([f32; 3], [f32; 3], [f32; 3])]) -> (Vec<[f32; 3]>, Vec<Face>) {
    let mut vertices = Vec::new();
    let mut faces = Vec::new();
    for &(p, tangent, bitangent) in points {
        let id = vertices.len() as u32;
        vertices.extend([
            p,
            std::array::from_fn(|i| p[i] + tangent[i] * 0.00001),
            std::array::from_fn(|i| p[i] + bitangent[i] * 0.00001),
        ]);
        faces.push([id, id + 1, id + 2]);
    }
    (vertices, faces)
}

#[test]
fn axis_markers_and_aspect_match_on_side_bottom_and_diagonal_faces() {
    const X: [f32; 3] = [1., 0., 0.];
    const Y: [f32; 3] = [0., 1., 0.];
    const Z: [f32; 3] = [0., 0., 1.];
    let (verts, faces) = probes(&[
        ([0.5, -0.5, 0.], X, Y),
        ([0., 0.5, -0.5], Y, Z),
        ([-0.5, 0., -0.5], Z, X),
        ([-0.5, -0.5, 0.], Y, X),
        ([1.5, 0.5, -0.5], Y, [-1., 0., 1.]),
        ([2.5, -0.5, 0.], X, Y),
        ([0.5, -1.5, 0.], X, Y),
    ]);
    let colors = vec![[0, 0, 0, 255]; faces.len()];
    let input = ProjectionInput {
        vertices: &verts,
        faces: &faces,
        face_colors: &colors,
        hidden: &[],
    };
    let image = RgbaImage::from_fn(2, 1, |x, _| {
        if x == 0 {
            Rgba([255, 0, 0, 255])
        } else {
            Rgba([0, 0, 255, 255])
        }
    });
    let mut p = params(ProjectionMode::Whole);
    p.width_mm = 2.;
    let normal = bake(&input, &image, &p, 200_000).unwrap();
    for &i in &[0, 1, 2, 3, 5, 6] {
        assert_eq!(normal.face_colors[i], [255, 0, 0, 255]);
    }
    assert_eq!(normal.face_colors[4], [188, 0, 188, 255]);
    p.mirror = true;
    let mirrored = bake(&input, &image, &p, 200_000).unwrap();
    assert_eq!(mirrored.face_colors[5], [0, 0, 255, 255]);
    // Two distinct rows must repeat every 2 mm for a 4x2 image at 4 mm width.
    let image = RgbaImage::from_fn(4, 2, |_, y| {
        if y == 0 {
            Rgba([255, 0, 0, 255])
        } else {
            Rgba([0, 255, 0, 255])
        }
    });
    p.width_mm = 4.;
    p.mirror = false;
    let rows = bake(&input, &image, &p, 200_000).unwrap();
    assert_eq!(rows.face_colors[0], [255, 0, 0, 255]);
    assert_eq!(rows.face_colors[6], [0, 255, 0, 255]);
}

#[test]
fn asymmetric_png_respects_origin_rotation_alpha_and_backface_culling() {
    const X: [f32; 3] = [1., 0., 0.];
    const Y: [f32; 3] = [0., 1., 0.];
    let (v, f) = probes(&[
        ([-1., 1., 0.], X, Y),
        ([1., 1., 0.], X, Y),
        ([-1., -1., 0.], X, Y),
        ([1.5, 1., 0.], Y, X),
    ]);
    let base = [8, 20, 90, 255];
    let input = ProjectionInput {
        vertices: &v,
        faces: &f,
        face_colors: &[base; 4],
        hidden: &[],
    };
    let image = RgbaImage::from_fn(8, 4, |x, y| {
        Rgba(match (x < 4, y < 2) {
            (true, true) => [255, 0, 0, 255],
            (false, true) => [0, 255, 0, 255],
            _ => [255, 0, 255, 0],
        })
    });
    let mut p = params(ProjectionMode::Local);
    p.anchor = [0.; 3];
    p.width_mm = 8.;
    let normal = bake(&input, &image, &p, 200_000).unwrap();
    assert_eq!(
        normal.face_colors,
        [[255, 0, 0, 255], [0, 255, 0, 255], base, base]
    );
    assert_eq!(normal.covered, [true, true, false, false]);
    p.color_limit = 1;
    let reduced = bake(&input, &image, &p, 200_000).unwrap();
    assert_eq!(reduced.palette, [[128, 128, 0]]);
    assert_eq!(reduced.face_colors[2], base);
    p.rotation_deg = 90.;
    p.color_limit = 16;
    let rotated = bake(&input, &image, &p, 200_000).unwrap();
    assert_eq!(rotated.face_colors[2], [255, 0, 0, 255]);
}

#[test]
fn face_budget_preserves_complete_levels_and_allows_explicit_rollback_to_parent_level() {
    let image = RgbaImage::from_fn(2, 1, |x, _| Rgba([x as u8 * 255, 0, 0, 255]));
    let p = params(ProjectionMode::Whole);
    let budget = bake(&plate(), &image, &p, 10).unwrap();
    assert!(budget.warning.is_some());
    assert_eq!(budget.faces.len(), 8);
    let coarse = bake(&plate(), &image, &p, budget.previous_face_count.unwrap()).unwrap();
    assert_eq!(coarse.faces, plate().faces);
    assert_eq!(coarse.previous_face_count, None);
}

#[test]
fn dense_plate_bakes_its_original_faces_in_both_modes() {
    let vertices = [[1.9, 1.9, 0.], [2.1, 1.9, 0.], [2., 2.1, 0.], [8., 8., 0.]];
    let mut faces = vec![[3, 3, 3]; 200_001];
    faces[42] = [0, 1, 2];
    let colors = vec![[0, 0, 0, 255]; faces.len()];
    let input = ProjectionInput {
        vertices: &vertices,
        faces: &faces,
        face_colors: &colors,
        hidden: &[],
    };
    let image = RgbaImage::from_pixel(1, 1, Rgba([255, 0, 0, 255]));
    for mode in [ProjectionMode::Local, ProjectionMode::Whole] {
        let result = bake(&input, &image, &params(mode), faces.len()).unwrap();
        assert_eq!(result.faces, faces);
        assert_eq!(result.face_colors[42], [255, 0, 0, 255]);
        assert_eq!(result.covered.iter().filter(|&&hit| hit).count(), 1);
    }
}

#[test]
fn png_jpeg_and_decode_budgets_use_image_headers() {
    use image::ImageEncoder;
    let mut img = Vec::new();
    image::codecs::jpeg::JpegEncoder::new(&mut img)
        .write_image(&[250, 130, 20], 1, 1, image::ExtendedColorType::Rgb8)
        .unwrap();
    assert_eq!(
        decode_projection_image(&img).unwrap().get_pixel(0, 0)[3],
        255
    );
    img.resize(super::super::texture::MAX_IMAGE_BYTES + 1, 0);
    assert!(decode_projection_image(&img).unwrap_err().contains("8 MiB"));
    for (width, height) in [(4097, 1), (4096, 2049)] {
        let mut png = Vec::new();
        image::codecs::png::PngEncoder::new(&mut png)
            .write_image(
                &vec![0; width as usize * height as usize],
                width,
                height,
                image::ExtendedColorType::L8,
            )
            .unwrap();
        assert!(decode_projection_image(&png).is_err());
    }
}

#[test]
fn projection_decoding_applies_all_eight_camera_orientations_once() {
    use image::ImageEncoder;
    let mut jpg = Vec::new();
    image::codecs::jpeg::JpegEncoder::new_with_quality(&mut jpg, 100)
        .write_image(
            &[5, 25, 45, 65, 85, 105],
            3,
            2,
            image::ExtendedColorType::L8,
        )
        .unwrap();
    let native = decode_projection_image(&jpg).unwrap();
    for orientation in 1..=8 {
        let mut tagged = jpg[..2].to_vec();
        // APP1, Exif + TIFF little-endian, one IFD0 orientation SHORT.
        tagged.extend_from_slice(
            b"\xff\xe1\x00\x22Exif\0\0II\x2a\0\x08\0\0\0\x01\0\x12\x01\x03\0\x01\0\0\0",
        );
        tagged.extend([orientation, 0, 0, 0, 0, 0, 0, 0]);
        tagged.extend_from_slice(&jpg[2..]);
        let result = decode_projection_image(&tagged).unwrap();
        assert_eq!(
            result.dimensions(),
            if orientation < 5 { (3, 2) } else { (2, 3) }
        );
        for (x, y, pixel) in native.enumerate_pixels() {
            let (dx, dy) = match orientation {
                1 => (x, y),
                2 => (2 - x, y),
                3 => (2 - x, 1 - y),
                4 => (x, 1 - y),
                5 => (y, x),
                6 => (1 - y, x),
                7 => (1 - y, 2 - x),
                8 => (y, 2 - x),
                _ => unreachable!(),
            };
            assert_eq!(
                result.get_pixel(dx, dy),
                pixel,
                "EXIF {orientation}, ({x},{y})"
            );
        }
    }
}

#[test]
fn hidden_parallel_walls_do_not_consume_the_front_walls_subdivision_budget() {
    let mut vertices = Vec::new();
    for z in [0., 1., 2., 3.] {
        vertices.extend([[0., 0., z], [8., 0., z], [0., 8., z]]);
    }
    let mut p = params(ProjectionMode::Local);
    p.width_mm = 8.;
    p.anchor = [4., 4., 3.];
    let colors = [[0, 0, 0, 255]; 4];
    let base = ProjectionInput {
        vertices: &vertices,
        faces: &[[9, 10, 11]],
        face_colors: &colors[..1],
        hidden: &[],
    };
    let img = RgbaImage::from_pixel(1, 1, Rgba([230, 20, 30, 255]));
    let reference = bake(&base, &img, &p, 64).unwrap();
    assert_eq!(reference.faces.len(), 64);
    let stacked = ProjectionInput {
        vertices: &vertices,
        faces: &[[0, 1, 2], [3, 4, 5], [6, 7, 8], [9, 10, 11]],
        face_colors: &colors,
        hidden: &[],
    };
    let budget = bake(&stacked, &img, &p, 67).unwrap();
    assert_eq!(
        budget.parents.iter().filter(|&&parent| parent == 3).count(),
        reference.faces.len()
    );
    assert_eq!(
        budget.parents.iter().filter(|&&parent| parent != 3).count(),
        3
    );
    assert!(budget
        .covered
        .iter()
        .zip(budget.parents)
        .all(|(&hit, parent)| hit == (parent == 3)));
}

#[test]
fn a_narrow_gap_between_occluders_still_refines_the_exposed_inner_wall() {
    // All three rear vertices and its centroid are hidden, but there is a
    // vertical opening between x=3.12 and x=3.48. Its walls face away from us.
    let vertices = [
        [0., 0., 0.],
        [8., 0., 0.],
        [0., 8., 0.],
        [3.12, -10., 1.],
        [3.12, 16., 1.],
        [-20., -10., 1.],
        [3.48, -10., 1.],
        [20., -10., 1.],
        [3.48, 16., 1.],
    ];
    let input = ProjectionInput {
        vertices: &vertices,
        faces: &[[0, 1, 2], [3, 5, 4], [6, 8, 7]],
        face_colors: &[[0, 0, 0, 255]; 3],
        hidden: &[],
    };
    let mut p = params(ProjectionMode::Local);
    p.width_mm = 8.;
    p.anchor = [4., 4., 0.];
    let img = RgbaImage::from_pixel(1, 1, Rgba([230, 20, 30, 255]));
    let result = bake(&input, &img, &p, 200_000).unwrap();
    let mut seen = false;
    for ((face, &parent), &hit) in result
        .faces
        .iter()
        .zip(&result.parents)
        .zip(&result.covered)
    {
        if !hit {
            continue;
        }
        seen = true;
        assert_eq!(parent, 0);
        let xs = face.map(|idx| result.vertices[idx as usize][0]);
        assert!(xs.iter().any(|&x| x <= 3.48) && xs.iter().any(|&x| x >= 3.12));
    }
    assert!(seen);
}

#[test]
fn palette_contains_only_colors_assigned_to_covered_faces() {
    // The median-cut box centered at [113,99,97] has no nearest faces after
    // assignment; only the other two representatives are actually printed.
    let colors = [
        [68, 142, 36, 255],
        [66, 193, 70, 255],
        [157, 55, 158, 255],
        [240, 38, 167, 255],
    ];
    let img = RgbaImage::from_fn(12, 1, |x, _| Rgba(colors[(x / 3) as usize]));
    let points: Vec<_> = (0..4)
        .map(|i| ([i as f32 * 3. + 1.5, -0.5, 0.], [1., 0., 0.], [0., 1., 0.]))
        .collect();
    let (vertices, faces) = probes(&points);
    let input = ProjectionInput {
        vertices: &vertices,
        faces: &faces,
        face_colors: &colors,
        hidden: &[],
    };
    let mut p = params(ProjectionMode::Whole);
    p.width_mm = 12.;
    p.color_limit = 3;
    let actual = bake(&input, &img, &p, 200_000).unwrap();
    assert_eq!(actual.palette, [[66, 193, 70], [240, 38, 167]]);
    assert!(actual
        .face_colors
        .iter()
        .all(|c| c[..3] == actual.palette[0] || c[..3] == actual.palette[1]));
}

#[test]
fn a_retriangulated_front_wall_can_completely_cover_a_single_rear_triangle() {
    let vertices = [
        [0., 0., 0.],
        [8., 0., 0.],
        [0., 8., 0.],
        [0., 0., 1.],
        [8., 0., 1.],
        [0., 8., 1.],
        [4., 4., 1.],
    ];
    let input = ProjectionInput {
        vertices: &vertices,
        faces: &[[0, 1, 2], [3, 4, 6], [3, 6, 5]],
        face_colors: &[[0, 0, 0, 255]; 3],
        hidden: &[],
    };
    let mut p = params(ProjectionMode::Local);
    p.width_mm = 8.;
    p.anchor = [4., 4., 1.];
    let result = bake(
        &input,
        &RgbaImage::from_pixel(1, 1, Rgba([255, 0, 0, 255])),
        &p,
        129,
    )
    .unwrap();
    assert_eq!(result.parents.iter().filter(|&&id| id == 0).count(), 1);
    assert_eq!(result.covered.iter().filter(|&&hit| hit).count(), 128);
}

#[test]
fn whole_model_budget_preserves_detail_on_large_faces_instead_of_skipping_all_splits() {
    let p = params(ProjectionMode::Whole);
    let vertices = [
        [0., 0., 0.],
        [8., 0., 0.],
        [0., 8., 0.],
        [10., 0., 0.],
        [11., 0., 0.],
        [10., 1., 0.],
    ];
    let faces = [[0, 1, 2], [3, 4, 5]];
    let input = ProjectionInput {
        vertices: &vertices,
        faces: &faces,
        face_colors: &[[0, 0, 0, 255]; 2],
        hidden: &[],
    };
    let image = RgbaImage::from_fn(64, 64, |x, _| Rgba([(x * 4) as u8, 0, 0, 255]));
    // Both need detail, but there is only space for one complete four-child split.
    let baked = bake(&input, &image, &p, 5).unwrap();
    assert_eq!(baked.parents, [0, 0, 0, 0, 1]);
    assert_eq!(baked.previous_face_count, Some(2));
}
