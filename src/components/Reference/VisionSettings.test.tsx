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
