//! A split keeps one child at its parent's index and appends the others.
//! Only edges incident to replaced faces and new kd-tree records can change.
use super::*;
use crate::mesh::index_mask::IndexMask;
use crate::mesh::subdivision::edges;
use petgraph::{
    graph::{EdgeIndex, NodeIndex},
    visit::EdgeRef,
};
use std::panic::{catch_unwind, AssertUnwindSafe};

pub(super) enum AdjacencyEdit {
    Local {
        base: usize,
        prior_edges: usize,
        obsolete: Vec<EdgeIndex>,
        excluded: IndexMask,
    },
    Rebuilt(UnGraph<u32, ()>),
}

impl AdjacencyEdit {
    pub(super) fn excluded(&self) -> Option<&IndexMask> {
        match self {
            Self::Local { excluded, .. } => Some(excluded),
            Self::Rebuilt(_) => None,
        }
    }
}

// Leave room for another few strokes without doubling a multi-million-face plate.
pub(super) fn growth(len: usize, added: usize) -> usize {
    added + (len / 16).min(65_536)
}

impl MeshModel {
    pub(crate) fn inherit_brush_indices(&mut self, old: &mut Self, added: &[u32]) {
        let prior_centers: HashMap<_, _> =
            added.iter().map(|&id| (id, old.face_center(id))).collect();
        self.reuse_projection_topology(old);
        let edit = self.stage_brush_adjacency(added, &prior_centers);
        self.commit_brush_adjacency(edit);
        self.update_brush_indices(old.vertices.len(), added, &prior_centers);
    }

    // Only the graph is needed during the speculative coverage walk.
    pub(super) fn stage_brush_adjacency(
        &mut self,
        added: &[u32],
        prior_centers: &HashMap<u32, [f32; 3]>,
    ) -> AdjacencyEdit {
        let old_count = self.faces.len() - added.len();
        let end = self.faces.len() as u32;
        let changed = || prior_centers.keys().copied().chain(old_count as u32..end);
        if self.face_adjacency.node_count() != old_count {
            let original = std::mem::take(&mut self.face_adjacency);
            self.build_adjacency();
            AdjacencyEdit::Rebuilt(original)
        } else {
            let mut rim = HashSet::new();
            let mut obsolete = Vec::with_capacity(prior_centers.len() * 2);
            let (node_capacity, edge_capacity) = self.face_adjacency.capacity();
            if node_capacity < self.faces.len() {
                self.face_adjacency
                    .reserve_exact_nodes(growth(old_count, added.len()));
            }
            let edge_count = self.face_adjacency.edge_count();
            // Append only. Removing and re-adding even one original edge can
            // reverse neighbour order and change the next region operation.
            let mut excluded = IndexMask::new(edge_count);
            for &id in prior_centers.keys() {
                for e in self.face_adjacency.edges(NodeIndex::new(id as usize)) {
                    if excluded.insert(e.id().index() as u32) {
                        obsolete.push(e.id());
                    }
                    let adj = e.target().index() as u32;
                    if !prior_centers.contains_key(&adj) {
                        rim.insert(adj);
                    }
                }
            }
            let extra = obsolete.len() + added.len() * 2;
            if edge_capacity < edge_count + extra {
                self.face_adjacency
                    .reserve_exact_edges(growth(edge_count, extra));
            }
            for id in old_count..self.faces.len() {
                self.face_adjacency.add_node(id as u32);
            }
            // A normal edge has at most two incident faces. Only non-manifold
            // fans need heap storage, and all their neighbours are preserved.
            let patch_size = added.len() + prior_centers.len() + rim.len();
            let mut by_edge: HashMap<_, smallvec::SmallVec<[u32; 2]>> =
                HashMap::with_capacity(patch_size * 2);
            for &id in &rim {
                for e in edges(self.faces[id as usize]) {
                    by_edge.entry(e).or_default().push(id);
                }
            }
            for id in changed() {
                for e in edges(self.faces[id as usize]) {
                    let other = by_edge.entry(e).or_default();
                    for &adj in other.iter() {
                        self.face_adjacency.add_edge(
                            NodeIndex::new(id as usize),
                            NodeIndex::new(adj as usize),
                            (),
                        );
                    }
                    other.push(id);
                }
            }
            AdjacencyEdit::Local {
                base: old_count,
                prior_edges: edge_count,
                excluded,
                obsolete,
            }
        }
    }

    pub(super) fn commit_brush_adjacency(&mut self, edit: AdjacencyEdit) {
        if let AdjacencyEdit::Local { mut obsolete, .. } = edit {
            // Petgraph swaps the tail into the deleted slot.
            obsolete.sort_unstable();
            for edge in obsolete.into_iter().rev() {
                self.face_adjacency.remove_edge(edge);
            }
        }
    }

    pub(super) fn discard_brush_adjacency(&mut self, edit: AdjacencyEdit) {
        match edit {
            AdjacencyEdit::Rebuilt(graph) => self.face_adjacency = graph,
            AdjacencyEdit::Local {
                base, prior_edges, ..
            } => {
                let graph = &mut self.face_adjacency;
                for i in (prior_edges..graph.edge_count()).rev() {
                    graph.remove_edge(EdgeIndex::new(i));
                }
                for id in (base..graph.node_count()).rev() {
                    graph.remove_node(NodeIndex::new(id));
                }
            }
        }
    }

    pub(super) fn update_brush_indices(
        &mut self,
        old_vertices: usize,
        added: &[u32],
        prior_centers: &HashMap<u32, [f32; 3]>,
    ) {
        self.vertex_incidence.take();
        let old_count = self.faces.len() - added.len();
        let end = self.faces.len() as u32;
        let changed = || prior_centers.keys().copied().chain(old_count as u32..end);
        // Midpoint subdivision preserves the parent plane and winding.
        if self.normals.len() == old_count {
            if self.normals.capacity() < self.faces.len() {
                self.normals.reserve_exact(growth(old_count, added.len()));
            }
            for &id in added {
                self.normals.push(self.normals[id as usize]);
            }
        } else {
            self.compute_normals();
        }
        // As on import, a degenerate tree must never leave a partially
        // indexed mesh. Rebuild on a missing record or a failed insertion.
        let face_ok = catch_unwind(AssertUnwindSafe(|| {
            if self.face_kdtree_degraded || self.face_kdtree.size() as usize != old_count {
                return false;
            }
            for &id in prior_centers.keys() {
                let key = Self::kd_point(prior_centers[&id], id as u64);
                if self.face_kdtree.remove(&key, id as u64) != 1 {
                    return false;
                }
            }
            for id in changed() {
                let key = Self::kd_point(self.face_center(id), id as u64);
                self.face_kdtree.add(&key, id as u64);
            }
            true
        }));
        if !matches!(face_ok, Ok(true)) {
            self.build_kdtree();
        }
        let vertex_ok = catch_unwind(AssertUnwindSafe(|| {
            if self.vertex_kdtree_degraded || self.vertex_kdtree.size() as usize != old_vertices {
                return false;
            }
            for i in old_vertices..self.vertices.len() {
                self.vertex_kdtree
                    .add(&Self::kd_point(self.vertices[i], i as u64), i as u64);
            }
            true
        }));
        if !matches!(vertex_ok, Ok(true)) {
            self.build_vertex_kdtree();
        }
    }

    pub(crate) fn restore_brush_indices(&mut self) {
        self.compute_normals();
        self.build_adjacency();
        self.build_kdtree();
        self.build_vertex_kdtree();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn non_manifold_patch_preserves_all_edge_neighbours() {
        let mut mesh = MeshModel::new();
        mesh.vertices = vec![
            [0., 0., 0.],
            [1., 0., 0.],
            [0., 1., 0.],
            [0., 0., 1.],
            [0., -1., 0.],
            [0., 0., -1.],
            [0.5, 0., 0.],
        ];
        mesh.faces = vec![[0, 1, 2], [0, 1, 3], [0, 1, 4], [0, 1, 5]];
        mesh.build_adjacency();
        let centers = (0..4).map(|id| (id, mesh.face_center(id))).collect();
        for i in 0..4 {
            mesh.faces[i][1] = 6;
            mesh.faces.push([6, 1, 2 + i as u32]);
        }
        let edit = mesh.stage_brush_adjacency(&[0, 1, 2, 3], &centers);
        mesh.commit_brush_adjacency(edit);
        let pairs = |mesh: &MeshModel| {
            let mut edges = mesh
                .face_adjacency
                .edge_references()
                .map(|edge| {
                    let a = edge.source().index();
                    let b = edge.target().index();
                    (a.min(b), a.max(b))
                })
                .collect::<Vec<_>>();
            edges.sort_unstable();
            edges
        };
        let updated = pairs(&mesh);
        mesh.build_adjacency();
        assert_eq!(updated.len(), 16);
        assert_eq!(updated, pairs(&mesh));
    }
}
