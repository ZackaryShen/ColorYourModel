import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import { useAppStore } from "../../store/appStore";
import { ViewportDisplay } from "./ViewportDisplay";

it("keeps display quality and region view when switching between studio, raw and minimal", async () => {
  useAppStore.setState({ language: "zh", segmentView: true, shadingMode: "shaded", studioMinimal: false });
  render(<ViewportDisplay />);
  const click = (name: string) => userEvent.click(screen.getByRole("button", { name }));
  await click("显示设置");
  await click("高清");
  await click("极简");
  expect(useAppStore.getState()).toMatchObject({ studioMinimal: true, shadingMode: "shaded" });
  await click("原色");
  expect(useAppStore.getState()).toMatchObject({ studioMinimal: false, shadingMode: "flat" });
  await click("工作室");
  expect(useAppStore.getState()).toMatchObject({
    studioMinimal: false, shadingMode: "shaded", renderQuality: "high", segmentView: true,
  });
  await userEvent.keyboard("{Escape}");
  expect(screen.queryByRole("button", { name: "工作室" })).toBeNull();
  expect(document.activeElement).toBe(screen.getByRole("button", { name: "显示设置" }));
});
