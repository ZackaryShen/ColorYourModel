import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { VisionSettings } from "./VisionSettings";
import { probeVision, type VisionConfig } from "./vision";
import { useAppStore } from "../../store/appStore";

vi.mock("./vision", async (importOriginal) => ({
  ...await importOriginal<typeof import("./vision")>(),
  probeVision: vi.fn(),
}));

describe("VisionSettings", () => {
  it("ignores a completed capability check after switching models", async () => {
    let resolve: (result: boolean) => void = () => {};
    vi.mocked(probeVision).mockImplementation(
      () =>
        new Promise((done) => {
          resolve = done;
        }),
    );
    useAppStore.setState({ language: "en" });
    const onVerify = vi.fn();
    function Form() {
      const [config, setConfig] = useState<VisionConfig>({
        endpoint: "http://localhost:1234/v1",
        model: "one",
        apiKey: "",
      });
      return (
        <VisionSettings
          config={config}
          onChange={setConfig}
          verified={false}
          onVerify={onVerify}
        />
      );
    }
    render(<Form />);
    fireEvent.click(screen.getByRole("button", { name: /verify vision/i }));
    expect(probeVision).toHaveBeenCalledOnce();
    fireEvent.change(screen.getByLabelText("Model ID"), {
      target: { value: "another-model" },
    });
    resolve(true);
    await waitFor(() =>
      expect(
        (
          screen.getByRole("button", {
            name: /verify vision/i,
          }) as HTMLButtonElement
        ).disabled,
      ).toBe(false),
    );
    expect(onVerify).not.toHaveBeenCalledWith(true);
    expect(screen.getByLabelText(/api key/i).getAttribute("type")).toBe(
      "password",
    );
  });
});

it("requires an explicit session opt-in before probing a non-loopback HTTP endpoint", async () => {
  vi.mocked(probeVision).mockClear();
  vi.mocked(probeVision).mockResolvedValue(false);
  useAppStore.setState({ language: "en" });
  function Form() {
    const [config, setConfig] = useState<VisionConfig>({
      endpoint: "http://gateway.example.test/v1",
      model: "example-model",
      apiKey: "test-key",
    });
    return <VisionSettings config={config} onChange={setConfig} verified={false} onVerify={() => {}} />;
  }
  render(<Form />);
  const verify = screen.getByRole("button", { name: /verify vision/i }) as HTMLButtonElement;
  expect(verify.disabled).toBe(true);
  const allow = screen.getByRole("checkbox", { name: /allow http/i }) as HTMLInputElement;
  fireEvent.click(allow);
  fireEvent.click(verify);
  expect(probeVision).toHaveBeenCalledWith(expect.objectContaining({ allowPlainHttp: true }));
  fireEvent.change(screen.getByLabelText(/endpoint with api prefix/i), {
    target: { value: "http://another.example.test/v1" },
  });
  expect(allow.checked).toBe(false);
  expect(verify.disabled).toBe(true);
  expect((screen.getByLabelText(/api key/i) as HTMLInputElement).value).toBe("");
});

it("shows progress while the vision check is pending", async () => {
  vi.mocked(probeVision).mockImplementation(() => new Promise(() => {}));
  useAppStore.setState({ language: "en" });
  render(<VisionSettings
    config={{ endpoint: "https://example.test/v1", model: "vision", apiKey: "" }}
    verified={false} onVerify={() => {}} onChange={() => {}}
  />);
  fireEvent.click(screen.getByRole("button", { name: /verify vision/i }));
  expect(screen.getByRole("progressbar", { name: /waiting for the model/i })).toBeTruthy();
});

it("marks only the invalid field when the model is missing", () => {
  useAppStore.setState({ language: "en" });
  render(<VisionSettings
    config={{ endpoint: "https://example.test/v1", model: "", apiKey: "" }}
    verified={false} onVerify={() => {}} onChange={() => {}}
  />);
  expect(screen.getByLabelText(/endpoint with api prefix/i).getAttribute("aria-invalid")).toBe("false");
  expect(screen.getByLabelText("Model ID").getAttribute("aria-invalid")).toBe("true");
});

it("distinguishes removing a stored Anthropic key from sending a probe", async () => {
  useAppStore.setState({ language: "en" });
  const onSave = vi.fn().mockResolvedValue(undefined);
  render(<VisionSettings
    config={{ providerType: "anthropic", endpoint: "https://api.anthropic.com/v1", model: "vision", apiKey: "" }}
    verified={false} onVerify={() => {}} onSave={onSave} onChange={() => {}}
  />);
  expect(screen.getByLabelText(/Anthropic Messages endpoint/)).toBeTruthy();
  expect((screen.getByRole("button", {name: /verify vision/i}) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: /save configuration/i }));
  await waitFor(() => expect(onSave).toHaveBeenCalledOnce());
});

it("can stop a probe and ignores its late success", async () => {
  let complete!: (value: boolean) => void;
  vi.mocked(probeVision).mockImplementation(() => new Promise((resolve) => { complete = resolve; }));
  const verified = vi.fn();
  useAppStore.setState({ language: "en" });
  render(<VisionSettings config={{ providerType: "astra", endpoint: "", model: "model", apiKey: "" }}
    verified={false} onVerify={verified} onChange={() => {}} />);
  fireEvent.click(screen.getByRole("button", { name: /verify vision/i }));
  expect(vi.mocked(probeVision).mock.calls.at(-1)?.[0].requestId).toMatch(/^[a-f0-9]{32}$/);
  fireEvent.click(screen.getByRole("button", { name: /stop check/i }));
  complete(true);
  await waitFor(() => expect(screen.queryByRole("progressbar")).toBeNull());
  expect(verified).not.toHaveBeenCalledWith(true);
});

it("reveals a failed save and its retry result without scrolling on profile-name blur", async () => {
  useAppStore.setState({ language: "en" });
  const original = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "scrollIntoView");
  const revealed: string[] = [];
  Object.defineProperty(HTMLElement.prototype, "scrollIntoView", {
    configurable: true,
    value(this: HTMLElement) { revealed.push(this.textContent ?? ""); },
  });
  try {
    const save = vi.fn().mockRejectedValueOnce(Error("Storage unavailable")).mockResolvedValueOnce(undefined);
    render(<VisionSettings providerId="custom-example" onProvider={() => {}}
      config={{ endpoint: "https://example.test/v1", model: "vision", apiKey: "" }}
      verified={false} onVerify={() => {}} onSave={save} onChange={() => {}} />);
    fireEvent.blur(screen.getByLabelText("Profile name"));
    expect(revealed).toEqual([]);
    fireEvent.click(screen.getByRole("button", { name: "Save configuration" }));
    await waitFor(() => expect(revealed).toContain("Storage unavailable"));
    fireEvent.click(screen.getByRole("button", { name: "Save configuration" }));
    await waitFor(() => expect(revealed.at(-1)).toBe("Vision provider saved"));
  } finally {
    if (original) Object.defineProperty(HTMLElement.prototype, "scrollIntoView", original);
    else Reflect.deleteProperty(HTMLElement.prototype, "scrollIntoView");
  }
});
