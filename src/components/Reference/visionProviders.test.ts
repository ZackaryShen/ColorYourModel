import { beforeEach, describe, expect, it, vi } from "vitest";
import { invoke } from "@tauri-apps/api/core";
import {
  availableVisionProviders,
  createCustomProvider,
  editProvider,
  restoreSavedProvider,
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

it("loads Anthropic Messages with its own protocol and requires a key for inference", async () => {
  const { isVisionConfigReady } = await import("./vision");
  const preset = loadProvider("anthropic");
  expect(preset).toMatchObject({ providerType: "anthropic", endpoint: "https://api.anthropic.com/v1" });
  expect(isVisionConfigReady(preset)).toBe(false);
  expect(isVisionConfigReady({ ...preset, apiKey: "test" })).toBe(true);
});

it.each([
  ["custom-a", "openai-compatible", "/chat/completions"],
  ["anthropic", "anthropic", "/messages"],
] as const)("does not retire a credential saved to an equivalent address on %s", async (id, providerType, suffix) => {
  vi.mocked(invoke).mockClear();
  const slot = "cym-reference-active-provider." + id;
  localStorage.setItem(slot, JSON.stringify({ endpoint: "https://STORE.test:443/v1/", model: "previous" }));
  await saveProvider(id, {
    providerType, endpoint: "https://store.test/v1" + suffix, apiKey: "new-secret", model: "updated",
  });
  expect(invoke).toHaveBeenCalledTimes(1);
  expect(localStorage.getItem(slot)).not.toContain("new-secret");
  vi.resetModules();
  const { loadProvider: reload } = await import("./visionProviders");
  expect(reload(id)).toMatchObject({ providerType, model: "updated", apiKey: "" });
});

it("does not let a stale profile switch an HTTP preset to CLI", () => {
  localStorage.setItem("cym-reference-active-provider.google", JSON.stringify({
    providerType: "astra", endpoint: "", command: "not-codex", model: "not-in-this-profile",
  }));
  expect(loadProvider("google")).toMatchObject({ providerType: "openai-compatible" });
  expect(loadProvider("google").command).toBeUndefined();
});

it("keeps unsaved edits made after starting a save and serializes conflicting writes", async () => {
  let finish!: () => void;
  vi.mocked(invoke).mockImplementationOnce(() => new Promise<void>((resolve) => { finish = resolve; }));
  const id = createCustomProvider("gateway");
  const base = {endpoint:"https://example.test/v1", model:"old", apiKey:"fixture"};
  const write = saveProvider(id,base);
  editProvider(id,{...base,model:"new"});
  try {
    await expect(removeProviderCredential(id,base)).rejects.toThrow(/in progress/i);
  } finally {
    finish();
    await write;
  }
  expect(loadProvider(id).model).toBe("new");
  expect(JSON.parse(localStorage.getItem("cym-reference-active-provider." + id)!).model).toBe("old");
});

it("does not turn an empty field into a delete while the saved key is unavailable", async () => {
  const id = createCustomProvider();
  const cfg = {endpoint:"https://host.example/v1",model:"vision",apiKey:""};
  let fail!: (reason:Error) => void;
  vi.mocked(invoke).mockClear().mockImplementationOnce(() =>
    new Promise((_, reject) => { fail = reject; }));
  const pending = restoreSavedProvider(id,cfg);
  try {
    await expect(saveProvider(id,cfg)).rejects.toThrow(/in progress/i);
  } finally {
    fail(Error("read failed"));
    await expect(pending).rejects.toThrow("read failed");
  }
  await expect(saveProvider(id,cfg)).rejects.toThrow(/read/i);
  expect(invoke).toHaveBeenCalledTimes(1);
  vi.mocked(invoke).mockResolvedValueOnce({apiKey:"old",verifiedModel:null});
  expect((await restoreSavedProvider(id,cfg)).apiKey).toBe("old");
  await saveProvider(id,cfg);
  expect(invoke).toHaveBeenLastCalledWith("save_vision_credential",expect.objectContaining({
    credential: { apiKey:"",verifiedModel:null },
  }));
});

describe("credential replacement recovery", () => {
  const active = "cym-reference-active-provider";
  const id = "openai", slot = active + "." + id;
  const previous = { endpoint: "https://old.test/v1", model: "before" };
  const replacement = { endpoint: "https://new.test/v1", model: "after", apiKey: "new-secret" };

  beforeEach(() => {
    localStorage.clear();
    vi.mocked(invoke).mockReset();
    localStorage.setItem(active, "google");
    localStorage.setItem(slot, JSON.stringify(previous));
    editProvider(id, { ...previous, apiKey: "old-secret" });
  });

  function failStorage(key: string) {
    const original = Storage.prototype.setItem;
    return vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, k, value) {
      if (k === key) throw new Error("quota");
      original.call(this, k, value);
    });
  }

  it.each([
    [slot, previous.endpoint], [slot, replacement.endpoint], [active, replacement.endpoint],
  ])("does not touch credentials when persisting %s fails for %s", async (key, endpoint) => {
    const failure = failStorage(key);
    try {
      await expect(saveProvider(id, { ...replacement, endpoint })).rejects.toThrow(/persist/i);
      expect(invoke).not.toHaveBeenCalled();
      expect(localStorage.getItem(active)).toBe("google");
      expect(JSON.parse(localStorage.getItem(slot)!)).toEqual(previous);
      expect(loadProvider(id).apiKey).toBe("old-secret");
    } finally {
      failure.mockRestore();
    }
  });

  it("restores both preferences when the system credential write fails", async () => {
    vi.mocked(invoke).mockRejectedValueOnce(Error("locked"));
    await expect(saveProvider(id, replacement)).rejects.toThrow("locked");
    expect(vi.mocked(invoke)).toHaveBeenCalledTimes(1);
    expect(localStorage.getItem(active)).toBe("google");
    expect(JSON.parse(localStorage.getItem(slot)!)).toEqual(previous);
    expect(loadProvider(id).apiKey).toBe("old-secret");
  });

  it("keeps a new profile selectable and retries its registration before storing a key", async () => {
    const failure = failStorage("cym-reference-provider-profiles");
    const custom = createCustomProvider("draft");
    try {
      updateCustomProvider(custom, "renamed");
      expect(availableVisionProviders().find(p => p.id === custom)?.name).toBe("renamed");
      await expect(saveProvider(custom, replacement)).rejects.toThrow(/persist/i);
      expect(invoke).not.toHaveBeenCalled();
    } finally {
      failure.mockRestore();
    }
    await saveProvider(custom, replacement);
    vi.resetModules();
    const restored = await import("./visionProviders");
    expect(restored.loadProviderId()).toBe(custom);
    expect(restored.availableVisionProviders().find(p => p.id === custom)?.name).toBe("renamed");
    expect(JSON.stringify(localStorage)).not.toContain("secret");
  });

  it("retries a failed retirement after restart without deleting the replacement", async () => {
    vi.mocked(invoke).mockResolvedValueOnce(undefined).mockRejectedValueOnce(Error("locked"));
    await expect(saveProvider(id, replacement)).rejects.toThrow(/retry/i);
    expect(JSON.stringify(localStorage)).not.toContain("secret");
    vi.resetModules();
    const restored = await import("./visionProviders");
    expect(restored.loadProvider(id).endpoint).toBe(replacement.endpoint);
    vi.mocked(invoke).mockClear();
    await restored.saveProvider(id, replacement);
    expect(vi.mocked(invoke).mock.calls.map(([,args]) => args)).toEqual([
      expect.objectContaining({ endpoint: replacement.endpoint, credential: expect.objectContaining({apiKey:"new-secret"}) }),
      expect.objectContaining({ endpoint: previous.endpoint, credential: {apiKey:"",verifiedModel:null} }),
    ]);
    expect(localStorage.getItem(slot)).not.toContain(previous.endpoint);
    expect(JSON.stringify(localStorage)).not.toContain("secret");
  });

  it("never retires the newly selected endpoint when switching back after a failed cleanup", async () => {
    vi.mocked(invoke).mockResolvedValueOnce(undefined).mockRejectedValueOnce(Error("locked"));
    await expect(saveProvider(id, replacement)).rejects.toThrow(/retry/i);
    vi.mocked(invoke).mockClear();
    await saveProvider(id, { ...previous, endpoint: previous.endpoint + "/", apiKey: "old-secret" });
    expect(vi.mocked(invoke).mock.calls.map(([, args]) => args)).toEqual([
      expect.objectContaining({ endpoint: previous.endpoint + "/", credential: expect.objectContaining({ apiKey: "old-secret" }) }),
      expect.objectContaining({ endpoint: replacement.endpoint, credential: { apiKey: "", verifiedModel: null } }),
    ]);
    expect(JSON.stringify(localStorage)).not.toContain("secret");
  });

  it.each(["registry", "endpoint"])("keeps a failed %s removal visible for retry", async target => {
    const custom = createCustomProvider("retry removal");
    await saveProvider(custom, replacement);
    const failure = target === "registry" ? failStorage("cym-reference-provider-profiles")
      : vi.spyOn(Storage.prototype, "removeItem").mockImplementationOnce(() => { throw Error("locked"); });
    try {
      await expect(removeProviderCredential(custom, replacement)).rejects.toThrow(/retry/i);
      expect(availableVisionProviders().some(item => item.id === custom)).toBe(true);
      expect(JSON.stringify(localStorage)).not.toContain("new-secret");
    } finally {
      failure.mockRestore();
    }
    await removeProviderCredential(custom, replacement);
    expect(availableVisionProviders().some(item => item.id === custom)).toBe(false);
    expect(localStorage.getItem(active + "." + custom)).toBeNull();
    expect(loadProvider(custom).apiKey).toBe("");
  });

  it("removes pending credentials along with a custom profile", async () => {
    const custom = createCustomProvider();
    localStorage.setItem(active + "." + custom, JSON.stringify(previous));
    vi.mocked(invoke).mockResolvedValueOnce(undefined).mockRejectedValueOnce(Error("locked"));
    await expect(saveProvider(custom, replacement)).rejects.toThrow(/retry/i);
    vi.mocked(invoke).mockClear();
    await removeProviderCredential(custom, replacement);
    expect(vi.mocked(invoke).mock.calls.map(([, args]) => args)).toEqual([
      expect.objectContaining({ endpoint: replacement.endpoint, credential: { apiKey: "", verifiedModel: null } }),
      expect.objectContaining({ endpoint: previous.endpoint, credential: { apiKey: "", verifiedModel: null } }),
    ]);
    expect(availableVisionProviders().some(item => item.id === custom)).toBe(false);
  });
});
