/// Face color management utilities
pub mod face_colors;
pub(crate) mod index_mask;
/// Unified undo/redo history for colour and label mutations
pub mod history;
/// KD-Tree spatial index utilities
pub mod kdtree;
/// STL/OBJ file loader
pub mod loader;
/// Core mesh data model
pub mod model;
pub mod texture;
pub(crate) mod exchange;
pub(crate) mod exchange_blender;
pub(crate) mod exchange_gltf;
pub(crate) mod exchange_obj;
pub(crate) mod exchange_ply;
pub mod projection;
pub(crate) mod subdivision;
