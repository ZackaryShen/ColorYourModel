// Rear elevation of a split, high-exhaust bike. Heights are measured
// down from the pale cowl roof in units of roof-to-outlet distance.
export type RearProfile = { start: number; end: number; spacing: number; indicators: boolean };
type Disk = { x: number; y: number; size: number };

function darkDisks({ data, width, height }: ImageData) {
  const mask = new Uint8Array(width * height);
  const queue = new Uint32Array(mask.length);
  const disks: Disk[] = [];
  for (let i = 0; i < mask.length; i++) {
    const j = 4 * i;
    if (data[j + 3] >= 200 && Math.max(data[j], data[j + 1], data[j + 2]) < 35) mask[i] = 1;
  }
  for (let i = 0; i < mask.length; i++) {
    if (!mask[i]) continue;
    let minX = width,
      maxX = 0,
      minY = height,
      maxY = 0,
      count = 0;
    function add(k: number) {
      if (!mask[k]) return;
      mask[k] = 0;
      queue[count++] = k;
    }
    add(i);
    for (let j = 0; j < count; j++) {
      const k = queue[j],
        x = k % width,
        y = Math.floor(k / width);
      minX = Math.min(x, minX);
      minY = Math.min(y, minY);
      maxX = Math.max(x, maxX);
      maxY = Math.max(y, maxY);
      if (x) add(k - 1);
      if (x + 1 < width) add(k + 1);
      if (y) add(k - width);
      if (y + 1 < height) add(k + width);
    }
    const w = maxX - minX + 1,
      h = maxY - minY + 1;
    const fill = count / (w * h);
    // A disk fills π/4 of its bounding square. Reject noise, text and rectangular labels.
    if (Math.min(w, h) < Math.max(6, 0.75 * Math.max(w, h)) || fill < 0.6 || fill > 0.93) continue;
    disks.push({ x: (minX + maxX) / 2, y: (minY + maxY) / 2, size: (w + h) / 2 });
    if (disks.length > 32) return [];
  }
  return disks;
}

function readStack({ data, width }: ImageData, a: Disk, b: Disk): RearProfile | null {
  const gap = Math.abs(b.x - a.x);
  // Approximate frontal projection: outlets are 4–6 bore widths apart.
  if (gap < 3.5 * Math.max(a.size, b.size) || gap > 6 * Math.min(a.size, b.size) || Math.abs(a.y - b.y) > gap * 0.07)
    return null;
  const cx = (a.x + b.x) / 2,
    cy = (a.y + b.y) / 2;
  const half = Math.floor(gap * 0.4);
  const left = Math.round(cx) - half;
  const right = Math.round(cx) + half;
  let roof = -1,
    start = -1,
    end = -1,
    amberLeft = 0,
    amberRight = 0;
  for (let y = Math.max(0, Math.floor(cy - gap * 1.35)); y < cy - gap * 0.4; y++) {
    let light = 0,
      red = 0,
      dark = 0;
    for (let x = Math.max(0, Math.floor(cx - gap * 0.8)); x < Math.min(width, cx + gap * 0.8); x++) {
      const i = 4 * (y * width + x);
      if (data[i + 3] < 200) continue;
      const r = data[i],
        g = data[i + 1],
        blue = data[i + 2];
      if (x < left || x > right) {
        if (roof >= 0 && r > 85 && g < r * 0.82 && g > blue * 1.6) {
          if (x < left) amberLeft++;
          else amberRight++;
        }
        continue;
      }
      if (Math.min(r, g, blue) > 165) light++;
      else if (r > 50 && r > 1.6 * Math.max(g, blue) && blue > g * 0.6) red++;
      else if (Math.max(r, g, blue) < 65) dark++;
    }
    const samples = right - left + 1;
    if (roof < 0 && light > samples * 0.7) roof = y;
    if (roof >= 0 && start < 0 && red > samples * 0.1) start = y;
    if (start >= 0 && dark > samples * 0.5) {
      end = y;
      break;
    }
  }
  if (roof < 0 || start < 0 || end < 0) return null;
  const height = cy - roof;
  if (start - roof < height * 0.06 || end - roof > height * 0.37 || end - start < Math.max(2, height * 0.045))
    return null;
  return {
    start: (start - roof) / height,
    end: (end - roof) / height,
    spacing: gap / height,
    indicators: Math.min(amberLeft, amberRight) > gap * gap * 0.002,
  };
}

export function rearProfile(photos: ImageData[]) {
  const profiles: RearProfile[] = [];
  for (const photo of photos) {
    const disks = darkDisks(photo);
    for (let i = 0; i < disks.length; i++)
      for (let j = 0; j < i; j++) {
        const profile = readStack(photo, disks[i], disks[j]);
        if (profile) profiles.push(profile);
      }
  }
  if (!profiles.length) return null;
  // Use the middle of the observed interval, independent of order and
  // duplicate uploads. A conflicting lamp position invalidates the fit.
  const interval = (key: "spacing" | "start" | "end", tolerance: number) => {
    const values = profiles.map((p) => p[key]);
    const min = Math.min(...values),
      max = Math.max(...values);
    return max - min > tolerance ? null : (min + max) / 2;
  };
  const spacing = interval("spacing", 0.12),
    start = interval("start", 0.04),
    end = interval("end", 0.04);
  if (spacing === null || start === null || end === null) return null;
  return { spacing, start, end, indicators: profiles.every((p) => p.indicators) };
}
