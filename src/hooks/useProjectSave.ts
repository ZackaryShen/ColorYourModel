import { save } from "@tauri-apps/plugin-dialog";
import { useT } from "../i18n";
import { useAppStore } from "../store/appStore";
import { useTauriCommand } from "./useTauriCommand";
import { queueHistoryAction } from "./useHistory";
import { log } from "../utils/logger";
import { captureTabOwnership, isCurrentTabOwnership } from "../utils/tabCommand";

/** Save 3MF engineering state, retaining the imported project's presets.
 * The first save of an imported model chooses a project destination.
 */
let savingProject = false;

function canSave(state: ReturnType<typeof useAppStore.getState>): boolean {
  return state.meshData !== null && !state.isLoading && !state.importBusy &&
    !state.pendingImportPath && state.pendingCloseTabId == null;
}

export function useProjectSave() {
  const t = useT();
  const { export3mf } = useTauriCommand();
  const setStatusMessage = useAppStore((s) => s.setStatusMessage);
  const setProjectPath = useAppStore((s) => s.setProjectPath);

  const write = async (saveAs: boolean) => {
    const state = useAppStore.getState();
    if (!canSave(state) || state.saveBusy || savingProject) return;
    const owner = captureTabOwnership();
    savingProject = true;
    let path = state.projectPath;
    try {
      // Earlier paint and undo commands need to finish before saveBusy blocks edits.
      await queueHistoryAction(async () => {
        const current = useAppStore.getState();
        if (!isCurrentTabOwnership(owner) || !canSave(current) || current.saveBusy) return;
        useAppStore.setState({ saveBusy: true });
        path = current.projectPath;
        try {
          if (saveAs || !path) {
            const target = await save({
              filters: [{ name: "3MF Project", extensions: ["3mf"] }],
              defaultPath: path ?? current.importSourcePath?.replace(/\.3mf$/i, ".cym.3mf") ?? "project.3mf",
            });
            if (!target) return;
            path = target;
          }
          const confirmed = useAppStore.getState();
          if (!isCurrentTabOwnership(owner) || !canSave(confirmed) ||
              confirmed.meshData !== current.meshData) return;
          setStatusMessage(t("status.projectSaving"));
          const result = await export3mf(path, undefined, true);
          if (!isCurrentTabOwnership(owner)) return;
          const actualPath = result.startsWith("Exported to ") ? result.slice(12) : path;
          setProjectPath(actualPath);
          setStatusMessage(`${t("status.projectSaved")}: ${actualPath}`);
        } finally {
          useAppStore.setState({ saveBusy: false });
        }
      });
    } catch (e) {
      log.error("projectSave", "save failed", { path, error: String(e) });
      if (isCurrentTabOwnership(owner)) setStatusMessage(`${t("toolbar.saveProjectFailed")}: ${e}`);
    } finally {
      savingProject = false;
    }
  };

  return {
    saveProject: () => write(false),
    saveProjectAs: () => write(true),
  };
}
