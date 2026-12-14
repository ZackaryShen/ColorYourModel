import type { VisibleRegions } from "./geometryEvidence";

type Wheel = { x: number; y: number; r: number };
type Pixel = { x: number; y: number };
export type LateralSpan = (id: number) => [number, number] | undefined;

// Values are shared with the Rust geometry prompt (1 and 2 identify axle supports).
export const bodyShape = { saddle: 3, tank: 4, tankPanel: 5, rearPanel: 6 } as const;

// Measure in wheelbase and tire-radius units. Only infer neighboring covers
// after finding a unique recessed seat along the upper silhouette.
export function motorcycleBody(
  view: VisibleRegions,
  regions: Map<number, Pixel[]>,
  front: Wheel,
  rear: Wheel,
  span: LateralSpan,
) {
  const r = (front.r + rear.r) / 2,
    base = rear.x - front.x;
  const outline = new Int32Array(view.columns).fill(view.silhouette.length);
  view.silhouette.forEach((v, i) => {
    if (v) outline[i % view.columns] = Math.min(outline[i % view.columns], Math.floor(i / view.columns));
  });
  const profiles = [];
  for (const [id, points] of regions) {
    const upper = new Map<number, number>();
    let mid = 0,
      height = 0,
      start = Infinity,
      end = -Infinity,
      low = Infinity,
      high = -Infinity;
    for (const { x, y } of points) {
      const u = (x - front.x) / base,
        h = (front.y + u * (rear.y - front.y) - y) / r;
      mid += u;
      height += h;
      start = Math.min(start, u);
      end = Math.max(end, u);
      low = Math.min(low, h);
      high = Math.max(high, h);
      upper.set(Math.floor(x), Math.min(y, upper.get(Math.floor(x)) ?? Infinity));
    }
    mid /= points.length;
    height /= points.length;
    // Ignore running gear below the top of a wheel and the handlebar above the body.
    if (height < 1 || height > 2.5 || mid < 0.2 || mid > 1 || end - start < 0.12) continue;
    const limits = span(id);
    if (!limits) continue;
    const [left, right] = limits;
    const inner = (Math.max(0, left, -right) * view.columns) / r;
    const breadth = ((right - left) * view.columns) / r;
    const roof = [...upper].sort(([x], [y]) => x - y);
    const exposed = roof.filter(([x, y]) => y - outline[x] < r / 3).length / roof.length;
    // A saddle dips between the tank and tail. Average over bands to ignore tiny tabs.
    const mean = (a: number, b: number) => {
      const band = roof.slice(Math.floor(a * roof.length), Math.ceil(b * roof.length));
      return band.reduce((s, [, y]) => s + y, 0) / band.length;
    };
    const dip = (mean(0.4, 0.6) - (mean(0, 0.2) + mean(0.8, 1)) / 2) / r;
    profiles.push({ id, start, end, mid, height, inner, breadth, exposed, dip, rise: high - low });
  }
  const roles = new Map<number, number>();
  const seats = profiles.filter(
    (p) =>
      p.mid > 0.45 &&
      p.mid < 0.8 &&
      p.end - p.start > 0.25 &&
      p.exposed > 0.5 &&
      p.inner < 0.2 &&
      p.breadth > 0.2 &&
      p.dip > 0.1,
  );
  if (seats.length !== 1) return roles;
  const seat = seats[0];
  roles.set(seat.id, bodyShape.saddle);
  for (const p of profiles) {
    if (p === seat || p.exposed > 0.4) continue;
    // Covers below the seat are offset from the center plane. A taller,
    // inboard shell immediately ahead of the low point is the tank cover.
    if (
      p.mid > seat.mid &&
      p.start < seat.end &&
      p.inner > 0.25 &&
      p.rise > 0.5 &&
      p.height < seat.height + 0.25
    ) {
      roles.set(p.id, bodyShape.rearPanel);
    } else if (p.mid < seat.mid && p.end > seat.start && p.start < seat.start + 0.05) {
      if (p.inner < 0.25 && p.breadth > 0.25 && p.rise > 0.5 && p.height > seat.height)
        roles.set(p.id, bodyShape.tank);
      // Keep the panel close to the front lip of the saddle in both axes.
      else if (
        p.inner > 0.25 &&
        p.mid > seat.start - 0.1 &&
        p.height > seat.height - 0.2 &&
        p.height < seat.height + 0.15
      )
        roles.set(p.id, bodyShape.tankPanel);
    }
  }
  return roles;
}

export function bodyName(shape: number, raw: string, zh: boolean) {
  // Only the elevated outboard patch at the saddle lip rules out a lower crankcase cover.
  if (shape === bodyShape.tankPanel && /^(发动机侧盖|曲轴箱侧盖|(?:engine|crankcase) side cover)$/i.test(raw))
    return zh ? "油箱侧板" : "Tank side panel";
  // Do not repurpose names outside this group, e.g. a silencer under the tail.
  if (
    !/^(座垫|坐垫|座椅|车座|油箱|燃油箱|油箱罩|油箱侧护板|燃油箱侧板|侧板下部|侧板|侧盖|侧护板|后侧板|车架|副车架|尾壳侧板|排气尾段护罩|seat|saddle|(?:fuel )?tank(?: cover| side panel)?|(?:rear )?side panel|subframe|frame)$/i.test(
      raw,
    )
  )
    return;
  switch (shape) {
    case bodyShape.saddle:
      return zh ? "座垫" : "Saddle";
    case bodyShape.tank:
      return zh ? "油箱罩" : "Tank cover";
    case bodyShape.tankPanel:
      return zh ? "油箱侧板" : "Tank side panel";
    case bodyShape.rearPanel:
      return zh ? "后侧板" : "Rear side panel";
  }
}
