import { useRef, useState } from "react";
import { inside, type Point } from "./referenceGeometry";
import type { Candidate, Side } from "./referencePlacement";
export const sideColor = (side: Side) =>
  side === "left" ? "#f9a442" : "#36c3cd";
export function ContourEditor({
  image,
  items,
  active,
  onActive,
  onPlace,
  onChange,
  disabled,
  lang,
  edgePick,
  picking,
}: {
  image: string;
  items: Candidate[];
  active: Side;
  onActive: (s: Side) => void;
  onPlace: (p: Point) => void;
  onChange: (side: Side, points: Point[], delta: Point) => void;
  disabled: boolean;
  lang: string;
  edgePick: boolean;
  picking?: boolean;
}) {
  const svg = useRef<SVGSVGElement>(null);
  const drag = useRef<{
    side: Side;
    at: Point;
    original: Point[];
    index: number;
  } | null>(null);
  const [draft, setDraft] = useState<Point[] | null>(null);
  function coords(e: React.PointerEvent<SVGElement>): Point {
    const box = svg.current!.getBoundingClientRect();
    return [
      Math.max(0, Math.min(1, (e.clientX - box.left) / box.width)),
      Math.max(0, Math.min(1, (e.clientY - box.top) / box.height)),
    ];
  }
  function update(p: Point) {
    const d = drag.current!;
    const dx = p[0] - d.at[0],
      dy = p[1] - d.at[1];
    return d.original.map(
      ([x, y], i): Point =>
        i === d.index || d.index < 0 ? [x + dx, y + dy] : [x, y],
    );
  }
  return (
    <svg
      viewBox="0 0 1000 1000"
      ref={svg}
      preserveAspectRatio="none"
      className={picking ? "reference-overlay is-picking" : "reference-overlay"}
      role="img"
      aria-label={
        lang === "zh" ? "眼圈位置与边界编辑" : "Eye patch contour editor"
      }
      onPointerDown={(e) => {
        if (disabled || e.button !== 0) return;
        const at = coords(e);
        const chosen = items.find((c) => c.source.side === active);
        if (chosen && chosen.accepted && (!chosen.contour.length || edgePick)) {
          onPlace(at);
          return;
        }
        const el = e.target as SVGElement;
        const side =
          el.dataset.side ??
          items.find((c) => c.accepted && inside(at, c.contour))?.source.side;
        const region = items.find((c) => c.source.side === side && c.accepted);
        if (!region) return;
        onActive(region.source.side);
        e.currentTarget.setPointerCapture(e.pointerId);
        drag.current = {
          side: region.source.side,
          at,
          original: region.contour,
          index: el.dataset.index === undefined ? -1 : Number(el.dataset.index),
        };
      }}
      onPointerMove={(e) => {
        if (drag.current) setDraft(update(coords(e)));
      }}
      onPointerUp={(e) => {
        const d = drag.current;
        if (!d) return;
        const p = coords(e);
        onChange(
          d.side,
          update(p),
          d.index < 0 ? [p[0] - d.at[0], p[1] - d.at[1]] : [0, 0],
        );
        drag.current = null;
        setDraft(null);
      }}
      onPointerCancel={() => {
        drag.current = null;
        setDraft(null);
      }}
    >
      <image href={image} width="1000" height="1000" preserveAspectRatio="none" />
      {items
        .filter((c) => c.accepted)
        .map((c) => {
          const side = c.source.side,
            points = drag.current?.side === side && draft ? draft : c.contour;
          return (
            <g key={side}>
              {c.target && !points.length && (
                <circle
                  cx={c.target[0] * 1000}
                  cy={c.target[1] * 1000}
                  r="6"
                  fill={sideColor(side)}
                />
              )}
              <polygon
                points={points
                  .map(([x, y]) => [x * 1000, y * 1000].join(","))
                  .join(" ")}
                data-side={side}
                fill={sideColor(side)}
                fillOpacity=".22"
                stroke={sideColor(side)}
                strokeWidth="3"
                style={{ cursor: "move" }}
              />
              {c.inner.length > 0 && (
                <polygon
                  points={c.inner
                    .map(([x, y]) => [x * 1000, y * 1000].join(","))
                    .join(" ")}
                  fill="none"
                  stroke="white"
                  strokeDasharray="5 3"
                  strokeWidth="2"
                  pointerEvents="none"
                />
              )}
              {side === active &&
                points.map(([x, y], i) => (
                  <circle
                    key={i}
                    data-side={side}
                    data-index={i}
                    cx={x * 1000}
                    cy={y * 1000}
                    r={4.8}
                    stroke={sideColor(side)}
                    strokeWidth={2}
                    fill="#fff"
                    style={{ cursor: "crosshair" }}
                  />
                ))}
            </g>
          );
        })}
    </svg>
  );
}
