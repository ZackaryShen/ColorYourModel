// Render only these templates with validated numeric parameters.
import { readFileSync } from "node:fs";
import { createInterface } from "node:readline";
import { createOpenSCAD } from "openscad-wasm";

const templates = new Map([
  ["box", "cube([1, 1, 1]);"],
  ["cylinder", "cylinder(h=1, r=1, $fn=64);"],
]);

function templateSource(kind, parameters) {
  if (templates.has(kind)) return templates.get(kind);
  if (kind !== "profile" || !parameters || typeof parameters !== "object") {
    throw new Error("Expected a box, cylinder or profile template");
  }
  const { profile, height } = parameters;
  if (!Array.isArray(profile) || profile.length < 3 || profile.length > 32 ||
      !profile.every(point => Array.isArray(point) && point.length === 2 && point.every(Number.isFinite)) ||
      !Number.isFinite(height) || height <= 0) {
    throw new Error("Expected 3 to 32 finite 2D points and positive height");
  }
  return `linear_extrude(height=${height}) polygon(points=${JSON.stringify(profile)});`;
}

async function render(kind, parameters) {
  const source = templateSource(kind, parameters);
  const diagnostics = [];
  // callMain cannot be reused on openscad-wasm 0.0.4. Keep each render's
  // filesystem and runtime state separate while amortizing Node startup.
  const { FS, callMain } = (await createOpenSCAD({
    print() {},
    printErr(message) {
      if (diagnostics.length < 16) diagnostics.push(String(message).slice(0, 512));
    },
  })).getInstance();
  FS.writeFile("/solid.scad", source);
  if (callMain(["/solid.scad", "-o", "/solid.off"]) !== 0) {
    throw new Error(diagnostics.join("\n") || "OpenSCAD OFF export failed");
  }
  return FS.readFile("/solid.off", { encoding: "utf8" });
}

async function runWorker() {
  const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
  const maxJobs = 64;
  const maxRss = 384 * 1024 * 1024;
  const idle = () => setTimeout(() => lines.close(), 45_000);
  let idleTimer = idle();
  let jobs = 0;
  try {
    for await (const line of lines) {
      clearTimeout(idleTimer);
      let id = null;
      let result;
      try {
        if (Buffer.byteLength(line) > 4096) throw new Error("OpenSCAD request exceeds 4096 bytes");
        const request = JSON.parse(line);
        if (!Number.isSafeInteger(request?.id) || request.id < 1) throw new Error("Expected a numeric request ID");
        id = request.id;
        result = { off: await render(request.kind, request.parameters) };
      } catch (error) {
        result = { error: String(error).slice(0, 8192) };
      }
      const retire = ++jobs >= maxJobs || process.memoryUsage().rss >= maxRss;
      await new Promise((resolve, reject) => {
        process.stdout.write(JSON.stringify({ id, ...result, retire }) + "\n", error => error ? reject(error) : resolve());
      });
      if (retire) break;
      idleTimer = idle();
    }
  } finally {
    clearTimeout(idleTimer);
    lines.close();
    process.stdin.destroy();
  }
}

const kind = process.argv[2];
if (process.argv.length !== 3) throw new Error("Expected a box, cylinder or profile template");
if (kind === "--worker") {
  await runWorker();
} else {
  const parameters = kind === "profile" ? JSON.parse(readFileSync(0, "utf8")) : null;
  process.stdout.write(await render(kind, parameters));
}
