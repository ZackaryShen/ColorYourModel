import { outlineQueries, type Query } from "./outlineQueries";

type Model = { vertices: ArrayLike<number>; faces: ArrayLike<number>; segmentLabels: ArrayLike<number> };
type Request = { query: Query; receive: (lines: Float32Array[]) => void };

// Start lazily. Only one outstanding worker job, so a sweep across the
// inspector cannot queue a long backlog of obsolete outlines.
export function outlineClient(model: Model) {
  let worker: Worker | undefined;
  let local: ReturnType<typeof outlineQueries> | undefined;
  let fallback = false;
  let busy = false;
  let serial = 0;
  const requests = new Map<number, Request>();
  function finish(id: number, lines: Float32Array[]) {
    requests.get(id)?.receive(lines);
    requests.delete(id);
    busy = false;
    pump();
  }
  function pump() {
    if (busy || !requests.size) return;
    const [id, { query }] = requests.entries().next().value!;
    busy = true;
    if (!worker && !fallback) {
      try {
        worker = new Worker(new URL("./outline.worker.ts", import.meta.url), { type: "module" });
        worker.onmessage = ({ data }) => finish(data.id, data.lines);
        worker.onerror = () => {
          worker?.terminate();
          worker = undefined;
          fallback = true;
          busy = false;
          pump();
        };
        const vertices = new Float32Array(model.vertices);
        const faces = new Uint32Array(model.faces);
        const segmentLabels = new Uint32Array(model.segmentLabels);
        worker.postMessage({ vertices, faces, segmentLabels }, [vertices.buffer, faces.buffer, segmentLabels.buffer]);
      } catch {
        worker?.terminate();
        worker = undefined;
        fallback = true;
      }
    }
    if (worker) worker.postMessage({ id, query });
    else setTimeout(() => {
      if (!requests.has(id)) return finish(id, []);
      local ??= outlineQueries({
        vertices: new Float32Array(model.vertices), faces: new Uint32Array(model.faces),
        segmentLabels: new Uint32Array(model.segmentLabels),
      });
      finish(id, local(query));
    }, 0);
  }
  return {
    request(query: Query, receive: Request["receive"]) {
      const id = ++serial;
      requests.set(id, { query, receive });
      pump();
      return () => { requests.delete(id); };
    },
    dispose() {
      worker?.terminate();
      worker = undefined;
      local = undefined;
      requests.clear();
      busy = false;
    },
  };
}
