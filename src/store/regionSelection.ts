import { useAppStore } from "./appStore";

/** Canvas and inspector share one ordered selection. An explicit last toggle
 * deselects the anchor, unlike cancelling a merge while retaining its target. */
export function selectRegion(label: number | null, mode: "replace" | "row" | "additive") {
  const { mergePicked, selectedSegment, viewSelectedRegions } = useAppStore.getState();
  const current = mergePicked.length
    ? mergePicked
    : viewSelectedRegions.length
      ? viewSelectedRegions
      : selectedSegment === null
        ? []
        : [selectedSegment];
  let next: number[];
  if (label === null || (mode === "row" && current.length === 1 && current[0] === label)) next = [];
  else if (mode !== "additive") next = [label];
  else next = current.includes(label) ? current.filter((id) => id !== label) : [...current, label];
  if (
    !viewSelectedRegions.length &&
    (next[0] ?? null) === selectedSegment &&
    next.length === mergePicked.length &&
    next.every((id, i) => id === mergePicked[i])
  )
    return mergePicked;
  useAppStore.setState({ selectedSegment: next[0] ?? null, mergePicked: next, viewSelectedRegions: [] });
  return next;
}
