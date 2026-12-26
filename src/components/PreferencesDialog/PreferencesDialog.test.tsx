import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { PreferencesDialog } from "./PreferencesDialog";
import { useAppStore } from "../../store/appStore";
import { DEFAULT_EXPERIMENTAL_FEATURES } from "../../experimentalFeatures";

describe("PreferencesDialog — experimental-feature toggles", () => {
  beforeEach(() => {
    useAppStore.setState({
      language: "zh",
      experimentalFeatures: { ...DEFAULT_EXPERIMENTAL_FEATURES },
      planarRegions: [],
      multiviewRegions: [],
      crossSectionRegions: [],
    } as Partial<ReturnType<typeof useAppStore.getState>>);
  });

  const checkboxes = () => {
    fireEvent.click(screen.getByText("实验性功能"));
    return screen.getAllByRole("checkbox");
  };

  it("renders one unchecked checkbox per registry entry (default all hidden)", () => {
    render(<PreferencesDialog onClose={() => {}} />);
    const boxes = checkboxes();
    expect(boxes).toHaveLength(5);
    for (const box of boxes) {
      expect((box as HTMLInputElement).checked).toBe(false);
    }
  });

  it("toggling a checkbox writes straight through to the store", async () => {
    const user = userEvent.setup();
    render(<PreferencesDialog onClose={() => {}} />);
    await user.click(checkboxes()[0]!);
    expect(useAppStore.getState().experimentalFeatures.seedDetectPlanar).toBe(
      true,
    );
    expect(
      useAppStore.getState().experimentalFeatures.seedEyeDetect,
    ).toBe(false);
  });

  it("unchecking a detector clears its region pool (no dangling overlays)", async () => {
    // Simulate: the user detected planar regions while the feature was on,
    // then turns the feature off in the dialog.
    useAppStore.setState({
      experimentalFeatures: {
        ...DEFAULT_EXPERIMENTAL_FEATURES,
        seedDetectPlanar: true,
      },
      planarRegions: [
        {
          seed: { point: [0, 0, 0], faceIndex: 0 },
          faceIndices: [0, 1, 2],
        },
      ] as never,
    });
    const user = userEvent.setup();
    render(<PreferencesDialog onClose={() => {}} />);
    await user.click(checkboxes()[0]!);
    expect(useAppStore.getState().planarRegions).toHaveLength(0);
    expect(
      useAppStore.getState().experimentalFeatures.seedDetectPlanar,
    ).toBe(false);
  });

  it("backdrop click and the × button both close via onClose", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    const { container } = render(<PreferencesDialog onClose={onClose} />);
    fireEvent.click(container.firstChild as Element, { clientX: -1, clientY: -1 });
    expect(onClose).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "关闭偏好设置" }));
    expect(onClose).toHaveBeenCalledTimes(2);
  });
});

it("changes motion and help independently, and replays on demand", async () => {
  const user = userEvent.setup();
  const replay = vi.fn();
  useAppStore.setState({ language: "en", motionLevel: "full", guideEnabled: true, tooltipsEnabled: true });
  render(<PreferencesDialog onClose={() => {}} onReplayGuide={replay} />);
  await user.click(screen.getByRole("radio", { name: "Off" }));
  await user.click(screen.getByRole("switch", { name: /Workflow tips/ }));
  expect(useAppStore.getState()).toMatchObject({ motionLevel: "off", guideEnabled: false, tooltipsEnabled: true });
  await user.click(screen.getByRole("button", { name: "Replay walkthrough" }));
  expect(replay).toHaveBeenCalledOnce();
  expect(useAppStore.getState().guideEnabled).toBe(false);
});
