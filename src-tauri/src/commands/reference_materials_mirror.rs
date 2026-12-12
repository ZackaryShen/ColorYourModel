//! Find possible opposite-side trim using only the neutral assembly geometry.
use crate::mesh::model::MeshModel;
use std::collections::HashMap;

fn median(values: &mut [f32]) -> f32 {
    values.sort_unstable_by(f32::total_cmp);
    (values[values.len() / 2] + values[(values.len() - 1) / 2]) * 0.5
}

fn symmetry_plane(mesh: &MeshModel, axis: usize, diagonal: f32) -> Option<f32> {
    let long = 1 - axis;
    let min = mesh.bbox.min;
    let span = mesh.bbox.max[axis] - min[axis];
    if span >= 0.8 * (mesh.bbox.max[long] - min[long]) {
        return None;
    }
    let cell = diagonal * 0.012;
    let mut columns = HashMap::new();
    for v in &mesh.vertices {
        let key = [long, 2].map(|k| ((v[k] - min[k]) / cell).floor() as i32);
        let range = columns.entry(key).or_insert([v[axis]; 2]);
        range[0] = range[0].min(v[axis]);
        range[1] = range[1].max(v[axis]);
    }
    let mut centers: Vec<_> = columns
        .values()
        .filter(|r| r[1] - r[0] > 0.30 * span)
        .map(|r| (r[0] + r[1]) * 0.5)
        .collect();
    if centers.len() < 16 {
        return None;
    }
    let p = median(&mut centers);
    // Wheels or a few matching trim panels alone cannot establish a vehicle-wide plane.
    (centers
        .iter()
        .filter(|&&m| (m - p).abs() < 0.01 * diagonal)
        .count()
        * 3
        >= centers.len() * 2)
        .then_some(p)
}

pub(super) fn opposite_faces(
    mesh: &mut MeshModel,
    yaw: f64,
    classes: &[usize],
    votes: &[[u32; 3]],
) -> [Vec<u32>; 2] {
    let empty = [vec![], vec![]];
    if !classes.iter().any(|&c| c != 0) {
        return empty;
    }
    let (sin, cos) = yaw.to_radians().sin_cos();
    let direction = [sin, -cos];
    let axis = usize::from(cos.abs() > sin.abs());
    if direction[axis].abs() < 25_f64.to_radians().cos() {
        return empty;
    }
    let diagonal = (0..3)
        .map(|k| (mesh.bbox.max[k] - mesh.bbox.min[k]).powi(2))
        .sum::<f32>()
        .sqrt();
    if !diagonal.is_finite() || diagonal <= 0. {
        return empty;
    }
    let Some(plane) = symmetry_plane(mesh, axis, diagonal) else {
        return empty;
    };
    mesh.build_kdtree();
    if mesh.face_kdtree_degraded {
        return empty;
    }
    let centers = mesh.face_centers();
    let normals: Vec<_> = (0..centers.len())
        .map(|i| mesh.face_normal(i as u32))
        .collect();
    let counterpart = |i: usize| -> Option<usize> {
        let mut p = centers[i];
        p[axis] = 2. * plane - p[axis];
        let j = mesh
            .face_kdtree
            .nearest_one::<kiddo::SquaredEuclidean>(&p)
            .item as usize;
        let delta = (0..3).map(|k| (p[k] - centers[j][k]).powi(2)).sum::<f32>();
        if delta > (0.005 * diagonal).powi(2) {
            return None;
        }
        let mut normal = normals[i];
        normal[axis] *= -1.;
        let dot = (0..3).map(|k| normal[k] * normals[j][k]).sum::<f32>();
        (dot > 0.90).then_some(j)
    };
    let off_center = |i: usize| (centers[i][axis] - plane).abs() > 0.015 * diagonal;
    let mut sampled = 0;
    let mut matched = 0;
    for i in (0..centers.len())
        .step_by((centers.len() / 2048).max(1))
        .filter(|&i| off_center(i))
    {
        sampled += 1;
        matched += usize::from(counterpart(i).is_some());
    }
    if sampled < 16 || matched * 3 < sampled * 2 {
        return empty;
    }
    let mut extra = empty;
    for i in 0..classes.len() {
        if !off_center(i)
            || (centers[i][axis] - plane) * direction[axis] as f32 >= 0.
            || classes[i] != 0
            || votes[i] != [0; 3]
        {
            continue;
        }
        if let Some(j) = counterpart(i) {
            let class = classes[j];
            if class > 0 {
                extra[class - 1].push(i as u32);
            }
        }
    }
    extra
}

#[cfg(test)]
mod tests {
    use super::*;

    fn paired_panels() -> MeshModel {
        let mut mesh = MeshModel::new();
        for x in 0..18 {
            for z in 0..4 {
                for y in [-2., 2.] {
                    let start = mesh.vertices.len() as u32;
                    mesh.vertices.extend([
                        [x as f32, y, z as f32],
                        [x as f32 + 0.8, y, z as f32],
                        [x as f32, y, z as f32 + 0.8],
                    ]);
                    mesh.faces.push(if y < 0. {
                        [start, start + 1, start + 2]
                    } else {
                        [start, start + 2, start + 1]
                    });
                }
            }
        }
        mesh.compute_bbox();
        mesh
    }

    #[test]
    fn infers_only_unseen_and_unassigned_matching_surfaces() {
        let mut mesh = paired_panels();
        let mut classes = vec![0; mesh.faces.len()];
        classes[0] = 1;
        classes[2] = 1;
        classes[4] = 2;
        classes[5] = 1;
        classes[6] = 2;
        let mut votes = vec![[0; 3]; mesh.faces.len()];
        votes[3] = [1, 0, 0];
        assert_eq!(
            opposite_faces(&mut mesh, 0., &classes, &votes),
            [vec![1], vec![7]]
        );
        assert!(opposite_faces(&mut mesh, 45., &classes, &votes)
            .iter()
            .all(Vec::is_empty));
    }

    #[test]
    fn rejects_inconsistent_midplanes() {
        let mut mesh = paired_panels();
        for v in &mut mesh.vertices {
            if v[1] > 0. {
                v[1] += 0.25 * v[0];
            }
        }
        mesh.compute_bbox();
        assert!(symmetry_plane(&mesh, 1, 20.).is_none());
    }
}
