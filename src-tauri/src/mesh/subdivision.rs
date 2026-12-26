//! Conforming midpoint subdivision shared by decal and brush painting.
use super::texture::check_cancelled;
use std::collections::HashMap;
use std::sync::atomic::AtomicBool;

type Face = [u32; 3];
pub(crate) struct Refined {
    pub vertices: Vec<[f32; 3]>,
    pub faces: Vec<Face>,
    pub parents: Vec<u32>,
    pub previous_face_count: Option<usize>,
    pub warning: Option<String>,
}
pub(crate) type Edge = (u32, u32);
pub(crate) fn edges([a, b, c]: Face) -> [Edge; 3] {
    [
        (a.min(b), a.max(b)),
        (b.min(c), b.max(c)),
        (c.min(a), c.max(a)),
    ]
}

impl Refined {
    pub fn new(vertices: &[[f32; 3]], faces: &[Face]) -> Self {
        Self {
            vertices: vertices.to_vec(),
            faces: faces.to_vec(),
            parents: (0..faces.len() as u32).collect(),
            previous_face_count: None,
            warning: None,
        }
    }

    pub fn next_count(&self, midpoints: &HashMap<Edge, Option<u32>>) -> usize {
        self.faces.len()
            + self
                .faces
                .iter()
                .map(|&face| {
                    edges(face)
                        .iter()
                        .filter(|e| midpoints.contains_key(e))
                        .count()
                })
                .sum::<usize>()
    }

    pub fn subdivide(
        &mut self,
        mut midpoints: HashMap<Edge, Option<u32>>,
        next_count: usize,
        cancelled: &AtomicBool,
    ) -> Result<bool, String> {
        let mut next_faces = Vec::with_capacity(next_count);
        let mut next_parents = Vec::with_capacity(next_count);
        let old_vertex_count = self.vertices.len();
        for (&face, &parent) in self.faces.iter().zip(&self.parents) {
            check_cancelled(cancelled)?;
            let mids = edges(face).map(|edge| {
                midpoints.get_mut(&edge).map(|id| {
                    *id.get_or_insert_with(|| {
                        let a = self.vertices[edge.0 as usize];
                        let b = self.vertices[edge.1 as usize];
                        let midpoint = std::array::from_fn(|axis| {
                            ((f64::from(a[axis]) + f64::from(b[axis])) * 0.5) as f32
                        });
                        let id = self.vertices.len() as u32;
                        self.vertices.push(midpoint);
                        id
                    })
                })
            });
            let first_child = next_faces.len();
            split(face, mids, &mut next_faces);
            let children = &next_faces[first_child..];
            if children.len() > 1 {
                let normal = |f: Face| {
                    let [a, b, c] = f
                        .map(|i| nalgebra::Vector3::from(self.vertices[i as usize].map(f64::from)));
                    (b - a).cross(&(c - a))
                };
                let original = normal(face);
                if children.iter().any(|&f| normal(f).dot(&original) <= 0.) {
                    self.vertices.truncate(old_vertex_count);
                    return Ok(false);
                }
            }
            next_parents.resize(next_faces.len(), parent);
        }
        self.previous_face_count = Some(self.faces.len());
        self.faces = next_faces;
        self.parents = next_parents;
        Ok(true)
    }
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
