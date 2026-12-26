import { useLayoutEffect } from "react";
import { useAppStore } from "../store/appStore";

/** Apply before first paint. Portaled tooltips and native dialogs inherit the same policy. */
export function useWorkspaceMotion() {
  const level = useAppStore(s => s.motionLevel);
  useLayoutEffect(() => {
    const media = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    const sync = () => {
      document.documentElement.dataset.motion = level === "full" && media?.matches ? "reduced" : level;
    };
    sync();
    if (level !== "full") return;
    media?.addEventListener("change", sync);
    return () => media?.removeEventListener("change", sync);
  }, [level]);
}
