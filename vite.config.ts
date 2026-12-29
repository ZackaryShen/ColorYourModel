import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import { readFileSync } from "node:fs";

const host = process.env.TAURI_DEV_HOST;

// Single source of truth for the app version: tauri.conf.json. It is the same
// value the Rust updater compares against (app.package_info) and the one the
// NSIS installer stamps, so the About box can never disagree with the updater.
// (A package.json-only bump used to make the updater re-prompt forever —
// update-module REFUTE M8.)
const tauriConf = JSON.parse(readFileSync("./src-tauri/tauri.conf.json", "utf8")) as {
  version: string;
};

// openscad-wasm 0.0.4 publishes one JS file with an embedded base64 module.
// Keep its Emscripten wrapper, but compile the original bytes once per worker.
function openScadAsset(): Plugin {
  return {
    name: "openscad-binary",
    apply: "build",
    enforce: "pre",
    transform(source, id) {
      if (!id.endsWith("/openscad-wasm/openscad.js")) return;
      const call = /_loadWasmModule\(0, null, '([A-Za-z0-9+/=]+)'\)/.exec(source);
      if (!call) this.error("Unexpected openscad-wasm loader. Check the installed version.");
      const ref = this.emitFile({
        type: "asset", name: "openscad.wasm", source: Buffer.from(call[1], "base64"),
      });
      const loader = `compiled ??= fetch(import.meta.ROLLUP_FILE_URL_${ref})
        .then(response => {
          if (!response.ok) throw Error("OpenSCAD load failed: " + response.status);
          return response.arrayBuffer();
        })
        .then(bytes => WebAssembly.compile(bytes))`;
      return "let compiled;\n" + source.replace(call[0], loader);
    },
  };
}

export default defineConfig({
  worker: { format: "es", plugins: () => [openScadAsset()] },
  resolve: { alias: [{ find: /^three$/, replacement: "three/src/Three.js" }] },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          // The Three namespace re-exports both halves. Keep it downstream
          // of the renderer and the shared scene/geometry primitives.
          if (id.endsWith("/three/src/Three.js")) return "vendor";
          if (id.includes("/three/src/renderers/")) {
            if (id.includes("/webgl/") || id.includes("/webxr/") || id.endsWith("/WebGLRenderer.js"))
              return "three-renderers";
            if (id.includes("/shaders/") && !id.endsWith("/UniformsUtils.js") && !id.includes("/default_"))
              return "three-renderers";
          }
          if (id.includes("/three/src/")) return "three-core";
          if (id.includes("/node_modules/")) return "vendor";
        },
      },
    },
  },
  plugins: [react()],
  // Avoid a Vite reload during the first worker-based reference fit.
  optimizeDeps: { include: ["openscad-wasm"] },
  clearScreen: false,
  // Exposed to the About dialog (and anywhere else the app version shows).
  define: {
    __APP_VERSION__: JSON.stringify(tauriConf.version),
  },
  server: {
    port: 1420,
    strictPort: true,
    host: host || false,
    hmr: host
      ? {
          protocol: "ws",
          host,
          port: 1421,
        }
      : undefined,
    watch: {
      ignored: ["**/src-tauri/**"],
    },
  },
});
