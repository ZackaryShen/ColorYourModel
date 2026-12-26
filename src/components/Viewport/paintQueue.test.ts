import { describe, it, expect } from "vitest";
import { createSerialPaintQueue, type PaintJob } from "./paintQueue";

// Regression tests for issue #20: v0.1.1's enqueue→drain loop forwarded
// wholeRegion/hoveredSegment/renderedHover but NOT strokeId, so the backend
// received `stroke_id: None` for every pointermove sample, never coalesced,
// and one Ctrl+Z peeled back a single sample of the drag. These tests pin the
// forwarding at the layer where the field was dropped.

/** Let the drain's microtasks/macrotasks run. One setTimeout turn is enough
 *  for one `await` inside the consumer. */
const flush = () => new Promise<void>((r) => setTimeout(r, 0));

const job = (over: Partial<PaintJob> = {}): PaintJob => ({
  faceId: 0,
  wholeRegion: false,
  strokeId: 1,
  ...over,
});

describe("createSerialPaintQueue", () => {
  it("delivers every job that reaches the consumer with its strokeId intact (#20)", async () => {
    const received: PaintJob[] = [];
    const q = createSerialPaintQueue<PaintJob>(async (j) => {
      await flush();
      received.push(j);
    });

    // One drag: pointerdown + five pointermove samples, one stroke id.
    const enqueued = [10, 11, 12, 13, 14, 15].map((face) =>
      job({ faceId: face, strokeId: 7 })
    );
    for (const j of enqueued) q.enqueue(j);
    for (let i = 0; i < 10; i++) await flush();

    expect(received.length).toBeGreaterThan(0);
    // THE regression: v0.1.1 delivered `strokeId: undefined`, the backend saw
    // None, and every sample became its own undo entry ("Ctrl+Z peels the
    // stroke apart"). Each delivered job must carry the drag's id verbatim.
    for (const j of received) expect(j.strokeId).toBe(7);
    // Latest-wins: the most recent enqueue is never dropped.
    expect(received[received.length - 1]).toBe(enqueued[enqueued.length - 1]);
    // Delivered jobs are the enqueued objects, not rebuilt/shaped copies.
    for (const j of received) expect(enqueued).toContain(j);
  });

  it("keeps only the most recent job while a call is in flight (latest-wins)", async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const delivered: number[] = [];
    const q = createSerialPaintQueue<PaintJob>(async (j) => {
      if (j.faceId === 0) await gate; // hold the first call in flight
      delivered.push(j.faceId);
    });

    q.enqueue(job({ faceId: 0 }));
    q.enqueue(job({ faceId: 1 }));
    q.enqueue(job({ faceId: 2 }));

    release();
    await flush();
    expect(delivered).toEqual([0, 2]);
  });

  it("a new drag's strokeId reaches the consumer without bleeding from the previous stroke", async () => {
    const received: number[] = [];
    const q = createSerialPaintQueue<PaintJob>(async (j) => {
      await flush();
      received.push(j.strokeId as number);
    });

    q.enqueue(job({ strokeId: 7 }));
    await flush();
    await flush();
    q.enqueue(job({ strokeId: 8 }));
    await flush();
    await flush();

    expect(received).toEqual([7, 8]);
  });

  it("a failing job does not kill the queue", async () => {
    const delivered: number[] = [];
    const q = createSerialPaintQueue<PaintJob>(async (j) => {
      if (j.faceId === 1) throw new Error("ipc down");
      delivered.push(j.faceId);
    });

    q.enqueue(job({ faceId: 0 }));
    await flush();
    q.enqueue(job({ faceId: 1 }));
    await flush();
    q.enqueue(job({ faceId: 2 }));
    await flush();

    expect(delivered).toEqual([0, 2]);
  });
});

it('cancels unsent work and can resume after a StrictMode effect reset', async () => {
  let finish!: () => void;
  const seen: number[] = [];
  const queue = createSerialPaintQueue<number>(async job => { seen.push(job); if (job === 1) await new Promise<void>(r => { finish = r; }); });
  queue.enqueue(1); queue.enqueue(2);
  queue.cancel(); finish();
  await Promise.resolve(); await Promise.resolve();
  queue.enqueue(3);
  expect(seen).toEqual([1, 3]);
});

it("keeps both completed gestures between coalesced brush samples", async () => {
  let finish!: () => void;
  const seen: string[] = [];
  const queue = createSerialPaintQueue<string>(async job => {
    seen.push(job);
    if (job === "running") await new Promise<void>(resolve => { finish = resolve; });
  });
  queue.enqueue("running");
  queue.enqueue("old sample");
  queue.enqueue("final sample");
  queue.enqueue("first gradient", "gesture");
  queue.enqueue("second gradient", "gesture");
  queue.enqueue("later sample");
  finish();
  await flush();
  expect(seen).toEqual(["running", "final sample", "first gradient", "second gradient", "later sample"]);
});

it("applies undo after already entered gestures and before later paint", async () => {
  let release!: () => void;
  const inFlight = new Promise<void>(resolve => { release = resolve; });
  const seen: string[] = [];
  const queue = createSerialPaintQueue<string>(async job => {
    if (job === "gradient B") await inFlight;
    seen.push(job);
  });
  queue.enqueue("gradient B", "gesture");
  queue.enqueue("gradient C", "gesture");
  const undone = queue.enqueueAction("undo");
  queue.enqueue("later paint");
  expect(seen).toEqual([]);
  release();
  await undone;
  expect(seen).toEqual(["gradient B", "gradient C", "undo", "later paint"]);
});

it("settles history callers when a tab departure drops the queued operation", async () => {
  let release!: () => void;
  const inFlight = new Promise<void>(resolve => { release = resolve; });
  const seen: string[] = [];
  const queue = createSerialPaintQueue<string>(async job => {
    seen.push(job);
    if (job === "paint") await inFlight;
  });
  queue.enqueue("paint", "gesture");
  const dropped = queue.enqueueAction("undo");
  queue.cancel();
  await dropped;
  release();
  expect(seen).toEqual(["paint"]);
});

it("keeps accepted edits until both the reply and its local patch finish", async () => {
  let release!: () => void;
  const seen: string[] = [];
  const queue = createSerialPaintQueue<string>(async name => {
    if (name === "gradient") await new Promise<void>(done => { release = done; });
    seen.push(name);
  });
  expect(queue.whenIdle()).toBeNull();
  queue.enqueue("gradient", "gesture");
  queue.enqueue("eraser");
  queue.enqueue("last dab");
  expect(queue.queuedJobs()).toEqual(["last dab"]);
  const saved = queue.whenIdle()!.then(() => seen.push("save"));
  queue.enqueue("finalize", "gesture");
  expect(seen).toEqual([]);
  release();
  await saved;
  expect(seen).toEqual(["gradient", "last dab", "finalize", "save"]);
  expect(queue.whenIdle()).toBeNull();
});


it("reserves input for edits waiting behind a brush gesture and releases it on failure", async () => {
  let finish!: () => void;
  const q = createSerialPaintQueue<string>(async job => {
    if (job === "brush") await new Promise<void>(done => { finish = done; });
    if (job === "cut") throw Error("stale");
  });
  q.enqueue("brush", "gesture");
  expect(q.hasPendingAction()).toBe(false);
  const undo = q.enqueueAction("undo");
  const cut = q.enqueueAction("cut");
  expect(q.hasPendingAction()).toBe(true);
  finish();
  await undo;
  await expect(cut).rejects.toThrow("stale");
  expect(q.hasPendingAction()).toBe(false);
  q.enqueue("brush", "gesture");
  const pending = q.enqueueAction("undo");
  q.cancel();
  await pending;
  expect(q.hasPendingAction()).toBe(false);
  finish();
  await q.whenIdle();
});
