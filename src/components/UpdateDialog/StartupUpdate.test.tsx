import { act, cleanup, fireEvent, render, renderHook, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { invoke } from "@tauri-apps/api/core";
import { useUpdateStore, type UpdateCheckResult } from "../../store/updateStore";
import { useAppStore } from "../../store/appStore";
import { registerEditDrain } from "../../utils/pendingEdits";
import { MenuBar } from "../MenuBar";
import { UpdateDialog } from "./UpdateDialog";
import { useAutoUpdateCheck } from "../../hooks/useAutoUpdateCheck";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn() }));
vi.mock("@tauri-apps/api/event", () => ({ listen: async () => () => {} }));
const release = {
  status: "available", latest: "2.0.1", current: "0.1.2", releaseUrl: "https://example.com",
  notes: null, assetSize: 20, canAutoInstall: true, downloadUrl: "https://example.com/setup.exe",
} as const;
const store = useUpdateStore.getState;

function check() {
  let resolve!: (v: UpdateCheckResult) => void;
  vi.mocked(invoke).mockReturnValueOnce(new Promise<UpdateCheckResult>(done => {resolve = done;}));
  act(() => store().startAutoCheck());
  return (v: UpdateCheckResult) => act(async () => { resolve(v); });
}

beforeEach(() => {
  vi.stubGlobal("__APP_VERSION__", "0.1.2");
  useAppStore.setState({ language: "en" });
});
afterEach(() => {
  cleanup();
  useAppStore.setState(useAppStore.getInitialState());
  useUpdateStore.setState(useUpdateStore.getInitialState());
  vi.resetAllMocks();
  vi.useRealTimers();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

it.each([false, true])("does not check again after a manual dismissal during startup (busy=%s)", async busy => {
  vi.stubEnv("DEV", false);
  vi.useFakeTimers();
  vi.mocked(invoke).mockResolvedValue(release);
  useAppStore.setState({isLoading:busy});
  renderHook(() => useAutoUpdateCheck());
  if (busy) {
    await vi.advanceTimersByTimeAsync(5000);
    useAppStore.setState({isLoading:false});
  }
  await act(async () => store().startManualCheck());
  store().later();
  await vi.advanceTimersByTimeAsync(36000);
  expect(invoke).toHaveBeenCalledTimes(1);
  expect(store().phase).toBe("idle");
});

it("retries a busy launch once the model has loaded", async () => {
  vi.stubEnv("DEV", false);
  vi.useFakeTimers();
  vi.mocked(invoke).mockResolvedValue(release);
  useAppStore.setState({isLoading:true});
  renderHook(() => useAutoUpdateCheck());
  await vi.advanceTimersByTimeAsync(5000);
  expect(invoke).not.toHaveBeenCalled();
  useAppStore.setState({isLoading:false});
  await vi.advanceTimersByTimeAsync(36000);
  expect(invoke).toHaveBeenCalledTimes(1);
  expect(store().phase).toBe("notice");
});

it("keeps startup and release notices out of the canvas, then opens the cached result from Help", async () => {
  const user = userEvent.setup();
  render(<><MenuBar onImport={vi.fn()} /><UpdateDialog /></>);
  const help = screen.getByRole("button", {name:"Help"});
  help.focus();
  const finish = check();
  expect(screen.queryByRole("dialog")).toBeNull();
  await finish(release);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(help);
  expect(help.getAttribute("aria-description")).toContain(release.latest);
  await user.click(help);
  await user.click(screen.getByRole("menuitem", {name:/2\.0\.1/}));
  expect(screen.getByRole("dialog").contains(document.activeElement)).toBe(true);
  expect(invoke).toHaveBeenCalledTimes(1);
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(help);
});

it("honours skip and in-flight opt-out, but manual checks can still reach that version", async () => {
  useUpdateStore.setState({skippedVersion:release.latest});
  await check()(release);
  expect(store().phase).toBe("idle");
  const finish = check();
  store().setAutoCheckEnabled(false);
  await finish({...release, latest:"2.0.2"});
  expect(store().phase).toBe("idle");
  store().startAutoCheck();
  expect(invoke).toHaveBeenCalledTimes(2);
  vi.mocked(invoke).mockResolvedValueOnce(release);
  await act(async () => store().startManualCheck());
  expect(store().phase).toBe("available");
});

it("shows a newer version only until automatic notifications are disabled", async () => {
  useUpdateStore.setState({skippedVersion:"2.0.0"});
  await check()(release);
  expect(store().phase).toBe("notice");
  store().setAutoCheckEnabled(false);
  expect(store().phase).toBe("idle");
});

it("promotes an ongoing check without sending a second request, and reports failure only on request", async () => {
  const error = {status:"check_failed", reason:"offline"} as const;
  await check()(error);
  expect(store().phase).toBe("idle");
  useUpdateStore.setState({info:release});
  const finish = check();
  store().startManualCheck();
  expect(invoke).toHaveBeenCalledTimes(2);
  await finish(error);
  expect(store()).toMatchObject({phase:"error", info:null, errorReason:"offline"});
});

it("lets the user leave a manual check and ignores late results during a subsequent request", async () => {
  render(<UpdateDialog />);
  const first = check();
  act(() => store().startManualCheck());
  fireEvent.click(screen.getByRole("button", {name:"Cancel"}));
  expect(store().phase).toBe("idle");
  const second = check();
  act(() => store().startManualCheck());
  await first(release);
  expect(store().phase).toBe("checking");
  await second({status:"up_to_date",current:"0.1.2"});
  fireEvent.click(screen.getByRole("button", {name:"Close"}));
  expect(store().phase).toBe("idle");
});

it("sees a dirty background tab before restarting, even when the current tab is clean", async () => {
  useAppStore.setState({paintDirty:false, tabs:[{dirty:true} as never]});
  useUpdateStore.setState({phase:"ready",info:release});
  render(<UpdateDialog />);
  expect(screen.getByRole("button",{name:/Return to save/})).toBeTruthy();
  expect(screen.queryByRole("button",{name:"Install and restart"})).toBeNull();
  await store().installNow();
  expect(invoke).not.toHaveBeenCalled();
});

it("rechecks the workspace after the last paint response and while saving", async () => {
  useUpdateStore.setState({phase:"ready",info:release});
  let releasePaint!: () => void;
  const pending = new Promise<void>(resolve => {releasePaint = resolve;});
  const unregister = registerEditDrain(() => pending);
  try {
    const install = store().installNow();
    expect(invoke).not.toHaveBeenCalled();
    useAppStore.setState({paintDirty:true});
    releasePaint();
    await install;
    expect(invoke).not.toHaveBeenCalled();
  } finally {
    unregister();
  }
  useAppStore.setState({paintDirty:false, saveBusy:true});
  await store().installNow();
  expect(invoke).not.toHaveBeenCalled();
});

it.each(["done", "cancelled", "failed"])("leaves a slow download immediately and drains its late %s response", async outcome => {
  let finish!: () => void;
  let releaseCancel!: () => void;
  const download = new Promise((resolve, reject) => {
    finish = () => outcome === "failed" ? reject(new Error("stalled")) : resolve({outcome});
  });
  const cancellation = new Promise<void>(resolve => { releaseCancel = resolve; });
  vi.mocked(invoke).mockImplementation(async command => {
    if (command === "download_update") return download;
    if (command === "cancel_update_download") return cancellation;
    if (command !== "discard_update") throw Error(String(command));
  });
  useUpdateStore.setState({phase:"available",info:release});
  store().updateNow();
  render(<UpdateDialog />);
  fireEvent.click(screen.getByRole("button", {name:"Cancel"}));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(store().phase).toBe("cancelling");
  store().startManualCheck();
  expect(invoke).toHaveBeenCalledTimes(2);
  await act(async () => finish());
  expect(store().phase).toBe("cancelling");
  await act(async () => releaseCancel());
  expect(store().phase).toBe("idle");
  expect(invoke).toHaveBeenCalledTimes(outcome === "done" ? 3 : 2);
  if (outcome === "done") expect(invoke).toHaveBeenCalledWith("discard_update");
});

it("keeps dismissal from racing the next download while the old installer is removed", async () => {
  let finish!: () => void;
  vi.mocked(invoke).mockReturnValueOnce(new Promise<void>(resolve => { finish = resolve; }));
  useUpdateStore.setState({phase:"ready",info:release});
  store().discardAndClose();
  store().startManualCheck();
  expect(invoke).toHaveBeenCalledTimes(1);
  expect(store().phase).toBe("cancelling");
  await act(async () => finish());
  expect(store().phase).toBe("idle");
});
