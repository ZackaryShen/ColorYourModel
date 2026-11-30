use super::visibility::intersects_rectangle;
use super::{check_cancelled, corners, Face, Frame, Point, ProjectionInput, Sampler, Visibility};
use std::collections::HashMap;
use std::sync::atomic::AtomicBool;

pub(super) struct Refined {
    pub vertices: Vec<[f32; 3]>,
    pub faces: Vec<Face>,
    pub parents: Vec<u32>,
    pub previous_face_count: Option<usize>,
    pub warning: Option<String>,
}
type Edge = (u32, u32);
fn edges([a, b, c]: Face) -> [Edge; 3] {
    [
        (a.min(b), a.max(b)),
        (b.min(c), b.max(c)),
        (c.min(a), c.max(a)),
    ]
}

fn needs_split(
    tri: [Point; 3],
    frame: &Frame,
    sampler: &Sampler,
    visibility: Option<&Visibility>,
    parent: u32,
) -> bool {
    if let Some(view) = visibility {
        let uv = tri.map(|v| frame.local(v));
        if !intersects_rectangle(uv) {
            return false;
        }
        // Even a single opaque pixel needs spatial resolution at the decal
        // boundary and on surfaces partly behind another object.
        let extent = if sampler
            .detail
            .flat_patch(uv.map(|p| [p.x, p.y]), sampler.wrap)
        {
            [8., 8.]
        } else {
            [
                f64::from(sampler.image.width().max(8)),
                f64::from(sampler.image.height().max(8)),
            ]
        };
        let large = (0..3).any(|i| {
            (0..2).any(|axis| (uv[i][axis] - uv[(i + 1) % 3][axis]).abs() * extent[axis] > 1.)
        });
        return large && !view.fully_obscured(parent, uv);
    }
    if sampler.detail.uniform() {
        return false;
    }
    let texel_mm = frame.width / f64::from(sampler.image.width());
    let large = (0..3).any(|i| (tri[i] - tri[(i + 1) % 3]).norm_squared() > texel_mm * texel_mm);
    let normal = (tri[1] - tri[0]).cross(&(tri[2] - tri[0]));
    large
        && (0..3).any(|axis| {
            normal[axis] != 0.
                && !sampler.detail.flat_patch(
                    tri.map(|p| frame.whole_uv(p, axis, normal[axis].signum())),
                    sampler.wrap,
                )
        })
}

// Coarse triangles crossing a high-contrast vein lose the most detail when
// represented by one print colour. Group comparable errors so the budget cut
// applies at a single threshold and is independent of face iteration order.
fn detail_priority(tri: [Point; 3], frame: &Frame, sampler: &Sampler) -> i32 {
    let [a, b, c] = tri;
    let normal = (b - a).cross(&(c - a));
    let size = (a - b)
        .norm_squared()
        .max((b - c).norm_squared())
        .max((c - a).norm_squared())
        .sqrt();
    let mut lo = [f32::INFINITY; 4];
    let mut hi = [f32::NEG_INFINITY; 4];
    for p in [a, b, c, (a + b + c) / 3.] {
        let sample = sampler.triplanar(frame, p, normal);
        for i in 0..4 {
            lo[i] = lo[i].min(sample[i]);
            hi[i] = hi[i].max(sample[i]);
        }
    }
    // Keep a size term even where four probes miss a fine image feature.
    let contrast = (0..4).map(|i| hi[i] - lo[i]).fold(0.0_f32, f32::max);
    let error = size * (1. + 8. * f64::from(contrast));
    (error.log2() * 8.).floor() as i32
}

fn fit_whole_level(
    mesh: &Refined,
    candidates: &[usize],
    frame: &Frame,
    sampler: &Sampler,
    budget: usize,
    midpoints: &mut HashMap<Edge, Option<u32>>,
    cancelled: &AtomicBool,
) -> Result<usize, String> {
    let mut incidence = HashMap::<Edge, usize>::new();
    for &face in &mesh.faces {
        for edge in edges(face) {
            if midpoints.contains_key(&edge) {
                *incidence.entry(edge).or_default() += 1;
            }
        }
    }
    let mut ranked = Vec::with_capacity(candidates.len());
    for &i in candidates {
        check_cancelled(cancelled)?;
        ranked.push((
            detail_priority(corners(&mesh.vertices, mesh.faces[i]), frame, sampler),
            i,
        ));
    }
    ranked.sort_unstable_by(|a, b| b.0.cmp(&a.0));
    midpoints.clear();
    let mut count = mesh.faces.len();
    for group in ranked.chunk_by(|a, b| a.0 == b.0) {
        check_cancelled(cancelled)?;
        let mut added = Vec::new();
        let mut cost = 0;
        for &(_, i) in group {
            for edge in edges(mesh.faces[i]) {
                if let std::collections::hash_map::Entry::Vacant(slot) = midpoints.entry(edge) {
                    slot.insert(None);
                    added.push(edge);
                    cost += incidence[&edge];
                }
            }
        }
        if count + cost > budget {
            for edge in added {
                midpoints.remove(&edge);
            }
            break;
        }
        count += cost;
    }
    Ok(count)
}

pub(super) fn refine(
    input: &ProjectionInput,
    frame: &Frame,
    sampler: &Sampler,
    visibility: Option<&Visibility>,
    budget: usize,
    cancelled: &AtomicBool,
) -> Result<Refined, String> {
    let mut mesh = Refined {
        vertices: input.vertices.to_vec(),
        faces: input.faces.to_vec(),
        parents: (0..input.faces.len() as u32).collect(),
        previous_face_count: None,
        warning: None,
    };
    loop {
        let mut midpoints: HashMap<Edge, Option<u32>> = HashMap::new();
        let mut whole_candidates = Vec::new();
        for (i, (&face, &parent)) in mesh.faces.iter().zip(&mesh.parents).enumerate() {
            check_cancelled(cancelled)?;
            if visibility.is_some_and(|view| !view.can_receive(parent)) {
                continue;
            }
            if needs_split(
                corners(&mesh.vertices, face),
                frame,
                sampler,
                visibility,
                parent,
            ) {
                if mesh.faces.len() == budget {
                    mesh.warning = Some("Subdivision limited by the face budget".into());
                    return Ok(mesh);
                }
                if visibility.is_none() {
                    whole_candidates.push(i);
                }
                for edge in edges(face) {
                    midpoints.insert(edge, None);
                }
            }
        }
        if midpoints.is_empty() {
            break;
        }
        // Count red splits and all neighbour transitions before writing geometry.
        let mut next_count = mesh.faces.len()
            + mesh
                .faces
                .iter()
                .map(|&face| {
                    edges(face)
                        .iter()
                        .filter(|e| midpoints.contains_key(e))
                        .count()
                })
                .sum::<usize>();
        let at_budget = next_count > budget;
        if at_budget {
            if visibility.is_none() {
                next_count = fit_whole_level(
                    &mesh,
                    &whole_candidates,
                    frame,
                    sampler,
                    budget,
                    &mut midpoints,
                    cancelled,
                )?;
            }
            mesh.warning = Some(format!("Subdivision limited by the {budget}-face budget. Enlarge the pattern for more detail."));
            if visibility.is_some() || midpoints.is_empty() {
                break;
            }
        }
        let mut next_faces = Vec::with_capacity(next_count);
        let mut next_parents = Vec::with_capacity(next_count);
        let old_vertex_count = mesh.vertices.len();
        for (&face, &parent) in mesh.faces.iter().zip(&mesh.parents) {
            check_cancelled(cancelled)?;
            let mids = edges(face).map(|edge| {
                midpoints.get_mut(&edge).map(|id| {
                    *id.get_or_insert_with(|| {
                        let a = mesh.vertices[edge.0 as usize];
                        let b = mesh.vertices[edge.1 as usize];
                        let midpoint = std::array::from_fn(|axis| {
                            ((f64::from(a[axis]) + f64::from(b[axis])) * 0.5) as f32
                        });
                        let id = mesh.vertices.len() as u32;
                        mesh.vertices.push(midpoint);
                        id
                    })
                })
            });
            let first_child = next_faces.len();
            split(face, mids, &mut next_faces);
            let children = &next_faces[first_child..];
            if children.len() > 1 {
                let normal = |f: Face| {
                    let [a, b, c] = corners(&mesh.vertices, f);
                    (b - a).cross(&(c - a))
                };
                let original = normal(face);
                if children.iter().any(|&f| normal(f).dot(&original) <= 0.) {
                    mesh.vertices.truncate(old_vertex_count);
                    mesh.warning = Some("Stopped subdivision at model coordinate precision".into());
                    return Ok(mesh);
                }
            }
            next_parents.resize(next_faces.len(), parent);
        }
        mesh.previous_face_count = Some(mesh.faces.len());
        mesh.faces = next_faces;
        mesh.parents = next_parents;
        if at_budget {
            break;
        }
    }
    Ok(mesh)
}

fn split(face: Face, mids: [Option<u32>; 3], out: &mut Vec<Face>) {
    let [a, b, c] = face;
    match mids {
        [None, None, None] => out.push(face),
        [Some(ab), Some(bc), Some(ca)] => {
            out.extend([[a, ab, ca], [ab, b, bc], [ca, bc, c], [ab, bc, ca]])
        }
        // Rotate cyclically to cover all one- and two-edge transition patterns
        // with the same winding as the parent.
        _ => {
            for i in 0..3 {
                let j = (i + 1) % 3;
                let k = (i + 2) % 3;
                let (Some(ab), None) = (mids[i], mids[k]) else {
                    continue;
                };
                let (a, b, c) = (face[i], face[j], face[k]);
                match mids[j] {
                    None => out.extend([[a, ab, c], [ab, b, c]]),
                    Some(bc) => out.extend([[ab, b, bc], [a, ab, bc], [a, bc, c]]),
                }
                break;
            }
        }
    }
}
