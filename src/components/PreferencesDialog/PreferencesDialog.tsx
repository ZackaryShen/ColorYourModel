import { useId, useLayoutEffect, useRef } from "react";
import { WorkspaceIcon } from "../WorkspaceIcon";
import { useAppStore, type MotionLevel } from "../../store/appStore";
import { useT } from "../../i18n";
import { EXPERIMENTAL_FEATURES } from "../../experimentalFeatures";
import "./preferences.css";

const levels: MotionLevel[] = ["full", "reduced", "off"];

export function PreferencesDialog({ onClose, onReplayGuide }: { onClose: () => void; onReplayGuide?: () => void }) {
  const t = useT();
  const motion = useAppStore(s => s.motionLevel);
  const guides = useAppStore(s => s.guideEnabled);
  const tips = useAppStore(s => s.tooltipsEnabled);
  const experimental = useAppStore(s => s.experimentalFeatures);
  const dialog = useRef<HTMLDialogElement>(null);
  const title = useId();
  const description = useId();

  useLayoutEffect(() => {
    const node = dialog.current!;
    const opener = document.activeElement;
    if (!node.open) {
      if (typeof node.showModal === "function") node.showModal();
      else node.open = true;
    }
    return () => {
      node.close?.();
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus({ preventScroll: true });
    };
  }, []);

  return <dialog className="workspace-preferences" ref={dialog} aria-modal="true" aria-labelledby={title}
    onCancel={event => { event.preventDefault(); onClose(); }}
    onClick={event => {
      if (event.target !== event.currentTarget) return;
      const rect = event.currentTarget.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) onClose();
    }}>
    <header className="workspace-preferences__header">
      <WorkspaceIcon name="settings" size={20} />
      <h2 id={title}>{t("prefs.title")}</h2>
      <button type="button" className="preferences-close" onClick={onClose} aria-label={t("prefs.close")}>
        <WorkspaceIcon name="close" size={15} />
      </button>
    </header>
    <div className="workspace-preferences__body">
      <fieldset className="motion-preference" aria-describedby={description}>
        <legend><WorkspaceIcon name="motion" />{t("prefs.motion")}</legend>
        <div className="motion-levels">
          {levels.map(level => <label key={level}>
            <input type="radio" name="workspace-motion" value={level} checked={motion === level}
              onChange={() => useAppStore.getState().setMotionLevel(level)} />
            <span>{t("prefs.motion." + level)}</span>
          </label>)}
        </div>
        <p id={description}>{t("prefs.motionHelp." + motion)}</p>
      </fieldset>
      <section className="workspace-preferences__guidance">
        <h3><WorkspaceIcon name="guide" />{t("prefs.guidance")}</h3>
        <label className="preference-toggle">
          <span>{t("prefs.workflows")}<small>{t("prefs.workflowsHint")}</small></span>
          <input type="checkbox" role="switch" checked={guides} onChange={e => useAppStore.getState().setGuideEnabled(e.currentTarget.checked)} />
        </label>
        <label className="preference-toggle">
          <span>{t("prefs.toolTips")}<small>{t("prefs.toolTipsHint")}</small></span>
          <input type="checkbox" role="switch" checked={tips} onChange={e => useAppStore.getState().setTooltipsEnabled(e.currentTarget.checked)} />
        </label>
        {onReplayGuide && <button type="button" className="preferences-replay" onClick={onReplayGuide}>
          <WorkspaceIcon name="replay" size={15} />{t("prefs.replay")}
        </button>}
      </section>
      <details className="workspace-preferences__advanced">
        <summary>{t("prefs.experimentalSection")}<WorkspaceIcon name="chevron" size={14} /></summary>
        <p>{t("prefs.experimentalHint")}</p>
        {EXPERIMENTAL_FEATURES.map(f => <label key={f.id} className="preference-toggle">
          <span>{t(f.labelKey)}<small>{t(f.hintKey)}</small></span>
          <input type="checkbox" checked={experimental[f.id]} onChange={e => useAppStore.getState().setExperimentalFeature(f.id, e.currentTarget.checked)} />
        </label>)}
      </details>
    </div>
    <footer><button type="button" onClick={onClose}>{t("prefs.done")}</button></footer>
  </dialog>;
}
