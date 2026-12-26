import { useId, useLayoutEffect, useRef, useState, type KeyboardEventHandler, type ReactNode } from "react";
import { WorkspaceIcon, type WorkspaceIconName } from "../WorkspaceIcon";
import "./studio.css";

type Action = { name: WorkspaceIconName; label: string; run: () => void; disabled?: boolean };

export function StudioButton({ name, label, run, disabled }: Action) {
  return (
    <button
      type="button"
      className="studio-icon"
      aria-label={label}
      title={label}
      onClick={run}
      disabled={disabled}
    >
      <WorkspaceIcon name={name} size={17} />
    </button>
  );
}

/** A child dialog must own Escape, focus and pointer input until it closes. */
export function StudioSheet({
  title,
  zh,
  close,
  children,
  id,
  className = "",
  onKeyDown,
}: {
  title: string;
  zh: boolean;
  close: () => void;
  children: ReactNode;
  id?: string;
  className?: string;
  onKeyDown?: KeyboardEventHandler<HTMLDialogElement>;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const heading = useId();
  useLayoutEffect(() => {
    const node = ref.current!;
    const previous = document.activeElement;
    if (!node.open) node.showModal();
    return () => {
      if (node.open) node.close();
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus({ preventScroll: true });
    };
  }, []);
  return (
    <dialog
      ref={ref}
      id={id}
      className={"studio-sheet " + className}
      aria-labelledby={heading}
      aria-modal="true"
      onKeyDown={(event) => {
        event.stopPropagation();
        onKeyDown?.(event);
      }}
      onKeyUp={(event) => event.stopPropagation()}
      onCancel={(event) => {
        event.preventDefault();
        event.stopPropagation();
        close();
      }}
    >
      <div className="studio-sheet-head">
        <h3 id={heading} title={title}>
          {title}
        </h3>
        <StudioButton name="close" label={zh ? "关闭浮窗" : "Close panel"} run={close} />
      </div>
      {children}
    </dialog>
  );
}

export function StudioSteps({ labels, stage }: { labels: string[]; stage: number }) {
  return (
    <ol className="studio-steps">
      {labels.map((text, i) => (
        <li key={i} aria-current={stage === i ? "step" : undefined} data-complete={i < stage}>
          <b>{i < stage ? <WorkspaceIcon name="check" size={12} /> : i + 1}</b>
          {text}
        </li>
      ))}
    </ol>
  );
}

export function StudioImpact({ copy, zh, children }: { copy: boolean; zh: boolean; children?: ReactNode }) {
  return (
    <div className="studio-impact" data-copy={copy}>
      <WorkspaceIcon name={copy ? "duplicate" : "regions"} size={17} />
      <span>
        {copy
          ? zh
            ? "另建改形副本，保留当前盘"
            : "Open an edited copy and keep this plate"
          : zh
            ? "只更新当前盘的分区"
            : "Update regions on this plate only"}
      </span>
      {children}
    </div>
  );
}

type Pixels = { pixels: Uint8Array<ArrayBuffer>; width: number; height: number };

function PixelView({ image }: { image: Pixels }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useLayoutEffect(() => {
    const { pixels, width, height } = image;
    const src = new Uint8ClampedArray(pixels.buffer, pixels.byteOffset, pixels.byteLength);
    ref.current!.getContext("2d")!.putImageData(new ImageData(src, width, height), 0, 0);
  }, [image]);
  return <canvas ref={ref} width={image.width} height={image.height} />;
}

/** Reuse the preview already decoded by the importer. Never reload the original. */
export function StudioZoom({
  title,
  image,
  zh,
  close,
}: {
  title: string;
  image: string | Pixels;
  zh: boolean;
  close: () => void;
}) {
  const [zoom, setZoom] = useState(1);
  const frame = useRef<HTMLDivElement>(null);
  const last = useRef(1);
  const pan = useRef<{ x: number; y: number } | null>(null);
  const increase = () => setZoom((z) => Math.min(z + 0.5, 4));
  const decrease = () => setZoom((z) => Math.max(z - 0.5, 1));
  useLayoutEffect(() => {
    const box = frame.current!;
    const ratio = zoom / last.current;
    box.scrollLeft = (box.scrollLeft + box.clientWidth / 2) * ratio - box.clientWidth / 2;
    box.scrollTop = (box.scrollTop + box.clientHeight / 2) * ratio - box.clientHeight / 2;
    last.current = zoom;
  }, [zoom]);
  return (
    <StudioSheet
      title={title}
      close={close}
      zh={zh}
      className="studio-zoom"
      onKeyDown={(event) => {
        if (event.metaKey || event.altKey || event.ctrlKey || event.nativeEvent.isComposing) return;
        if (event.key === "+" || event.key === "=") increase();
        else if (event.key === "-") decrease();
        else if (event.key === "0") setZoom(1);
        else return;
        event.preventDefault();
      }}
    >
      <div
        ref={frame}
        tabIndex={0}
        className="studio-zoom-frame"
        data-zoomed={zoom > 1}
        aria-label={zh ? "双击缩放，放大后拖动查看" : "Double-click to zoom, then drag to pan"}
        onDoubleClick={() => setZoom(zoom === 1 ? 2 : 1)}
        onPointerDown={(event) => {
          if (zoom === 1 || event.button !== 0 || !event.isPrimary) return;
          const box = event.currentTarget;
          box.setPointerCapture(event.pointerId);
          pan.current = { x: box.scrollLeft + event.clientX, y: box.scrollTop + event.clientY };
        }}
        onPointerMove={(event) => {
          if (!pan.current || !event.currentTarget.hasPointerCapture(event.pointerId)) return;
          event.currentTarget.scrollLeft = pan.current.x - event.clientX;
          event.currentTarget.scrollTop = pan.current.y - event.clientY;
        }}
        onLostPointerCapture={() => {
          pan.current = null;
        }}
      >
        <div style={{ width: zoom * 100 + "%", height: zoom * 100 + "%" }}>
          {typeof image === "string" ? (
            <img src={image} alt={title} draggable={false} />
          ) : (
            <PixelView image={image} />
          )}
        </div>
      </div>
      <div className="studio-zoom-tools">
        <StudioButton name="zoomOut" label={zh ? "缩小" : "Zoom out"} disabled={zoom === 1} run={decrease} />
        <output>{zoom * 100}%</output>
        <StudioButton name="zoomIn" label={zh ? "放大" : "Zoom in"} disabled={zoom === 4} run={increase} />
        <StudioButton name="fit" label={zh ? "适应窗口" : "Fit to window"} run={() => setZoom(1)} />
      </div>
    </StudioSheet>
  );
}
