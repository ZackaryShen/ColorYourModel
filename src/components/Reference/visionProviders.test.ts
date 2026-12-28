import { beforeEach, describe, expect, it, vi } from "vitest";
import { invoke } from "@tauri-apps/api/core";
import {
  availableVisionProviders,
  createCustomProvider,
  loadProvider,
  removeCustomProvider,
  saveProvider,
  updateCustomProvider,
} from "./visionProviders";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn() }));

describe("vision provider manager", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.mocked(invoke).mockReset();
  });

  it("ships an Astra profile beside OpenAI-compatible profiles", () => {
    const astra = availableVisionProviders().find((provider) => provider.id === "astra");
    expect(astra).toMatchObject({
      providerType: "astra",
      model: "gpt-6.3-astra",
      command: "codex",
    });
    expect(loadProvider("astra")).toMatchObject({
      providerType: "astra",
      endpoint: "",
      model: "gpt-6.3-astra",
    });
  });

  it("creates and removes user profiles without persisting credentials", () => {
    const id = createCustomProvider();
    updateCustomProvider(id, "Office gateway");
    expect(availableVisionProviders().find((provider) => provider.id === id)?.name)
      .toBe("Office gateway");
    expect(loadProvider(id)).toMatchObject({ providerType: "openai-compatible", apiKey: "" });
    removeCustomProvider(id);
    expect(availableVisionProviders().some((provider) => provider.id === id)).toBe(false);
  });

  it("does not ask Keychain to save an Astra CLI profile", async () => {
    await saveProvider("astra", {
      providerType: "astra",
      endpoint: "",
      model: "gpt-6.3-astra",
      apiKey: "",
      command: "codex",
    });
    expect(invoke).not.toHaveBeenCalled();
    expect(localStorage.getItem("cym-reference-active-provider")).toBe("astra");
  });
});
