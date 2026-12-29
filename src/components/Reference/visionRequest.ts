import { invoke } from "@tauri-apps/api/core";
import { forgetStoppedProbe, type VisionConfig } from "./vision";

// One action can span several IPC calls. Never share an ID across dialogs or retries.
export class VisionRequest {
  private active?: string;

  get running() { return this.active !== undefined; }

  start(config: VisionConfig): VisionConfig {
    this.stop();
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    this.active = Array.from(bytes, (v) => v.toString(16).padStart(2, "0")).join("");
    return { ...config, requestId: this.active };
  }

  finish(config: VisionConfig) {
    if (this.active === config.requestId) this.active = undefined;
  }

  stop() {
    const requestId = this.active;
    if (!requestId) return;
    this.active = undefined;
    forgetStoppedProbe(requestId);
    void invoke("cancel_reference_vision", { requestId }).catch(() => undefined);
  }
}
