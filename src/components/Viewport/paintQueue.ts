/** Serialise edit commands and their render updates. Adjacent pending solid
 * samples coalesce. Completed gestures and history actions keep their place. */

/** One input sample for the solid paint tools. */
export interface PaintJob {
  faceId: number;
  wholeRegion: boolean;
  radius?: number;
  hoveredSegment?: number | null;
  renderedHover?: number | null;
  /** The backend groups samples with the same pointerdown id into one undo entry. */
  strokeId?: number | null;
}

export interface SerialPaintQueue<Job> {
  enqueue(job: Job, kind?: "sample" | "gesture"): void;
  enqueueAction(job: Job): Promise<void>;
  hasPendingAction(): boolean;
  queuedJobs(): Job[];
  whenIdle(): Promise<void> | null;
  cancel(): void;
}

type Pending<Job> = {
  job: Job;
  kind: "sample" | "gesture";
  resolve?: () => void;
  reject?: (error: unknown) => void;
};

/** Process a job and apply its result before starting the next one. */
export function createSerialPaintQueue<Job>(
  fn: (job: Job) => Promise<void>
): SerialPaintQueue<Job> {
  const pending: Pending<Job>[] = [];
  const waiters: (() => void)[] = [];
  let draining = false;
  let actions = 0;
  const add = (entry: Pending<Job>) => {
    if (entry.kind === "sample" && pending[pending.length - 1]?.kind === "sample") pending.pop();
    pending.push(entry);
    if (draining) return;
    draining = true;
    void (async () => {
      for (let next = pending.shift(); next; next = pending.shift()) {
        try {
          await fn(next.job);
          next.resolve?.();
        } catch (error) {
          next.reject?.(error);
        }
      }
      draining = false;
      for (const done of waiters.splice(0)) done();
    })();
  };
  return {
    queuedJobs: () => pending.map(entry => entry.job),
    whenIdle: () => draining ? new Promise<void>(done => waiters.push(done)) : null,
    cancel() {
      for (const entry of pending.splice(0)) entry.resolve?.();
    },
    enqueue(job: Job, kind = "sample") {
      add({ job, kind });
    },
    hasPendingAction: () => actions > 0,
    async enqueueAction(job: Job) {
      actions++;
      try {
        await new Promise<void>((resolve, reject) => add({ job, kind: "gesture", resolve, reject }));
      } finally {
        actions--;
      }
    },
  };
}
