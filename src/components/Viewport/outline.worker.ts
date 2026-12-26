import { outlineQueries, type OutlineMesh, type Query } from "./outlineQueries";

let run: ReturnType<typeof outlineQueries>;
self.onmessage = ({ data }: MessageEvent<OutlineMesh | { id: number; query: Query }>) => {
  if ("faces" in data) {
    run = outlineQueries(data);
    return;
  }
  const lines = run(data.query);
  self.postMessage({ id: data.id, lines }, { transfer: lines.map(line => line.buffer) });
};
