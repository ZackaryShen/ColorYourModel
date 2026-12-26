use super::*;
use crate::mesh::subdivision::{edges, Refined};
use parry3d::{
    bounding_volume::{Aabb, BoundingVolume},
    partitioning::Bvh,
};
use std::sync::atomic::AtomicBool;

// Bound extra geometry per gesture, including neighbouring transition faces.
// Never fall back to colouring the original coarse face when the limit is hit.
const MAX_ADDED_FACES: usize = 200_000;

pub(super) struct Stroke {
    spans: Vec<BrushSpan>,
    tree: Bvh,
    radius: f64,
    checks: usize,
    cache: Option<SpanCache>,
}

// Short adjacent groups have tighter bounds than radius-padded BVH nodes.
// Try the previous nearest span first, then cull groups against that distance.
const GROUP: usize = 4;
struct SpanCache {
    last: usize,
    leaves: Vec<Aabb>,
    groups: Vec<SpanGroup>,
}

// A stackless hierarchy in stroke order. On a miss, skip the entire subtree.
// A leaf has up to GROUP adjacent spans, an internal node has no spans.
struct SpanGroup {
    min: Point,
    max: Point,
    spans: std::ops::Range<usize>,
    skip: usize,
}

fn add_groups(groups: &mut Vec<SpanGroup>, spans: &[BrushSpan], start: usize) {
    let (mut min, mut max) = (spans[0].start, spans[0].start);
    for span in spans {
        let end = span.start + span.direction;
        min = min.inf(&span.start).inf(&end);
        max = max.sup(&span.start).sup(&end);
    }
    // Round the distance bound outwards to retain ties at shared endpoints.
    let pad = Point::repeat((min.amax() + max.amax() + 1.) * 32. * f64::EPSILON);
    let at = groups.len();
    let leaf = spans.len() <= GROUP;
    groups.push(SpanGroup {
        min: min - pad,
        max: max + pad,
        spans: if leaf {
            start..start + spans.len()
        } else {
            0..0
        },
        skip: at + 1,
    });
    if !leaf {
        let width = spans.len().div_ceil(GROUP);
        for (i, chunk) in spans.chunks(width).enumerate() {
            add_groups(groups, chunk, start + i * width);
        }
        groups[at].skip = groups.len();
    }
}

fn span_bounds(span: &BrushSpan, radius: f64) -> Aabb {
    let a = parry_vector(span.start);
    let b = parry_vector(span.start + span.direction);
    let margin = Vector::splat(radius as f32);
    Aabb::new(a.min(b) - margin, a.max(b) + margin)
}

fn nearer(hit: PaintCandidate, limit: f64, best: Option<PaintCandidate>) -> bool {
    hit.distance_squared < limit
        || (hit.distance_squared == limit
            && best.is_some_and(|old| hit.path_distance < old.path_distance))
}

impl Stroke {
    pub(super) fn new(mesh: &MeshModel, hits: &[GradientHit], radius: f64) -> Result<Self, String> {
        if hits.is_empty() || hits.len() > MAX_POINTS {
            return Err("Invalid number of gradient brush points".into());
        }
        let mut start = hit_point(mesh, hits[0])?;
        let mut spans = Vec::with_capacity(hits.len());
        let mut path_distance = 0.;
        for &hit in hits {
            let end = hit_point(mesh, hit)?;
            let direction = end - start;
            let length = direction.norm();
            spans.push(BrushSpan {
                start,
                direction,
                length,
                path_distance,
            });
            path_distance += length;
            start = end;
        }
        if path_distance > MAX_QUERY_COUNT as f64 * 2. * radius {
            return Err("Gradient brush stroke is too long for this radius".into());
        }
        let tree = Bvh::from_iter(
            Default::default(),
            spans
                .iter()
                .enumerate()
                .map(|(i, span)| (i, span_bounds(span, radius))),
        );
        let mut stroke = Self {
            spans,
            tree,
            radius,
            checks: 0,
            cache: None,
        };
        if std::env::var_os("CYM_GRADIENT_REFERENCE").is_none() {
            stroke.enable_cache();
        }
        Ok(stroke)
    }

    fn enable_cache(&mut self) {
        let leaves = self
            .spans
            .iter()
            .map(|s| span_bounds(s, self.radius))
            .collect();
        let mut groups = Vec::with_capacity(self.spans.len().div_ceil(2));
        // Shallow, flat groups have less overhead on short paths.
        let width = if self.spans.len() <= 64 {
            GROUP
        } else {
            self.spans.len().div_ceil(GROUP)
        };
        for (i, chunk) in self.spans.chunks(width).enumerate() {
            add_groups(&mut groups, chunk, i * width);
        }
        self.cache = Some(SpanCache {
            last: 0,
            leaves,
            groups,
        });
    }

    pub(super) fn closest(&mut self, p: Point) -> Result<Option<PaintCandidate>, String> {
        let v = parry_vector(p);
        let mut best = None;
        let mut limit = self.radius * self.radius;
        let query = Aabb::new(v, v);
        if let Some(cache) = &mut self.cache {
            let initial = cache.last;
            if cache.leaves[initial].intersects(&query) {
                check_budget(&mut self.checks, 1)?;
                let hit = self.spans[initial].project(p);
                if hit.distance_squared < limit {
                    limit = hit.distance_squared;
                    best = Some(hit);
                }
            }
            let mut next = 0;
            while let Some(group) = cache.groups.get(next) {
                let separation = (group.min - p).sup(&(p - group.max)).sup(&Point::zeros());
                if separation.norm_squared() > limit {
                    next = group.skip;
                    continue;
                }
                next += 1;
                for i in group.spans.clone() {
                    if i == initial || !cache.leaves[i].intersects(&query) {
                        continue;
                    }
                    check_budget(&mut self.checks, 1)?;
                    let hit = self.spans[i].project(p);
                    if nearer(hit, limit, best) {
                        cache.last = i;
                        limit = hit.distance_squared;
                        best = Some(hit);
                    }
                }
            }
        } else {
            for i in self.tree.intersect_aabb(&query) {
                check_budget(&mut self.checks, 1)?;
                let hit = self.spans[i as usize].project(p);
                if nearer(hit, limit, best) {
                    limit = hit.distance_squared;
                    best = Some(hit);
                }
            }
        }
        Ok(best)
    }

    fn boundary_edge(&self) -> f64 {
        self.radius / 7.
    }

    // A capsule is convex, so if one span contains all corners the triangle
    // is interior. Use finer edges only at the visible outline.
    fn target(&mut self, tri: [Point; 3]) -> Result<Option<f64>, String> {
        let bounds = Aabb::from_points(tri.map(parry_vector));
        let center = (tri[0] + tri[1] + tri[2]) / 3.;
        let extent = tri
            .iter()
            .map(|p| (p - center).norm_squared())
            .fold(0., f64::max)
            .sqrt();
        if let Some(cache) = &self.cache {
            if extent < self.radius
                && cache.leaves[cache.last].intersects(&bounds)
                && self.spans[cache.last].project(center).distance_squared
                    < (self.radius - extent).powi(2)
            {
                check_budget(&mut self.checks, 1)?;
                return Ok(Some(self.radius / 2.));
            }
        }
        let mut touches = false;
        for i in self.tree.intersect_aabb(&bounds) {
            check_budget(&mut self.checks, 1)?;
            let span = &self.spans[i as usize];
            let distance = span.project(center).distance_squared;
            if distance > (self.radius + extent).powi(2) {
                continue;
            }
            if extent < self.radius && distance < (self.radius - extent).powi(2) {
                if let Some(cache) = &mut self.cache {
                    cache.last = i as usize;
                }
                return Ok(Some(self.radius / 2.));
            }
            let inside = tri.map(|v| span.project(v).distance_squared <= self.radius.powi(2));
            if inside == [true; 3] {
                if let Some(cache) = &mut self.cache {
                    cache.last = i as usize;
                }
                return Ok(Some(self.radius / 2.));
            }
            if touches || inside.contains(&true) {
                touches = true;
                continue;
            }
            let [a, b, c] = tri.map(|v| parry_vector(v - span.start));
            let line = Segment::new(Vector::ZERO, parry_vector(span.direction));
            touches =
                distance_support_map_support_map(&Pose::IDENTITY, &line, &Triangle::new(a, b, c))
                    <= self.radius as f32;
        }
        Ok(touches.then_some(self.boundary_edge()))
    }
}

pub(super) fn refine(
    mesh: &MeshModel,
    hits: &[GradientHit],
    radius: f32,
) -> Result<Option<(Refined, Vec<u32>)>, String> {
    refine_stroke(mesh, hits, Stroke::new(mesh, hits, radius.into())?)
}

fn refine_stroke(
    mesh: &MeshModel,
    hits: &[GradientHit],
    mut stroke: Stroke,
) -> Result<Option<(Refined, Vec<u32>)>, String> {
    let mut seen = IndexMask::new(mesh.faces.len());
    let mut pending: Vec<_> = hits.iter().map(|h| h.face_id).collect();
    let mut coarse = HashSet::new();
    // Walk only connected faces near a hit, including small faces that may
    // lead to a coarse neighbour. Do not subdivide an unrelated back wall.
    while let Some(id) = pending.pop() {
        if !seen.insert(id) || !visible(mesh, id) {
            continue;
        }
        let tri = mesh.faces[id as usize].map(|v| point(mesh.vertices[v as usize]));
        let Some(target) = stroke.target(tri)? else {
            continue;
        };
        if (0..3).any(|i| (tri[i] - tri[(i + 1) % 3]).norm_squared() > target * target) {
            coarse.insert(id);
        }
        pending.extend(
            mesh.face_adjacency
                .neighbors(NodeIndex::new(id as usize))
                .map(|node| node.index() as u32),
        );
    }
    if coarse.is_empty() {
        return Ok(None);
    }
    // Only neighbours sharing a split edge need a transition triangle.
    let mut ids: Vec<_> = coarse.iter().copied().collect();
    for &id in &coarse {
        ids.extend(
            mesh.face_adjacency
                .neighbors(NodeIndex::new(id as usize))
                .map(|n| n.index() as u32),
        );
    }
    ids.sort_unstable();
    ids.dedup();
    // Work in a compact index space shared by the patch and its transition rim.
    let mut surface = Refined::new(&[], &[]);
    let mut global = Vec::new();
    let mut local = HashMap::new();
    for &id in &ids {
        surface.faces.push(mesh.faces[id as usize].map(|v| {
            *local.entry(v).or_insert_with(|| {
                let index = global.len() as u32;
                global.push(v);
                surface.vertices.push(mesh.vertices[v as usize]);
                index
            })
        }));
    }
    surface.parents = ids;
    let budget = surface.faces.len() + MAX_ADDED_FACES;
    let cancelled = AtomicBool::new(false);
    let mut first_new = 0;
    let min_edge2 = stroke.boundary_edge().powi(2);
    let skip_stable = stroke.cache.is_some();
    for _ in 0..32 {
        let mut mids = HashMap::new();
        for (&face, parent) in surface.faces.iter().zip(&surface.parents) {
            // Every split child contains at least one newly inserted midpoint.
            // Unchanged faces still participate in the conforming transition.
            if (skip_stable && face.iter().all(|&v| v < first_new)) || !coarse.contains(parent) {
                continue;
            }
            let tri = face.map(|v| point(surface.vertices[v as usize]));
            let lengths = [0, 1, 2].map(|i| (tri[i] - tri[(i + 1) % 3]).norm_squared());
            if skip_stable && lengths.iter().all(|&edge| edge <= min_edge2) {
                continue;
            }
            let Some(target) = stroke.target(tri)? else {
                continue;
            };
            for (i, edge) in edges(face).into_iter().enumerate() {
                if lengths[i] > target * target {
                    mids.insert(edge, None);
                }
            }
        }
        if mids.is_empty() {
            return Ok(Some((surface, global)));
        }
        let count = surface.next_count(&mids);
        if count > budget {
            return Err(
                "Gradient stroke needs too many triangles. Try a shorter stroke or larger radius."
                    .into(),
            );
        }
        first_new = surface.vertices.len() as u32;
        if !surface.subdivide(mids, count, &cancelled)? {
            break;
        }
    }
    Err("Gradient brush radius is below model precision".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn skipping_stable_faces_preserves_every_transition_child() {
        let mut mesh = MeshModel::new();
        mesh.vertices = vec![
            [0., 0., 0.],
            [4., 0., 0.],
            [0., 4., 0.],
            [4., 4., 0.],
            [4.2, 0., 0.1],
            [4.2, 4., 0.1],
        ];
        mesh.faces = vec![[0, 1, 2], [2, 1, 3], [1, 4, 3], [4, 5, 3]];
        mesh.segment_labels = vec![1, 1, 2, 2];
        mesh.build_adjacency();
        let path = [(0, [0.1, 1., 0.]), (1, [3.97, 1., 0.]), (1, [3.2, 3., 0.])]
            .map(|(face_id, point)| GradientHit { face_id, point });
        for radius in [0.12, 0.5, 1.25] {
            for count in 1..=path.len() {
                let hits = &path[..count];
                let split = |skip: bool| {
                    let mut stroke = Stroke::new(&mesh, hits, radius).unwrap();
                    if skip {
                        stroke.enable_cache();
                    } else {
                        stroke.cache = None;
                    }
                    let (patch, global) = refine_stroke(&mesh, hits, stroke).unwrap().unwrap();
                    (patch.vertices, patch.faces, patch.parents, global)
                };
                assert_eq!(split(true), split(false));
            }
        }
    }

    #[test]
    fn coherent_queries_match_the_exact_span_index() {
        let mut mesh = MeshModel::new();
        mesh.vertices = vec![[-32., -32., 0.], [64., -32., 0.], [-32., 64., 0.]];
        mesh.faces = vec![[0, 1, 2]];
        for count in [1, 2, 7, 16, 37, 64, 65, 101, 181, 513, MAX_POINTS] {
            // Doubled points, cusps and a self crossing exercise both endpoint ties.
            let hits: Vec<_> = (0..count)
                .map(|i| {
                    // Stay below the path budget even at the finest tested radius.
                    let t = (i / 2) as f32 * 0.57 * (96.0 / count as f32).min(1.0);
                    GradientHit {
                        face_id: 0,
                        point: [t.sin() * 8., (2. * t).sin() * 7., 0.],
                    }
                })
                .collect();
            for radius in [0.05, 2., 9.5] {
                let mut a = Stroke::new(&mesh, &hits, radius).unwrap();
                let mut b = Stroke::new(&mesh, &hits, radius).unwrap();
                a.enable_cache();
                b.cache = None;
                for i in 0..if count > 256 { 192 } else { 768 } {
                    let t = i as f64;
                    let p = Point::new(10. * (t * 0.47).sin(), 10. * (t * 0.31).cos(), 0.);
                    let vals = |v: Option<PaintCandidate>| {
                        v.map(|c| (c.distance_squared, c.path_distance))
                    };
                    assert_eq!(vals(a.closest(p).unwrap()), vals(b.closest(p).unwrap()));
                    let s = 0.1 + ((i % 8) as f64) * 0.16;
                    let tri = [p, p + Point::x() * s, p + Point::y() * s];
                    assert_eq!(a.target(tri).unwrap(), b.target(tri).unwrap());
                }
            }
        }
    }
}
