// Split-body dirt bike template. Calibrated on the SB-555V side view.
// X runs from front (0) to rear axle (1). Heights above the axle line
// and absolute lateral distances use the mean wheel radius.
export enum Finish {
  Dark,
  Shell,
  Metal,
  Trim,
}
const { Dark, Shell, Metal, Trim } = Finish;
type Location = { x: number; depth: number; height: number };
export type Patch = Location & {
  span: number;
  width: number;
  rise: number;
  along: number;
  outward: number;
  up: number;
  area: number;
};

// Look for separated accents instead of extrapolating a single red lamp.
// Include dark maroon pixels on the underside of the front guard.
export function hasSeparatedTrim({ data, width }: Pick<ImageData, "data" | "width">) {
  if (!width) return false;
  const bins = new Uint32Array(16);
  for (let i = 0; i < data.length; i += 4) {
    if (data[i + 3] >= 200 && data[i] > 42 && data[i] > 1.62 * Math.max(data[i + 1], data[i + 2]))
      bins[Math.floor((((i / 4) % width) * bins.length) / width)]++;
  }
  const threshold = (data.length / 4) * 0.0004;
  const first = bins.findIndex((n) => n > threshold);
  return first >= 0 && bins.some((n, i) => i - first >= 6 && n > threshold);
}

// Prefer entire crease patches. Use the individual face only where a
// continuous underside rolls across a support or a contrasting inset.
export function panelFinish(p: Patch, f: Location, base: Finish, part: string, wheelbase: number): Finish {
  const { x, depth: d, height: h, along: nx, outward: out, up, span, width, rise } = p;
  if (f.depth < 0.003) return base;
  let tone = base;
  if (x < 0.42 && h > 1.32) tone = steeringFinish(p, f, tone);
  if (x > 0.15 && x < 0.48 && h > 0.85 && h < 1.7) tone = shroudFinish(p, f, tone, part);
  if (x > 0.6 && h > 0.85) tone = tailFinish(p, f, tone, part);

  // Frame returns under the seat and the crankcase backing.
  if (h > 0.85 && h < 1.3 && d < 0.365 && x > 0.46 && x < 0.7 && !part && tone !== Trim) tone = Dark;
  if (x < 0.6 && x > 0.22 && tone === Shell && ((h < 1.1 && d < 0.38) || (h < 1.4 && f.height < 1.06 && f.depth < 0.3)))
    tone = Metal;
  if (x > 0.35 && x < 0.48 && d > 0.2 && d < 0.4 && h < 1.18 && h > 0.94 && out > 0.7 && tone === Shell) tone = Metal;
  if (part === "boot" && h < 0.63 && rise > 0.1 && width > 0.22 && span > 0.05) tone = Metal;
  if (part === "fins") return Metal;
  if (!part && h < 1.16) {
    if (x > 0.39 && x < 0.59 && h > -0.13 && h < 1.07 && d < 0.28 && up < 0.6) tone = Dark;
    if (x > 0.48 && x < 0.62 && h > -0.13 && h < 0.7 && d < 0.32 && up < -0.35) tone = Dark;
    if (x > 0.36 && x < 0.46 && h < 0.68 && d < 0.28) tone = Metal;
    if (x > 0.48 && x < 0.62 && d < 0.3 && nx < -0.55) tone = Metal;
    if (f.x > 0.48 && f.x < 0.66 && f.depth < 0.33 && f.height < 0.36 && d < 0.32) tone = Dark;
    if (f.x > 0.4 && f.x < 0.6 && f.depth < 0.22 && f.height < 0.9 && nx > -0.6) tone = Dark;
  }

  // The chain follows two long runs and wraps the sprocket, leaving
  // the hub and the outboard fixing plate exposed.
  if (x > 0.6 && x < 1 && h > -0.35 && h < 0.5 && d > 0.28 && d < 0.48 && span > 0.18) tone = Dark;
  if (f.x > 0.68 && f.x < 0.95 && f.height > -0.34 && f.height < 0.54 && f.depth > 0.3 && f.depth < 0.41 && !part)
    tone = Dark;
  if (f.x > 0.9 && f.depth > 0.3 && f.depth < 0.46 && f.height < 0.42) {
    const radius = Math.hypot((f.x - 1) * wheelbase, f.height);
    if (radius > 0.265 && radius < 0.44) tone = Dark;
  }
  return tone;
}

function steeringFinish(p: Patch, f: Location, tone: Finish) {
  const { x, depth: d, height: h, along: nx, up } = p;

  // Steering column follows the fork rake. The visor is above the
  // projecting guard, whose lip rolls away from the light upper surface.
  const rake = x - 0.1 * h;
  if (h > 2.25) tone = Dark;
  if (x < 0.2 && d < 0.38) {
    tone = Shell;
    if (x < 0.19 && h > 1.45 && h < 1.8 && up < 0.03) tone = Trim;
    if (h > 2.26 && nx < -0.4 && up < 0.55) tone = Dark;
  }
  if (h > 2.38 && d > 0.39) tone = d > 0.73 ? Dark : Metal;
  if (h < 2.5 && rake > -0.03 && rake < 0.086 && d < 0.38 && tone !== Trim && nx < 0.5) tone = Dark;
  if (h < 2.5 && Math.abs(rake) < 0.038 && d > 0.36 && d < 0.5) tone = Metal;
  if (rake > 0.045 && rake < 0.105 && d > 0.34 && d < 0.48 && tone !== Trim) tone = Dark;
  if (x < 0.21 && h > 1.79 && h < 2.27 && nx > 0.5 && d < 0.25) tone = Shell;
  if (x < 0.2 && h > 2.2 && h < 2.5 && d < 0.2 && nx > 0.35) tone = Metal;
  if (h > 1.87 && h < 2.6 && Math.abs(rake) < 0.046 && d > 0.33 && d < 0.51) tone = Metal;
  if (f.height > 2.4 && f.x > 0.23 && f.x < 0.29 && f.depth > 0.3) tone = Metal;
  if (f.height > 2.42 && f.x > 0.3 && f.depth > 0.69) tone = Dark;
  return tone;
}

function shroudFinish(p: Patch, f: Location, tone: Finish, part: string) {
  const { x, depth: d, height: h, along: nx, outward: out, up, span, width } = p;
  // Follow the lower fold of the inset, stopping at the diagonal stay.

  if (x > 0.21 && x < 0.39 && h > 1.2 && nx < -0.7 && d < 0.36) tone = Dark;
  if (x > 0.18 && h > 1 && h < 1.405 && d > 0.37 && out > 0.29 && up < 0.15) tone = Trim;
  if (x > 0.18 && x < 0.46 && h > 1.06 && h < 1.32 && up < -0.65 && (span > 0.09 || width > 0.25)) tone = Trim;
  if (x > 0.21 && x < 0.46 && h > 1.06 && h < 1.28 && up > 0.65 && d < 0.28 && !part) tone = Dark;
  if (x > 0.3 && h > 1.34 && up < -0.55 && tone === Trim) tone = Shell;
  if (x > 0.31 && h > 1.12 && h < 1.3 && up < -0.8 && d < 0.3) tone = f.x < 0.44 ? Trim : Dark;
  if (d > 0.38 && h > 0.93 && h < 1.15 && x > 0.22 && up < -0.55 && tone === Shell) tone = Trim;
  if (x < 0.29 && d > 0.4 && up < -0.65 && f.x < 0.214 && f.height > 1.15 && tone === Trim) tone = Shell;
  if (x > 0.19 && x < 0.24 && h > 1.4 && h < 1.49 && d > 0.6 && up < -0.5 && out > 0.4) tone = Trim;
  if (Math.abs(x - 0.09 * h - 0.15) < 0.035 && d > 0.68 && h < 1.62) tone = Metal;
  if (
    f.height > 1 &&
    f.height < 1.57 &&
    Math.abs(f.x - 0.095 * f.height - 0.15) < 0.025 &&
    f.depth > 0.68 &&
    f.depth < 0.82
  )
    tone = Metal;
  return tone;
}

function tailFinish(p: Patch, f: Location, tone: Finish, part: string) {
  const { x, depth: d, height: h, along: nx, outward: out, up, span, width, rise } = p;

  // The two sides of the swept ridge share a footprint. Only its
  // outward, upward flank continues the accent. Exclude the broad roof.
  if (tone === Trim) tone = Shell;
  if (x < 1.06 && h > 0.96 && h < 1.95 && d > 0.4 && nx < -0.15 && out > 0.25 && up > -0.05 && up < 0.55 && span > 0.15)
    tone = Trim;
  if (x < 1.05 && h > 1.1 && h < 1.9 && d > 0.48 && out > 0.45 && up > -0.12 && up < 0.56 && nx < -0.22) tone = Trim;
  if (x < 0.73 && h > 0.92 && h < 1.36 && d > 0.35 && nx < -0.45) tone = Trim;
  if (x < 0.89 && h < 1 && up < -0.65 && span > 0.1) tone = Shell;
  // Separate the tail lamps, bevels, and dark underside from the cowl.
  if (x > 1.05) {
    if (h > 2 && out > 0.65 && up < 0.23 && p.area > 0.015) tone = Trim;
    if (
      x < 1.19 &&
      h > 2.09 &&
      h < 2.37 &&
      out < 0.8 &&
      width < 0.08 &&
      rise < 0.045 &&
      span > 0.032 &&
      (d > 0.54 || d < 0.17)
    )
      tone = Trim;
    if (h > 1.6 && h < 2.1 && up < -0.23) tone = Dark;
    if (h > 1.72 && out < -0.5) tone = f.height < 2 ? Dark : Shell;
  }
  if (x > 0.79 && h > 1.05 && h < 1.65 && d < 0.62 && span < 0.1 && tone !== Trim) tone = Metal;
  if (h > 1 && h < 1.6 && x > 0.8 && span > 0.22 && up < -0.55) tone = f.height < 1.28 ? Metal : Shell;
  if (part === "silencer") tone = f.x >= 0.97 && f.depth < (f.x > 1 ? 0.4 : 0.29) ? Metal : Dark;
  return tone;
}
