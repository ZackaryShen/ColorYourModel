import { expect, it } from "vitest";
import { pointerBarrier, pendingEdits, registerEditDrain } from "./pendingEdits";

it("waits through pointer release, a late finalizer and an active viewport replacement", async () => {
  let applied = false;
  let complete!: () => void;
  let write: Promise<void> | null = null;
  const gate = pointerBarrier(() => write);
  const off = registerEditDrain(gate.drain);
  gate.begin();
  const save = pendingEdits()!.then(() => {
    applied = true;
  });
  gate.end();
  write = new Promise<void>((done) => {
    complete = done;
  });
  await Promise.resolve();
  expect(applied).toBe(false);
  const cleanup = registerEditDrain(() => write);
  off();
  expect(pendingEdits()).toBe(write);
  complete();
  write = null;
  await save;
  expect(applied).toBe(true);
  cleanup();
  expect(pendingEdits()).toBeNull();
});

it("does not start saving if a second drag begins while the first response is pending", async () => {
  let finish!: () => void;
  let first: Promise<void> | null = new Promise((done) => {
    finish = done;
  });
  const gate = pointerBarrier(() => first);
  let saved = false;
  const saving = gate.drain()!.then(() => {
    saved = true;
  });
  gate.begin();
  first = null;
  finish();
  await Promise.resolve();
  await Promise.resolve();
  expect(saved).toBe(false);
  gate.end();
  await saving;
  expect(saved).toBe(true);
});
