/** Keep the tenth visible while preserving hundredths from fine adjustment. */
export function formatBrushRadius(mm: number) {
  return mm.toFixed(2).replace(/0$/, "");
}
