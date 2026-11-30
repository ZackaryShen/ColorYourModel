//! Bounding-volume hierarchy in the projector's fixed coordinate system. Hidden
//! faces are absent. Both windings can obstruct a ray, only front faces receive ink.
use super::{check_cancelled, corners, Frame, Point, ProjectionInput};
use std::sync::atomic::AtomicBool;
#[path = "projection_footprint.rs"]
mod footprint;

fn cross(a: Point, b: Point) -> f64 {
    a.x * b.y - a.y * b.x
}

#[derive(Clone, Copy)]
struct ProjectedFace {
    a: Point,
    ab: Point,
    ac: Point,
    determinant: f64,
}
impl ProjectedFace {
    fn barycentric(&self, p: Point) -> (f64, f64) {
        let delta = p - self.a;
        (
            cross(delta, self.ac) / self.determinant,
            cross(self.ab, delta) / self.determinant,
        )
    }
    fn depth(&self, p: Point) -> Option<f64> {
        let (u, v) = self.barycentric(p);
        (u >= 0. && v >= 0. && u + v <= 1.).then(|| self.a.z + u * self.ab.z + v * self.ac.z)
    }
    fn strictly_above(&self, p: Point) -> bool {
        let (u, v) = self.barycentric(p);
        let (b, c) = (u * self.ab.z, v * self.ac.z);
        let gap = (self.a.z - p.z) + b + c;
        // Do not classify near-coplanar extrapolations from skinny triangles.
        let roundoff = (self.a.z.abs() + p.z.abs() + b.abs() + c.abs()) * f64::EPSILON * 16.;
        gap > roundoff
    }
    fn vertices(&self) -> [Point; 3] {
        [self.a, self.a + self.ab, self.a + self.ac]
    }
}

enum Node {
    Branch(Box<Tree>, Box<Tree>),
    Leaf(Vec<u32>),
}
struct Tree {
    min: Point,
    max: Point,
    contents: Node,
}
// Each recursive branch owns the bounds of its descendants; leaf sizes cap the
// number of exact depth comparisons after bounding-box rejection.

impl Tree {
    fn build(
        ids: &mut [u32],
        faces: &[ProjectedFace],
        cancelled: &AtomicBool,
    ) -> Result<Self, String> {
        check_cancelled(cancelled)?;
        let mut min = Point::repeat(f64::INFINITY);
        let mut max = Point::repeat(f64::NEG_INFINITY);
        for &id in ids.iter() {
            for v in faces[id as usize].vertices() {
                min = min.inf(&v);
                max = max.sup(&v);
            }
        }
        let contents = if ids.len() <= 8 {
            Node::Leaf(ids.to_vec())
        } else {
            let axis = usize::from(max.y - min.y > max.x - min.x);
            let midpoint = ids.len() / 2;
            ids.select_nth_unstable_by(midpoint, |&a, &b| {
                let center = |i: u32| {
                    let f = &faces[i as usize];
                    f.a[axis] + (f.ab[axis] + f.ac[axis]) / 3.
                };
                center(a).total_cmp(&center(b)).then(a.cmp(&b))
            });
            let (left, right) = ids.split_at_mut(midpoint);
            Node::Branch(
                Box::new(Self::build(left, faces, cancelled)?),
                Box::new(Self::build(right, faces, cancelled)?),
            )
        };
        Ok(Self { min, max, contents })
    }
    /// Only nodes whose bounds contain the whole queried footprint can hold
    /// a triangle covering it. A point query is the zero-area case.
    fn any_covering(&self, lo: Point, hi: Point, accepts: &impl Fn(u32) -> bool) -> bool {
        self.any_match(
            &|n| {
                n.max.z >= hi.z
                    && lo.x >= n.min.x
                    && hi.x <= n.max.x
                    && lo.y >= n.min.y
                    && hi.y <= n.max.y
            },
            &mut |id| accepts(id),
        )
    }
    fn any_match(
        &self,
        visit: &impl Fn(&Tree) -> bool,
        matches: &mut impl FnMut(u32) -> bool,
    ) -> bool {
        if !visit(self) {
            return false;
        }
        match &self.contents {
            Node::Branch(left, right) => {
                left.any_match(visit, matches) || right.any_match(visit, matches)
            }
            Node::Leaf(ids) => ids.iter().copied().any(matches),
        }
    }
}

pub(super) struct Visibility {
    faces: Vec<ProjectedFace>,
    // Keep only one integer per source face outside the projection footprint.
    compact_indices: Vec<u32>,
    tree: Tree,
}
impl Visibility {
    pub(super) fn build(
        input: &ProjectionInput,
        frame: &Frame,
        cancelled: &AtomicBool,
    ) -> Result<Self, String> {
        let mut faces = Vec::new();
        let mut compact_indices = vec![u32::MAX; input.faces.len()];
        for (id, &face) in input.faces.iter().enumerate() {
            check_cancelled(cancelled)?;
            if input.hidden.get(id).copied().unwrap_or(false) {
                continue;
            }
            let [a, b, c] = corners(input.vertices, face).map(|v| frame.local(v));
            let (ab, ac) = (b - a, c - a);
            let determinant = cross(ab, ac);
            if determinant != 0. && intersects_rectangle([a, b, c]) {
                compact_indices[id] = faces.len() as u32;
                faces.push(ProjectedFace {
                    a,
                    ab,
                    ac,
                    determinant,
                });
            }
        }
        let mut ids: Vec<_> = (0..faces.len() as u32).collect();
        let tree = Tree::build(&mut ids, &faces, cancelled)?;
        Ok(Self {
            faces,
            compact_indices,
            tree,
        })
    }
    pub(super) fn can_receive(&self, parent: u32) -> bool {
        // Positive model-space winding projects clockwise in top-origin image coordinates.
        self.faces
            .get(self.compact_indices[parent as usize] as usize)
            .is_some_and(|face| face.determinant < 0.)
    }
    pub(super) fn visible(&self, parent: u32, mut p: Point) -> bool {
        // Compare on the source planes. f32 midpoints may move a tiny distance
        // off-plane on subdivision and would otherwise shadow their own surface.
        let index = self.compact_indices[parent as usize];
        let Some(depth) = self
            .faces
            .get(index as usize)
            .and_then(|face| face.depth(p))
        else {
            return false;
        };
        p.z = depth;
        !self.tree.any_covering(p, p, &|id| {
            id != index
                && self.faces[id as usize].depth(p).is_some_and(|depth| {
                    // Compact IDs retain source order, including coplanar tie-breaks.
                    depth > p.z || (depth == p.z && id < index)
                })
        })
    }

    pub(super) fn fully_obscured(&self, parent: u32, mut tri: [Point; 3]) -> bool {
        let index = self.compact_indices[parent as usize];
        let source = self.faces[index as usize];
        for p in &mut tri {
            let Some(depth) = source.depth(*p) else {
                return false;
            };
            p.z = depth;
        }
        if tri.iter().all(|p| p.z >= self.tree.max.z) {
            return false;
        }
        let clipped;
        let footprint: &[Point] = if tri
            .iter()
            .all(|p| (0.0..=1.0).contains(&p.x) && (0.0..=1.0).contains(&p.y))
        {
            &tri
        } else {
            clipped = footprint::clip_to_image(tri);
            &clipped
        };
        if footprint.is_empty() {
            return true;
        }
        let lo = footprint
            .iter()
            .fold(Point::repeat(f64::INFINITY), |lo, p| lo.inf(p));
        let hi = footprint
            .iter()
            .fold(Point::repeat(f64::NEG_INFINITY), |hi, p| hi.sup(p));
        // One triangle above every corner blocks every interior ray, because
        // its footprint is convex and both depth functions are affine.
        if self.tree.any_covering(lo, hi, &|id| {
            id != index && {
                let face = self.faces[id as usize];
                footprint
                    .iter()
                    .all(|&p| face.depth(p).is_some() && face.strictly_above(p))
            }
        }) {
            return true;
        }
        if footprint.iter().any(|&p| self.visible(parent, p)) {
            return false;
        }
        // Adjacent foreground triangles can jointly cover the footprint. Keep
        // any uncovered polygon, however narrow. On cluttered geometry bound
        // the proof work and let normal subdivision resolve uncertain patches.
        const MAX_BLOCKERS: usize = 32;
        const MAX_PIECES: usize = 32;
        let mut remaining = vec![footprint.to_vec()];
        let mut checked = 0;
        self.tree.any_match(
            &|n| {
                n.max.z > lo.z
                    && n.min.x <= hi.x
                    && n.max.x >= lo.x
                    && n.min.y <= hi.y
                    && n.max.y >= lo.y
            },
            &mut |id| {
                checked += 1;
                let front = self.faces[id as usize];
                if id != index && footprint.iter().all(|&p| front.strictly_above(p)) {
                    let old = std::mem::take(&mut remaining);
                    for polygon in old {
                        footprint::subtract(
                            polygon,
                            front.vertices(),
                            front.determinant.signum(),
                            &mut remaining,
                        );
                    }
                }
                remaining.is_empty() || checked >= MAX_BLOCKERS || remaining.len() > MAX_PIECES
            },
        );
        remaining.is_empty()
    }
}

/// Separating axes for a triangle and the unit texture rectangle. This also
/// detects a small image entirely inside a coarse face with every vertex outside.
pub(super) fn intersects_rectangle(tri: [Point; 3]) -> bool {
    for axis in 0..2 {
        if tri.iter().all(|p| p[axis] < 0.) || tri.iter().all(|p| p[axis] > 1.) {
            return false;
        }
    }
    for i in 0..3 {
        let a = tri[i];
        let side = tri[(i + 1) % 3] - a;
        let normal = [-side.y, side.x];
        let height = |v: Point| normal[0] * v.x + normal[1] * v.y;
        let edge = height(a);
        let other = height(tri[(i + 2) % 3]);
        let lo = normal[0].min(0.) + normal[1].min(0.);
        let hi = normal[0].max(0.) + normal[1].max(0.);
        if edge.min(other) > hi || edge.max(other) < lo {
            return false;
        }
    }
    true
}
