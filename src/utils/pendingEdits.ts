type Drain = () => Promise<void> | null;

let current: Drain | null = null;

/** Only the active viewport owns the edit stream. An idle stream stays synchronous. */
export function registerEditDrain(drain: Drain) {
  current = drain;
  return () => {
    if (current === drain) current = null;
  };
}

/** Await before setting importBusy/saveBusy, which would reject accepted paint commands. */
export function pendingEdits() {
  return current?.() ?? null;
}

export function pointerBarrier(idle: Drain) {
  let gesture: Promise<void> | null = null;
  let release: (() => void) | null = null;
  // A new gesture can begin before the previous IPC response arrives.
  async function settle(next: Promise<void>) {
    for (;;) {
      await next;
      const pending = gesture ?? idle();
      if (!pending) return;
      next = pending;
    }
  }
  return {
    begin() {
      if (!gesture)
        gesture = new Promise<void>((done) => {
          release = done;
        });
    },
    end() {
      release?.();
      gesture = release = null;
    },
    active: () => gesture !== null,
    drain() {
      const pending = gesture ?? idle();
      return pending && settle(pending);
    },
  };
}
