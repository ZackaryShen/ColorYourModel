import { MAX_REFERENCE_IMAGES, referenceViews, type ReferenceView } from "./vision";

export type ReferenceImage = {
  id: number;
  url: string;
  pixels: ImageData;
  name: string;
  view: ReferenceView;
};

async function loadReference(file: File): Promise<Omit<ReferenceImage, "id" | "view">> {
  if (
    !["image/png", "image/jpeg", "image/webp"].includes(file.type) ||
    file.size > 25 * 1024 * 1024
  ) throw Error("PNG, JPEG or WebP ≤ 25 MB");
  const url = URL.createObjectURL(file);
  try {
    const img = new Image();
    img.src = url;
    await img.decode();
    const scale = Math.min(1, 960 / Math.max(img.naturalWidth, img.naturalHeight));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(img.naturalWidth * scale));
    canvas.height = Math.max(1, Math.round(img.naturalHeight * scale));
    const ctx = canvas.getContext("2d")!;
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height);
    // Keep the source alpha for local edge tracing. The provider receives a white-backed JPEG.
    ctx.globalCompositeOperation = "destination-over";
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    return {
      url: canvas.toDataURL("image/jpeg", 0.9),
      pixels,
      name: file.name,
    };
  } finally {
    URL.revokeObjectURL(url);
  }
}

function viewFromFilename(name: string): ReferenceView {
  const stem = name.replace(/\.[^.]+$/, "");
  if (/斜侧|(?:^|[\s_-])(?:oblique|quarter)(?:$|[\s_-])/i.test(stem)) return "oblique";
  if (/正面|(?:^|[\s_-])front(?:al)?(?:$|[\s_-])/i.test(stem)) return "front";
  if (/侧面|(?:^|[\s_-])side(?:$|[\s_-])/i.test(stem)) return "side";
  if (/背面|(?:^|[\s_-])(?:back|rear)(?:$|[\s_-])/i.test(stem)) return "back";
  return "unknown";
}

export async function loadReferenceImages(files: File[], firstId: number) {
  return Promise.allSettled(files.map(async (file, index): Promise<ReferenceImage> => ({
    ...(await loadReference(file)),
    id: firstId + index,
    view: viewFromFilename(file.name),
  })));
}

const viewLabels: Record<ReferenceView, [string, string]> = {
  unknown: ["未标注", "Unspecified"],
  front: ["正面", "Front"],
  oblique: ["斜侧", "Oblique"],
  side: ["侧面", "Side"],
  back: ["背面", "Back"],
};

export function ReferenceImages({ images, primary, disabled, zh, semantic, onAdd, onPrimary, onView, onRemove }: {
  images: ReferenceImage[];
  primary?: number;
  disabled: boolean;
  zh: boolean;
  semantic?: boolean;
  onAdd: (files: File[]) => void;
  onPrimary: (id: number) => void;
  onView: (id: number, view: ReferenceView) => void;
  onRemove: (id: number) => void;
}) {
  const l = (cn: string, en: string) => zh ? cn : en;
  const ordered = [...images].sort((a, b) => Number(b.id === primary) - Number(a.id === primary));
  return (
    <section className="reference-images" aria-label={l("参考图", "Reference images")}>
      <div className="reference-image-heading">
        <strong>{l("参考图", "Reference images")}</strong>
        <small>{images.length} / {MAX_REFERENCE_IMAGES}</small>
      </div>
      <label className="reference-upload cym-btn">
        {l("＋ 添加参考图", "+ Add reference images")}
        <input
          type="file"
          multiple
          accept="image/png,image/jpeg,image/webp"
          aria-label={l("添加参考图", "Add reference images")}
          disabled={disabled || images.length >= MAX_REFERENCE_IMAGES}
          onChange={(event) => {
            const files = Array.from(event.currentTarget.files ?? []);
            event.currentTarget.value = "";
            onAdd(files);
          }}
        />
      </label>
      {images.length > 0 && <small>
        {semantic
          ? l("选一张能看清目标部位的主图，其余视角可补充证据。", "Use a primary image that clearly shows the target parts. Extra views can help.")
          : l("主图用于描边和本地提取，其余视角辅助 AI 判断。", "Trace from the primary image. Extra views help vision AI interpret it.")}
      </small>}
      <ul className="reference-image-list" tabIndex={images.length > 1 ? 0 : undefined}
        aria-label={l("参考图列表", "Reference image list")}>
        {ordered.map((image) => (
          <li key={image.id} className={primary === image.id ? "is-primary" : undefined}>
            <img src={image.url} alt={image.name} />
            <div className="reference-image-details">
              <span title={image.name}>{image.name}</span>
              <div>
                <select
                  aria-label={l(image.name + "的视角", "View for " + image.name)}
                  value={image.view}
                  disabled={disabled}
                  onChange={(event) => onView(image.id, event.target.value as ReferenceView)}
                >
                  {referenceViews.map((view) => <option key={view} value={view}>{viewLabels[view][zh ? 0 : 1]}</option>)}
                </select>
                <button type="button" className="cym-btn"
                  aria-pressed={primary === image.id} disabled={disabled || primary === image.id}
                  onClick={() => onPrimary(image.id)}
                >{primary === image.id ? l("主图", "Primary") : l("设为主图", "Set primary")}</button>
              </div>
            </div>
            <button type="button" className="cym-btn reference-remove"
              aria-label={l("移除 " + image.name, "Remove " + image.name)}
              disabled={disabled} onClick={() => onRemove(image.id)}
            >×</button>
          </li>
        ))}
      </ul>
    </section>
  );
}
