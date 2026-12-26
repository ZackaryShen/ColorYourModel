import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { StudioZoom } from "./Studio";

it("zooms from the sheet header and toolbar without consuming system shortcuts", async () => {
  const user = userEvent.setup();
  const open = HTMLDialogElement.prototype.showModal,
    close = HTMLDialogElement.prototype.close;
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
  const view = render(<StudioZoom title="Source" zh={false} image="local.png" close={vi.fn()} />);
  try {
    screen.getByRole("button", { name: "Close panel" }).focus();
    await user.keyboard("=");
    expect(screen.getByText("150%")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Zoom in" }));
    await user.keyboard("{Control>}-{/Control}");
    expect(screen.getByText("200%")).toBeTruthy();
    await user.keyboard("0");
    expect(screen.getByText("100%")).toBeTruthy();
  } finally {
    view.unmount();
    HTMLDialogElement.prototype.showModal = open;
    HTMLDialogElement.prototype.close = close;
  }
});
