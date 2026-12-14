import { motorcycleBody, bodyName, type LateralSpan } from "./motorcycleBody";
import { fitOblique } from "./motorcyclePerspective";
import type { VisibleRegions } from "./geometryEvidence";
import type { GeometryClass } from "./geometryClasses";

type Wheel = { x: number; y: number; r: number; score: number };
type Axles = [Wheel, Wheel];

// Fit only the lower tire arc. The fork and body often hide its upper half.
// Normalize horizontal resolution so a 2-pixel band tolerates antialiasing.
export function findAxles(width: number, height: number, hit: (i: number) => boolean): Axles | undefined {
  const w = 240,
    scale = width / w,
    h = Math.floor(height / scale);
  if (width < 96 || h < 64 || h > w * 2) return;
  const mask = new Uint8Array(w * h);
  for (let i = 0; i < mask.length; i++) {
    mask[i] = +hit(Math.floor(((i % w) + 0.5) * scale) + width * Math.floor((Math.floor(i / w) + 0.5) * scale));
  }
  const arc = Array.from({ length: 24 }, (_, i) => {
    const angle = (Math.PI * (i + 0.5)) / 24;
    return [Math.cos(angle), Math.sin(angle)];
  });
  const candidates: Wheel[] = [];
  const solid = (x: number, y: number) => mask[Math.round(y) * w + Math.round(x)];
  // A wheel spanning at least an eighth of the photo still has 15 samples per radius.
  for (let r = 15; r <= Math.min(55, h / 2); r++) {
    for (const aspect of [1, 0.85, 0.7]) {
      const offsets = arc.map(([u, v]) => [u * aspect * (r - 2), v * (r - 2), u * aspect * (r + 2), v * (r + 2)]);
      const margin = Math.ceil((r + 2) * aspect);
      for (let x = margin; x < w - margin; x++) {
        for (let y = Math.max(r, Math.floor(h * 0.4)); y < h - r; y++) {
          if (!solid(x, y + r - 2) || solid(x, y + r + 2)) continue;
          let missed = 0;
          for (const [ix, iy, ox, oy] of offsets) {
            if ((!solid(x + ix, y + iy) || solid(x + ox, y + oy)) && ++missed > 6) break;
          }
          // Same three-quarter arc support required by the sidewall detector.
          if (missed <= 6) {
            let precise = 0;
            for (const [u, v] of arc) {
              if (
                solid(x + u * aspect * (r - 0.5), y + v * (r - 0.5)) &&
                !solid(x + u * aspect * (r + 0.5), y + v * (r + 0.5))
              )
                precise++;
            }
            candidates.push({ x, y, r, score: arc.length - missed + precise / (arc.length + 1) });
          }
        }
      }
    }
  }
  candidates.sort((a, b) => b.score - a.score);
  const peaks: Wheel[] = [];
  for (const c of candidates) {
    if (!peaks.some((p) => Math.hypot(p.x - c.x, p.y - c.y) < p.r)) peaks.push(c);
  }
  let best: Axles | undefined,
    quality = 0;
  for (const a of peaks)
    for (const b of peaks) {
      const r = Math.max(a.r, b.r),
        gap = b.x - a.x;
      // Allow foreshortening while rejecting stacked wheels and small collage insets.
      if (
        gap < 2.5 * r ||
        gap > 5.5 * r ||
        gap < w * 0.32 ||
        Math.abs(a.y - b.y) > 0.55 * r ||
        Math.min(a.r, b.r) < 0.7 * r ||
        a.score + b.score <= quality
      )
        continue;
      best = [a, b];
      quality = a.score + b.score;
    }
  const original = ({ x, y, r, score }: Wheel) => ({
    x: (x + 0.5) * scale,
    y: (y + 0.5) * scale,
    r: r * scale,
    score,
  });
  return best && [original(best[0]), original(best[1])];
}

type Pixels = Pick<ImageData, "width" | "height" | "data">;
function registerAxles(view: VisibleRegions, model: Axles, photo: Pixels, oblique: boolean) {
  const { width, height, data } = photo;
  const dark = (i: number) =>
    data[4 * i + 3] >= 128 && 0.3 * data[4 * i] + 0.6 * data[4 * i + 1] + 0.1 * data[4 * i + 2] < 128;
  const wheels = findAxles(width, height, dark);
  if (!wheels) return;
  const [a, b] = model;
  const support = (i: number) => (hasAlpha ? data[4 * i + 3] >= 128 : dark(i));
  const hasAlpha = data[3] < 128 && data[data.length - 1] < 128;
  function fit(l: Wheel, r: Wheel) {
    const sx = (r.x - l.x) / (b.x - a.x);
    const sy = (l.r + r.r) / (a.r + b.r);
    const map = (x: number, y: number) => {
      const u = (x - a.x) / (b.x - a.x);
      return [l.x + (x - a.x) * sx, l.y + (r.y - l.y) * u + (y - a.y - (b.y - a.y) * u) * sy];
    };
    let inside = 0,
      total = 0;
    for (let i = 0; i < view.silhouette.length; i += 3) {
      if (!view.silhouette[i]) continue;
      const x = i % view.columns,
        y = Math.floor(i / view.columns);
      const mx = Math.round(a.x + b.x - x - 1),
        my = Math.round(y + ((mx - x) * (b.y - a.y)) / (b.x - a.x));
      if (mx >= 0 && mx < view.columns && view.silhouette[my * view.columns + mx]) continue;
      const [px, py] = map((i % view.columns) + 0.5, Math.floor(i / view.columns) + 0.5);
      if (px >= 0 && px < width && py >= 0 && py < height && support(Math.floor(py) * width + Math.floor(px)))
        inside++;
      total++;
    }
    return { map, score: total >= 100 ? inside / total : 0 };
  }
  const direct = fit(wheels[0], wheels[1]),
    mirror = fit(wheels[1], wheels[0]);
  // Compare only asymmetric silhouette samples. Two wheels alone cannot
  // determine the facing direction. Withhold a fit below a 10-point lead.
  if (direct.score < 0.5 || direct.score - mirror.score < 0.1) return;
  return {
    map: oblique ? fitOblique(view, model, wheels, photo) : direct.map,
    radius: (wheels[0].r + wheels[1].r) / 2,
  };
}

type Photo = { pixels: Pixels; view: string };
type Pixel = { x: number; y: number };

// The circular end of a long support may contain the axle, but a hub
// should be centered and compact relative to the tire. Require a continuous span, not one outlier.
function axleRole(points: Pixel[], wheels: Axles) {
  for (const { x, y, r } of wheels) {
    if (!points.some((p) => Math.hypot(p.x - x, p.y - y) < r / 3)) continue;
    const reaches = (vertical: boolean) => {
      const bins = new Map<number, number>();
      for (const p of points) {
        const up = (y - p.y) / r,
          inward = ((p.x - x) / r) * (x === wheels[0].x ? 1 : -1);
        if (Math.abs(vertical ? inward : up) >= 0.75) continue;
        const bin = Math.floor(4 * (vertical ? up : inward));
        bins.set(bin, (bins.get(bin) ?? 0) + 1);
      }
      // Require a one-sided run along the shaft. A fork projects above the tire,
      // while an arm can disappear behind the drivetrain before the rim.
      const occupied = (i: number) => (bins.get(i) ?? 0) >= Math.max(3, points.length * 0.02);
      return (vertical ? [0, 1, 2, 3, 4, 5] : [0, 1, 2, 3]).every(occupied) && !occupied(-3);
    };
    if (reaches(true)) return 1;
    if (reaches(false)) return 2;
  }
  return 0;
}

export function axleRegistration(view: VisibleRegions, photos: Photo[], slots: number[], span?: LateralSpan) {
  const { columns, silhouette, numbers } = view;
  const wheels = findAxles(columns, silhouette.length / columns, (i) => !!silhouette[i]);
  if (!wheels) return;
  const regions = new Map<number, Pixel[]>();
  numbers.forEach((id, i) => {
    if (!id) return;
    const points = regions.get(id) ?? [];
    points.push({ x: (i % columns) + 0.5, y: Math.floor(i / columns) + 0.5 });
    regions.set(id, points);
  });
  const roles = new Map<number, number>();
  for (const [id, points] of regions) roles.set(id, axleRole(points, wheels));
  // Only a unique pair on opposing axles establishes a direction of travel.
  const supports = [...roles].filter(([, role]) => role !== 0);
  const centerOf = (role: number) => {
    const entry = supports.find(([, shape]) => shape === role);
    return (
      entry && wheels.find((w) => regions.get(entry[0])!.some((p) => Math.hypot(p.x - w.x, p.y - w.y) < w.r / 3))
    );
  };
  const front = centerOf(1),
    rear = centerOf(2);
  const oriented = supports.length === 2 && front && rear && front !== rear;
  const body =
    oriented && front && rear && span
      ? motorcycleBody(view, regions, front, rear, span)
      : new Map<number, number>();
  const hints: number[][] = [];
  const fits = new Map<number, NonNullable<ReturnType<typeof registerAxles>>>();
  slots.forEach((slot, index) => {
    const { view: direction, pixels } = photos[slot];
    if (direction !== "oblique" && direction !== "side") return;
    const fit = registerAxles(view, wheels, pixels, direction === "oblique");
    if (!fit) return;
    fits.set(slot, fit);
    for (const [id, points] of regions) {
      const cx = points.reduce((sum, p) => sum + p.x, 0) / points.length;
      const cy = points.reduce((sum, p) => sum + p.y, 0) / points.length;
      const distance = (p: Pixel) => (p.x - cx) ** 2 + (p.y - cy) ** 2;
      const point = points.reduce((a, b) => (distance(a) <= distance(b) ? a : b));
      const [x, y] = fit.map(point.x, point.y);
      if (!(x >= 0 && y >= 0 && x < pixels.width && y < pixels.height)) continue;
      hints.push([
        index + 1,
        id,
        Math.round((1000 * x) / pixels.width),
        Math.round((1000 * y) / pixels.height),
        body.get(id) ?? roles.get(id)!,
      ]);
    }
  });
  return {
    hints,
    // Sign along the locked camera's horizontal axis, independent of photo order.
    endDirection(slot: number) {
      if (!oriented || !front || !rear) return;
      if (photos[slot]?.view === "back") return Math.sign(rear.x - front.x);
      if (photos[slot]?.view === "front") return Math.sign(front.x - rear.x);
    },
    // A structural correction keeps the raw name and cannot count as
    // independent agreement, even if both photos repeated the same error.
    correct(group: GeometryClass, zh: boolean): GeometryClass {
      if (!oriented || !fits.has(group.evidence.image - 1)) return group;
      if (group.other && group.other.name !== group.name) return group;
      const corrected = bodyName(body.get(group.numbers[0]) ?? 0, group.name, zh);
      if (corrected && corrected !== group.name)
        return { ...group, name: corrected, originalName: group.name, other: undefined };
      if (group.other) return group;
      const role = roles.get(group.numbers[0]);
      const fork = role === 1 && /^(前轮毂|前轮花鼓|front (wheel )?hub)$/i.test(group.name);
      const arm = role === 2 && /^(后轮毂|后轮花鼓|rear (wheel )?hub)$/i.test(group.name);
      if (!fork && !arm) return group;
      const name = fork ? (zh ? "前叉" : "Front fork") : zh ? "后摇臂" : "Rear swingarm";
      return { ...group, name, originalName: group.name };
    },
    matches(group: GeometryClass) {
      const id = group.numbers[0],
        slot = group.evidence.image - 1;
      if (roles.get(id) && /轮毂|轮辋|轮圈|轮胎|\b(hub|rim|tyre|tire)s?\b/i.test(group.name)) return false;
      if (oriented && front && rear && /^(尾灯|后尾灯|尾灯罩|tail ?light|rear light)$/i.test(group.name)) {
        // A rear lamp must reach the rear wheel's longitudinal envelope.
        if (!regions.get(id)?.some((p) => (p.x - rear.x) * Math.sign(rear.x - front.x) >= -rear.r)) return false;
      }
      if (oriented && front && rear) {
        const points = regions.get(id);
        if (!points?.length) return false;
        const direction = photos[slot]?.view;
        if (direction === "front" || direction === "back") {
          // Require some area on the near half of the wheelbase. One stray
          // triangle on a distant part must not turn it into corroboration.
          const sign = (direction === "front" ? 1 : -1) * Math.sign(front.x - rear.x);
          const middle = (front.x + rear.x) / 2;
          if (points.filter((p) => (p.x - middle) * sign > 0).length < points.length / 10) return false;
        }
        if (/^(前挡泥板|前泥瓦|front (fender|mudguard))$/i.test(group.name)) {
          // Allow a high off-road fender one tire radius of clearance above the tread.
          const near = points.filter(
            (p) => Math.abs(p.x - front.x) <= front.r && p.y < front.y && front.y - p.y <= 2 * front.r,
          );
          if (near.length < points.length / 10) return false;
        }
      }
      const fit = fits.get(slot);
      if (!fit) return true;
      const { width, height } = photos[slot].pixels;
      const [u, v] = group.evidence.point;
      // This approximate projection can veto a remote point, never authorize a merge.
      // Half a tire radius accommodates parallax and the coarse arc fit.
      return (
        regions.get(id)?.some((p) => {
          const [x, y] = fit.map(p.x, p.y);
          return Math.hypot(x - u * width, y - v * height) <= fit.radius / 2;
        }) ?? false
      );
    },
  };
}
