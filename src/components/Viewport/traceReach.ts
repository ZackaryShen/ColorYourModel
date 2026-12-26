// Connectivity is local to the current footprint. A distant bridge joining
// two prongs of the same shell must not carry paint across the gap.
export class TraceReach {
  private readonly parent: Int32Array;
  private readonly reached: Uint8Array;
  private readonly opacity: Uint8ClampedArray;
  private slopes?: Float32Array;

  constructor(
    private readonly cols: number,
    private readonly depths: Float32Array,
    private readonly shells?: Uint32Array
  ) {
    this.parent = new Int32Array(depths.length);
    this.reached = new Uint8Array(depths.length);
    this.opacity = new Uint8ClampedArray(depths.length);
  }

  reset() {
    this.parent.fill(0);
    this.reached.fill(0);
    this.opacity.fill(0);
    this.slopes?.fill(0);
  }

  // Negative roots store sizes. Zero is an uncovered cell.
  private root(i: number) {
    while (this.parent[i] > 0) {
      const next = this.parent[i] - 1;
      if (this.parent[next] > 0) this.parent[i] = this.parent[next];
      i = next;
    }
    return i;
  }

  // Depth change over one grid step along the hit triangle's tangent plane.
  slope(index: number, dx: number, dy: number) {
    this.slopes ??= new Float32Array(this.depths.length * 2);
    this.slopes[2 * index] = dx;
    this.slopes[2 * index + 1] = dy;
  }

  private join(i: number, j: number, limit: number) {
    if (!this.parent[j] || (this.shells && this.shells[i] !== this.shells[j])) return;
    const delta = this.depths[j] - this.depths[i];
    if (Math.abs(delta) > limit) {
      // Both tangents must account for the jump. A single steep face beside
      // an unrelated foreground shelf must not bridge the gap.
      if (!this.slopes) return;
      const axis = Math.abs(j - i) === 1 ? 0 : 1;
      const step = j > i ? delta : -delta;
      if (
        Math.abs(step - this.slopes[2 * i + axis]) > limit / 2 ||
        Math.abs(step - this.slopes[2 * j + axis]) > limit / 2
      )
        return;
    }
    let a = this.root(i),
      b = this.root(j);
    if (a === b) return;
    if (this.parent[a] > this.parent[b]) [a, b] = [b, a];
    this.parent[a] += this.parent[b];
    this.parent[b] = a + 1;
    this.reached[a] |= this.reached[b];
  }

  cover(i: number, alpha: number, depthLimit: number) {
    this.opacity[i] = alpha;
    if (this.parent[i]) return;
    this.parent[i] = -1;
    if (i % this.cols) this.join(i, i - 1, depthLimit);
    if ((i + 1) % this.cols) this.join(i, i + 1, depthLimit);
    this.join(i, i - this.cols, depthLimit);
    this.join(i, i + this.cols, depthLimit);
  }

  // Anchor at the closest sampled surface beside a real cursor hit.
  seed(x: number, y: number, depth: number, shell: number | undefined, limit: number) {
    const col = Math.floor(x - 0.5),
      row = Math.floor(y - 0.5);
    let nearest = -1,
      best = Infinity;
    for (let j = row; j <= row + 1; j++)
      for (let i = col; i <= col + 1; i++) {
        if (i < 0 || i >= this.cols) continue;
        const id = j * this.cols + i;
        if (!this.parent[id] || (this.shells && this.shells[id] !== shell)) continue;
        const delta = this.depths[id] - depth;
        const predicted = this.slopes
          ? (i + 0.5 - x) * this.slopes[id * 2] + (j + 0.5 - y) * this.slopes[id * 2 + 1]
          : 0;
        const d = Math.min(Math.abs(delta), Math.abs(delta - predicted));
        if (d > limit) continue;
        const score = (i + 0.5 - x) ** 2 + (j + 0.5 - y) ** 2 + (d / limit) ** 2;
        if (score < best) {
          nearest = id;
          best = score;
        }
      }
    if (nearest !== -1) this.reached[this.root(nearest)] = 1;
    return nearest !== -1;
  }

  coverage(index: number) {
    return this.opacity[index] && this.reached[this.root(index)] ? this.opacity[index] : 0;
  }
}
