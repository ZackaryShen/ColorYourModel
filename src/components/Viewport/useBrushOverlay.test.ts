import { afterEach, expect, it, vi } from "vitest";
import { createBrushFrames } from "./useBrushOverlay";

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function delayedFrames() {
  let now = 0;
  let tick: FrameRequestCallback | undefined;
  vi.spyOn(performance, "now").mockImplementation(() => now);
  vi.stubGlobal("requestAnimationFrame", vi.fn((fn: FrameRequestCallback) => {
    tick = fn;
    return 37;
  }));
  vi.stubGlobal("cancelAnimationFrame", vi.fn());
  const draw = vi.fn();
  const frames = createBrushFrames(draw);
  return {
    draw,
    frames,
    tick: () => tick?.(now),
    input: (time: number) => {
      now = time;
      frames.request("stroke");
    },
  };
}

it("coalesces normal input and keeps a delayed frame alive while drawing newer samples", () => {
  const { frames, input, draw, tick } = delayedFrames();
  for (const t of [0, 8, 16, 24, 32]) input(t);
  expect(draw).not.toHaveBeenCalled();
  tick();
  expect(draw).toHaveBeenCalledTimes(1);
  for (const t of [40, 56, 69]) input(t);
  expect(draw).toHaveBeenCalledTimes(1);
  // Finishing a slice requests the next frame. It must not recurse.
  draw.mockImplementation(() => frames.request());
  for (const t of [76, 81, 95, 112, 120, 132, 148]) input(t);
  expect(draw).toHaveBeenCalledTimes(4);
  expect(requestAnimationFrame).toHaveBeenCalledTimes(2);
  draw.mockImplementation(() => {});
  tick();
  expect(draw).toHaveBeenCalledTimes(5);
  frames.cancel();
  expect(cancelAnimationFrame).not.toHaveBeenCalled();
});

it("removes a cancelled trace immediately without dropping the outstanding frame", () => {
  const { frames, input, draw, tick } = delayedFrames();
  input(0);
  input(42);
  expect(draw).toHaveBeenCalledTimes(1);
  frames.request("cancel");
  expect(draw).toHaveBeenCalledTimes(2);
  input(55);
  expect(draw).toHaveBeenCalledTimes(2);
  tick();
  expect(draw).toHaveBeenCalledTimes(3);
  expect(requestAnimationFrame).toHaveBeenCalledTimes(1);
});

it("does no extra work for idle and hidden overlays and resets the deadline on cancel", () => {
  const { frames, input, draw } = delayedFrames();
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  for (const t of [0, 55, 122, 182]) input(t);
  hidden.mockReturnValue(false);
  frames.request();
  expect(draw).not.toHaveBeenCalled();
  frames.cancel();
  expect(cancelAnimationFrame).toHaveBeenCalledWith(37);
  input(400);
  input(414);
  expect(draw).not.toHaveBeenCalled();
  frames.cancel();
});
