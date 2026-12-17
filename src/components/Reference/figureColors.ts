import type { FigurePart } from "./figure";
import catalog from "./figureCatalog.json";

// Preview legend only. Source paint stays untouched.
export const figureColors = Object.fromEntries(
  Object.entries(catalog).map(([key, part]) => [key, part.color]),
) as Record<FigurePart, string>;
