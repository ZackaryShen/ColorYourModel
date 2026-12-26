import type { ReactNode } from "react";

// The rail, header and inspectors share a 24-unit, single-colour stroke grid.
const shapes = {
  plus: <path d="M5 12h14M12 5v14" />,
  reverse: <path d="M4 8h16l-4-4M20 16H4l4 4" />,
  reference: <><rect x="3" y="6.5" width="15" height="14" rx="2.5"/><path d="M7 3.5h11a3 3 0 0 1 3 3V17M3 17l5-5 4 4 2.5-2.5L18 17"/><circle cx="13.5" cy="10.5" r="1"/></>,
  compare: <><rect x="2.5" y="4" width="19" height="16" rx="3"/><path d="M12 4v16m-8-4 4-4 3.5 3.5M16.5 8v.1"/></>,
  geometry: <><path d="m3 7 9-4 9 4-9 4zM3 7v10l9 4 9-4V7M12 11v10M3 12l9 4 9-4"/><path d="m7.5 5 9 4v5" strokeDasharray="2 3"/></>,
  zoomIn: <><circle cx="10.5" cy="10.5" r="7.1"/><path d="m16 16 5 5M7.5 10.5h6m-3-3v6"/></>,
  zoomOut: <><circle cx="10.5" cy="10.5" r="7.1"/><path d="m16 16 5 5M7.5 10.5h6"/></>,
  duplicate: <><rect x="8" y="8" width="13" height="13" rx="2.5"/><path d="M5 16H4.5C3.7 16 3 15.3 3 14.5V5.4A2.4 2.4 0 0 1 5.4 3h9.1C15.3 3 16 3.7 16 4.5V5M11.5 14.5h6m-3-3v6"/></>,
  view: <><path d="M7 12V7a1.5 1.5 0 0 1 3 0v4-6a1.5 1.5 0 0 1 3 0v6-5a1.5 1.5 0 0 1 3 0v6-3a1.5 1.5 0 0 1 3 0v5c0 4-2 7-6 7h-1c-2 0-3.5-1-5-3l-4-5a1.5 1.5 0 0 1 2.3-1.9L7 13Z"/></>,
  fill: <><path d="m4 12 8-8 8 8-8 8zM8 3l5 5M5 12h14"/><path d="M20 16s-2 2.4-2 3.6a2 2 0 0 0 4 0c0-1.2-2-3.6-2-3.6Z"/></>,
  brush: <><path d="m10 14 8.3-10a1.7 1.7 0 0 1 2.5 2.3l-9.6 9.2"/><path d="M11.4 15.2C8.7 12.4 5 14.4 5 17c0 1.3-.6 2.5-2 3 4.2 1.1 8.8.3 9.2-2.8.1-.8-.2-1.5-.8-2Z"/></>,
  spray: <><path d="M4 12c0-2 2-2 2-4h5c0 2 2 2 2 4v8H4zM4 13h9M7 8V4h4v2"/><g fill="currentColor" stroke="none"><circle cx="15" cy="5" r="1"/><circle cx="19" cy="3" r="1.1"/><circle cx="20" cy="8" r="1.2"/></g></>,
  smart: <><path d="m13.3 6.7 3.4-3.4a2.8 2.8 0 0 1 4 4l-3.4 3.4zm0 0-7.1 2.7L3 21l11.6-3.2 2.7-7.1M3 21l5.9-5.9"/><circle cx="10" cy="14" r="1.65"/><path d="M3.5 7V3.5H7"/></>,
  search: <><circle cx="10.5" cy="10.5" r="6.7"/><path d="m16 16 5 5"/></>,
  rail: <><rect x="3" y="4" width="18" height="16" rx="3"/><path d="M9 4v16M6 8h.1M6 12h.1M6 16h.1"/></>,
  pin: <path d="m15 3 6 6-3 1-5 5-.7 4.7-8-8L9 11l5-5zM8 16l-5 5"/>,
  picker: <><path d="m4 17 9-9 3 3-9 9H4zM12 6l6 6m-3-5 3-3a1.5 1.5 0 0 1 2 2l-3 3"/></>,
  eraser: <><path d="m3.5 14.5 10-10a2 2 0 0 1 2.8 0l4.2 4.2a2 2 0 0 1 0 2.8l-9 9h-4l-4-4a1.5 1.5 0 0 1 0-2zM8 10l7 7M11 20.5h10"/></>,
  segment: <><path d="m3 9 7-5 6 3-5 5-1 4-7-3zM3 9l6 2M13 14l6-7 2 2-6 7-3 1zM4 17l6 3 9-4"/></>,
  lasso: <><path d="M7 16c-2-1.4-3-3.3-2.7-5.5C4.8 6.5 9.4 4 14 4.7c4.3.7 7.3 3.9 6.7 7.1-.6 3.8-5.5 6.4-10.3 5.5"/><circle cx="8.9" cy="16.2" r="2.2"/><path d="M9 18.4c.6 2.6 3.7 3.4 5.2 1.4"/></>,
  seed: <><path d="M4 21c.4-7.8 5-14 14-16M6 15C4 8 9 3 21 3c-.4 10-5.6 15.8-13.5 13.8"/></>,
  projection: <><rect x="3" y="4" width="18" height="16" rx="3"/><circle cx="15.5" cy="9" r="1.4"/><path d="m4 17 4.7-5 4.4 4.3 2.5-2.5 5 4.4"/></>,
  check: <path d="m4 12 5 5L20 6" strokeWidth="2.6" />,
  close: <path d="m6 6 12 12m0-12L6 18" />,
  motion: <><path d="M3 17c5 0 5-11 10-11s4 9 8 9"/><circle cx="3" cy="17" r="1.3" fill="currentColor" stroke="none"/><path d="m18 17 3-2-2-3"/></>,
  guide: <><path d="M3 5.5c3.2-1 6.1-.5 9 1.3 2.9-1.8 5.8-2.3 9-1.3v13c-3.2-1-6.1-.5-9 1.3-2.9-1.8-5.8-2.3-9-1.3zM12 7v12"/></>,
  replay: <><path d="M5 9a7.5 7.5 0 1 1-.4 6M5 4v5h5"/><path d="m10 9 5 3-5 3z" fill="currentColor" stroke="none"/></>,
  settings: <><path d="m10 3 4 0 .5 2.2 2 .9 2-.8 2 3.4-1.7 1.6.2 2.2 1.7 1.6-2 3.4-2.3-.7-1.8 1.1-.6 2.2h-4l-.6-2.2-1.9-1-2.2.6-2-3.4L5 12.6v-2.2L3.3 8.8l2-3.4 2.2.7 1.9-1z"/><circle cx="12" cy="11.7" r="3"/></>,
  status: <><circle cx="12" cy="12" r="9"/><path d="m8 12 2.8 3L16 9"/></>,
  log: <><rect x="3" y="4" width="18" height="16" rx="2"/><path d="m6 9 3 3-3 3m6 0h5"/></>,
  sun: <><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.4 1.4m11.2 11.2L19 19M5 19l1.4-1.4M17.6 6.4 19 5"/></>,
  moon: <path d="M20.5 14A8.8 8.8 0 0 1 10 3a9 9 0 1 0 10.5 11Z"/>,
  language: <><circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="3.5" ry="9"/><path d="M3 12h18"/></>,
  regions: <><path d="m3 8 9-5 9 5-9 5zM3 12l9 5 9-5M3 16l9 5 9-5"/></>,
  history: <><path d="M3 11a9 9 0 1 1 2.6 7M3 5v6h6M12 7v5l3 2"/></>,
  undo: <path d="m9 5-6 5 6 5M4 10h10a6 6 0 0 1 6 6v2"/>,
  redo: <path d="m15 5 6 5-6 5m5-5H10a6 6 0 0 0-6 6v2"/>,
  export: <path d="M12 15V3m-4 4 4-4 4 4M4 14v5a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5"/>,
  feedback: <path d="M4 4h16v12H9l-5 4z"/>,
  importMesh: <><path d="m2.5 8 8-4 8 4v8l-8 4-8-4ZM2.5 8l8 4 8-4M10.5 12v8" /><path d="M19 2v5m-2-2 2 2 2-2" /></>,
  swatches: <><rect x="3" y="4" width="6" height="16" rx="2"/><path d="M9 10l4-6 5 3-8 12m4-6h7v7H7M4 9h4M4 13h4"/><circle cx="6" cy="17" r=".65"/></>,
  sliders: <><path d="M3 7h6m5 0h7M3 17h11m5 0h2"/><circle cx="11.5" cy="7" r="2.5"/><circle cx="16.5" cy="17" r="2.5"/></>,
  chevron: <path d="m9 5 7 7-7 7"/>,
  reset: <path d="M4 10a8 8 0 1 1 1.4 7M4 4v6h6"/>,
  eye: <><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></>,
  eyeOff: <><path d="M3 3l18 18M9 5.5a9 9 0 0 1 3-.5c6.4 0 10 7 10 7a18 18 0 0 1-3 4M15 18.5a9 9 0 0 1-3 .5c-6.4 0-10-7-10-7a20 20 0 0 1 4-4.5M10 10a3 3 0 0 0 4 4"/></>,
  display: <><path d="m3.5 7 8.5-4 8.5 4v10l-8.5 4-8.5-4ZM3.5 7l8.5 4 8.5-4M12 11v10"/></>,
  fit: <path d="M3 9V4h5M16 4h5v5m0 6v5h-5M8 20H3v-5"/>,
  split: <path d="M3 5h8l-3 7 2 7H3zM15 5h6v14h-7l-2-7z"/>,
  recut: <path d="M3 4h18v16H3zM3 14l8-6 10 6M11 8V4m0 4 2 12"/>,
  isolate: <path d="M3 8V4h5m8 0h5v4m0 8v4h-5m-8 0H3v-4M8 12l4-4 4 4-4 4z"/>,
  rename: <path d="m5 15 10-10 4 4L9 19l-5 1zM13 7l4 4"/>,
  warning: <path d="m12 3 10 17H2zM12 9v4m0 3v.2"/>,
  download: <path d="M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5"/>,
  error: <path d="M5.7 5.7a9 9 0 1 1 0 12.6 9 9 0 0 1 0-12.6zM9 9l6 6m0-6-6 6"/>,
} satisfies Record<string, ReactNode>;

export type WorkspaceIconName = keyof typeof shapes;

export function WorkspaceIcon({ name, size = 16, className }: {
  name: WorkspaceIconName;
  size?: number;
  className?: string;
}) {
  return (
    <svg className={className} width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round"
      aria-hidden="true" focusable="false" style={{ flexShrink: 0 }}>
      {shapes[name]}
    </svg>
  );
}
