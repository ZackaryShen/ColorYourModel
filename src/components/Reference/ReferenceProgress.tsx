import { useEffect, useState } from "react";

export function ReferenceProgress({ label, startedAt, formatElapsed }: {
  label: string;
  startedAt?: number;
  formatElapsed?: (seconds: number) => string;
}) {
  const [now, setNow] = useState(() => performance.now());
  useEffect(() => {
    if (startedAt === undefined) return;
    const interval = window.setInterval(() => setNow(performance.now()), 250);
    return () => window.clearInterval(interval);
  }, [startedAt]);
  const elapsed = startedAt === undefined ? null : Math.max(0, Math.floor((now - startedAt) / 1000));
  return (
    <div className="reference-progress" role="status">
      <span>{label}</span>
      <progress aria-label={label} />
      {elapsed !== null && formatElapsed && <small>{formatElapsed(elapsed)}</small>}
    </div>
  );
}

// Let the busy indicator reach the screen before synchronous geometry work.
export function afterPaint(): Promise<void> {
  return new Promise((resolve) =>
    requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
  );
}
