import { useId } from "react";
import type { GuideStep } from "./guideCopy";

// The same two surfaces make each change visible without loading another 3D scene.
export function GuidePreview({ step }: { step: GuideStep }) {
  const clip = useId();
  return (
    <svg className="guide-preview" viewBox="0 0 112 94" fill="none" aria-hidden="true" focusable="false">
      <defs>
        <clipPath id={clip}><path d="M18 33 53 45v34L18 66Z" /></clipPath>
      </defs>
      <ellipse cx="55" cy="82" rx="39" ry="5" className="guide-shadow" />
      <g strokeLinejoin="round" strokeWidth="1.3">
        <path className="guide-top" d="m18 33 37-17 38 12-40 17Z" />
        <path className="guide-side" d="m53 45 40-17v35L53 80Z" />
        <path className="guide-front" d="m18 33 35 12v35L18 67Z" />
      </g>
      {step === "partition" && <g className="guide-seams" strokeLinecap="round" strokeWidth="1.6">
        <path pathLength="100" d="m36 25 12 12 24 1v34M36 39l-4 14 8 22" />
      </g>}
      {step === "smart" && <g clipPath={`url(#${clip})`}>
        <path className="guide-stroke" pathLength="100" d="m14 59 41-10-30 15 33-4"
          fill="none" strokeWidth="7" strokeLinecap="round" strokeLinejoin="round"/>
      </g>}
      {step === "fill" && <>
        <path className="guide-filled" d="m18 33 35 12v35L18 67Z" />
        <circle className="guide-click" cx="35" cy="56" r="8" strokeWidth="1.5" />
      </>}
      {step === "projection" && <g className="guide-decal">
        <path d="m24 42 23 8v19l-23-8Z" className="guide-decal-base"/>
        <path d="m25 58 6-7 5 7 3-3 7 10-21-7Z" className="guide-decal-ink"/>
        <circle cx="40" cy="53" r="2.2" className="guide-decal-ink"/>
      </g>}
    </svg>
  );
}
