import * as T from "three";
import { WHITE_CUT_LIMIT, WHITE_REGION_LIMIT } from "./whiteReview";
import { geometryAtlasMarkers, tint } from "./geometryAtlas";
import { readReferenceFaceRaster } from "./referenceFaceRaster";
import type { GeometryPreviewGroup } from "./geometryPreview";

// Each view pairs the actual neutral render with its exact z-buffered region map.
export interface WhiteView { image: HTMLCanvasElement; ids: Int32Array | Uint32Array }
export const SIDE = 800;

export function whiteViews(renderer: T.WebGLRenderer, geometry: T.BufferGeometry,
  faceIds: number[], current: T.OrthographicCamera, render: (view: T.OrthographicCamera) => void,
  review: boolean) {
  const { center, radius } = geometry.boundingSphere!;
  const up = new T.Vector3(0, 1, 0).applyQuaternion(current.quaternion);
  const front = current.getWorldDirection(new T.Vector3()).negate();
  // Keep the user's orientation as the anchor. Inspect the far side in pass two.
  const angles = review ? [[-125, -15], [125, -15], [0, 38]] : [[0, 0], [-65, 15], [65, 15]];
  return angles.map(([yaw, pitch]) => {
    const axis = front.clone().applyAxisAngle(up, yaw * Math.PI / 180);
    const dir = axis.addScaledVector(up, Math.tan(pitch * Math.PI / 180)).normalize();
    const r = Math.max(radius * 1.03, .001);
    const cam = new T.OrthographicCamera(-r, r, r, -r, r * .01, r * 10);
    cam.up.copy(up);
    cam.position.copy(center).addScaledVector(dir, r * 4);
    cam.lookAt(center);
    cam.updateMatrixWorld();
    render(cam);
    const image = document.createElement("canvas");
    image.width = image.height = SIDE;
    image.getContext("2d")!.drawImage(renderer.domElement, 0, 0, SIDE, SIDE);
    const ids = readReferenceFaceRaster(renderer, geometry, faceIds, cam, SIDE, SIDE).firstHit;
    return { image, ids };
  });
}

export function whiteAtlas(views: WhiteView[], groups: GeometryPreviewGroup[], count: number,
  numbers = new Map<string, number>(), children: GeometryPreviewGroup[] = []) {
  // A crowded front view must leave IDs for children. On the reverse side
  // reserve those slots until the child actually has a visible marker.
  const reserved = new Set(children.map(g => g.id));
  const limit = numbers.size ? WHITE_REGION_LIMIT : WHITE_REGION_LIMIT - 2*WHITE_CUT_LIMIT;
  const faceMap = new Uint32Array(count);
  groups.forEach((g, i) => { for (const face of g.faceIndices) faceMap[face] = i+1; });
  const visible: number[][] = [];
  const images = views.map(({image, ids}) => {
    const grid = new Uint32Array(ids.length);
    for (let i=0; i<ids.length; i++) if (ids[i]>=0) grid[i] = faceMap[ids[i]];
    const markers = geometryAtlasMarkers(grid, SIDE, SIDE, 1);
    const canvas = document.createElement("canvas");
    canvas.width = SIDE*2;
    canvas.height = SIDE;
    const ctx = canvas.getContext("2d")!;
    ctx.drawImage(image, 0, 0);
    const layer = ctx.getImageData(0, 0, SIDE, SIDE);
    const hues = new Map<number, ReturnType<typeof tint>>();
    const tags = [];
    for (const m of markers) {
      const key = groups[m.region-1].id;
      reserved.delete(key);
      if (!numbers.has(key) && numbers.size < limit - reserved.size) numbers.set(key, numbers.size+1);
      const id = numbers.get(key);
      if (id === undefined) continue;
      hues.set(m.region, tint(id));
      tags.push({...m, id});
    }
    for (let i=0; i<grid.length; i++) {
      const color = hues.get(grid[i]);
      if (color) for (let c=0; c<3; c++)
        layer.data[4*i+c] = layer.data[4*i+c]*.38 + color[c]*.62;
    }
    ctx.putImageData(layer, SIDE, 0);
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    for (const {x,y,radius,id} of tags) {
      const cx = SIDE*(x+1), cy = SIDE*y;
      ctx.beginPath();
      ctx.arc(cx, cy, radius, 0, 2*Math.PI);
      ctx.fillStyle = "#101828";
      ctx.fill();
      ctx.strokeStyle = "white";
      ctx.stroke();
      ctx.fillStyle = "white";
      ctx.font = "bold "+Math.floor(radius*1.32)+"px sans-serif";
      ctx.fillText(String(id),cx,cy+.5);
    }
    visible.push(tags.map(m => m.id));
    return canvas.toDataURL("image/jpeg", .92);
  });
  return {images, visible, numbers};
}

// Show each disputed surface alone, at the angle exposing its largest area.
export function detailAtlas(views: WhiteView[], targets: GeometryPreviewGroup[],
  numbers: Map<string,number>, count: number) {
  const images: string[] = [], visible: number[][] = [];
  const mask = new Uint8Array(count);
  for (const group of targets) {
    const id = numbers.get(group.id);
    if (!id) continue;
    mask.fill(0);
    for (const f of group.faceIndices) mask[f] = 1;
    let best: WhiteView | undefined, pixels = 0;
    for (const v of views) {
      let n = 0;
      for (const f of v.ids) if (mask[f]) n++;
      if (n > pixels) { best = v; pixels = n; }
    }
    if (!best) continue;
    const canvas = document.createElement("canvas");
    canvas.width = 2*SIDE; canvas.height = SIDE;
    const ctx = canvas.getContext("2d")!;
    ctx.drawImage(best.image,0,0);
    const layer = ctx.getImageData(0,0,SIDE,SIDE);
    let x0=SIDE,y0=SIDE,x1=0,y1=0;
    for (let i=0; i<best.ids.length; i++) {
      if (!mask[best.ids[i]]) continue;
      const x=i%SIDE, y=Math.floor(i/SIDE);
      x0=Math.min(x0,x); y0=Math.min(y0,y); x1=Math.max(x1,x); y1=Math.max(y1,y);
      const shade = layer.data[i*4];
      layer.data.set([shade*.06,shade,shade*.87,255],i*4);
    }
    ctx.putImageData(layer,0,0);
    const side = Math.min(SIDE, Math.ceil(1.45*Math.max(x1-x0+1,y1-y0+1)));
    const origin = (a:number,b:number) => Math.max(0,Math.min(SIDE-side,Math.floor((a+b-side)/2)));
    ctx.drawImage(canvas,origin(x0,x1),origin(y0,y1),side,side,SIDE,0,SIDE,SIDE);
    images.push(canvas.toDataURL("image/jpeg",.92));
    visible.push([id]);
    if (images.length===3) break;
  }
  return {images, visible, numbers};
}
