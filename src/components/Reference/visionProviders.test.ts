import { beforeEach, describe, expect, it, vi } from "vitest";
import { invoke } from "@tauri-apps/api/core";
import {
  availableVisionProviders,
  createCustomProvider,
  loadProvider,
  removeCustomProvider,
  removeProviderCredential,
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

  it("removes credentials for both the saved and current endpoint", async () => {
    const id = createCustomProvider();
    localStorage.setItem(`cym-reference-active-provider.${id}`, JSON.stringify({
      endpoint: "https://old.example/v1", model: "vision-old",
    }));
    await removeProviderCredential(id, {
      providerType: "openai-compatible",
      endpoint: "https://new.example/v1",
      model: "vision-new",
      apiKey: "",
    });
    expect(invoke).toHaveBeenCalledTimes(2);
    expect(vi.mocked(invoke).mock.calls.map(([name, args]) => [name, args])).toEqual([
      ["save_vision_credential", expect.objectContaining({ endpoint: "https://new.example/v1" })],
      ["save_vision_credential", expect.objectContaining({ endpoint: "https://old.example/v1" })],
    ]);
    expect(availableVisionProviders().some((provider) => provider.id === id)).toBe(false);
  });

  it("saves the replacement credential before retiring the old endpoint", async () => {
    const id = createCustomProvider();
    localStorage.setItem(`cym-reference-active-provider.${id}`, JSON.stringify({
      endpoint: "https://old.example/v1", model: "vision-old",
    }));
    await saveProvider(id, {
      providerType: "openai-compatible",
      endpoint: "https://new.example/v1",
      model: "vision-new",
      apiKey: "new-key",
    });
    const calls = vi.mocked(invoke).mock.calls;
    expect(calls).toHaveLength(2);
    expect(calls[0][1]).toEqual(expect.objectContaining({
      endpoint: "https://new.example/v1",
      credential: expect.objectContaining({ apiKey: "new-key" }),
    }));
    expect(calls[1][1]).toEqual(expect.objectContaining({
      endpoint: "https://old.example/v1",
      credential: { apiKey: "", verifiedModel: null },
    }));
  });
});
