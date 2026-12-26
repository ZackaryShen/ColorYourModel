// Rebuild with VITE_CYM_REFERENCE_VIEWPORT=1 for the full-precision
// Three.js shell, uncached ray queries and legacy history IPC.
export const optimizedViewport = import.meta.env.VITE_CYM_REFERENCE_VIEWPORT !== "1";
