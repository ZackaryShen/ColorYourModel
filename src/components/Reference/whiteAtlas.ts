import type { WhiteCut } from "./whiteSplit";
import type { Joint } from "./whiteJoint";
import * as T from "three";
import { WHITE_CUT_LIMIT, WHITE_REGION_LIMIT } from "./whiteReview";
import { geometryAtlasMarkers, tint } from "./geometryAtlas";
import { readReferenceFaceRaster } from "./referenceFaceRaster";
import type { GeometryPreviewGroup } from "./geometryPreview";

// Each view pairs the actual neutral render with its exact z-buffered region map.
export interface WhiteView { image: HTMLCanvasElement; ids: Int32Array | Uint32Array;
  direction: T.Vector3;
  review?: boolean;
  rolledProbe?: boolean;
  restore: () => void;
  isolate: (faces:number[],ctx:CanvasRenderingContext2D,y:number,side:number,pair?: Pair)=>void;
}
type Pair = { other: number[]; joint: Joint };
export const SIDE = 800;

export function whiteViews(renderer: T.WebGLRenderer, geometry: T.BufferGeometry,
  faceIds: number[], current: T.OrthographicCamera, render: (view: T.OrthographicCamera) => void,
  review: boolean, roll = 0, restore = () => {}) {
  const { center, radius } = geometry.boundingSphere!;
  const up = new T.Vector3(0, 1, 0).applyQuaternion(current.quaternion);
  const front = current.getWorldDirection(new T.Vector3()).negate();
  // Keep the user's orientation as the anchor. Inspect the far side in pass two.
  // A print-bed pose can be inverted even if the model reports zero roll.
  // Keep two rear views aligned, and challenge the pose with a rolled oblique.
  const angles = review ? [[-125, -15, roll], [125, -15, roll], [18, -22, roll || 180]]
    : [[0, 0, 0], [-65, 15, 0], [65, 15, 0]];
  return angles.map(([yaw, pitch, clockwise]) => {
    const axis = front.clone().applyAxisAngle(up, yaw * Math.PI / 180);
    const dir = axis.addScaledVector(up, Math.tan(pitch * Math.PI / 180)).normalize();
    const r = Math.max(radius * 1.03, .001);
    const cam = new T.OrthographicCamera(-r, r, r, -r, r * .01, r * 10);
    cam.up.copy(up);
    cam.position.copy(center).addScaledVector(dir, r * 4);
    cam.lookAt(center);
    cam.rotateZ(clockwise * Math.PI / 180);
    cam.updateMatrixWorld();
    render(cam);
    const image = document.createElement("canvas");
    image.width = image.height = SIDE;
    image.getContext("2d")!.drawImage(renderer.domElement, 0, 0, SIDE, SIDE);
    const ids = readReferenceFaceRaster(renderer, geometry, faceIds, cam, SIDE, SIDE).firstHit;
    return { image, ids, direction:dir, review, rolledProbe:review && !roll && clockwise===180, restore, isolate(faces:number[], ctx:CanvasRenderingContext2D,y:number,side:number,pair?:Pair) {
      // Local mode excludes hidden faces, so original and render order agree.
      const surface = pair ? faces.concat(pair.other) : faces;
      if (surface.some(f=>faceIds[f]!==f)) throw Error("Mesh order changed");
      const patch = new T.BufferGeometry();
      const material = new T.MeshStandardMaterial({color:0xdce4eb,roughness:1,side:T.DoubleSide});
      try {
        const pos = geometry.getAttribute("position");
        const xyz = new Float32Array(surface.length*9);
        surface.forEach((face,i)=>{
          for (let j=0;j<9;j++) xyz[i*9+j]=pos.array[face*9+j];
        });
        patch.setAttribute("position",new T.BufferAttribute(xyz,3));
        if (pair) {
          material.color.set(0xffffff);
          material.vertexColors=true;
          const colors = new T.BufferAttribute(new Float32Array(xyz.length),3);
          const teal=new T.Color("#14e0bf"), gold=new T.Color("#f4af36");
          for (let i=0;i<colors.count;i++) {
            const color=i<3*faces.length ? teal : gold;
            colors.setXYZ(i,color.r,color.g,color.b);
          }
          patch.setAttribute("color",colors);
        }
        patch.computeVertexNormals();
        patch.computeBoundingSphere();
        const scene = new T.Scene();
        scene.background=new T.Color("#343c46");
        const light=new T.DirectionalLight(0xffffff,2);
        scene.add(new T.Mesh(patch,material),new T.HemisphereLight(0xffffff,0x747e91,1.35),light,light.target);
        const {center,radius}=patch.boundingSphere!;
        const r=Math.max(radius*1.06,.001);
        light.target.position.copy(center);
        // Look across the local joint, even if the print or one piece is inverted.
        const vertical=pair ? new T.Vector3().fromArray(pair.joint.axis) : up;
        const normal=pair ? dir.clone().projectOnPlane(vertical) : dir.clone();
        if (normal.lengthSq()<1e-6) normal.copy(up).projectOnPlane(vertical);
        if (pair) normal.normalize();
        for (let i=0;i<2;i++) {
          const forward=normal.clone().applyAxisAngle(vertical,i*Math.PI/2);
          const local=new T.OrthographicCamera(-r,r,r,-r,r*.01,r*10);
          local.up.copy(vertical);
          local.position.copy(center).addScaledVector(forward,4*r);
          local.lookAt(center);
          if (!pair) local.rotateZ(clockwise*Math.PI/180);
          light.position.copy(local.position).addScaledVector(vertical,r*3);
          renderer.render(scene,local);
          ctx.drawImage(renderer.domElement,(2+i)*side,y,side,side);
        }
      } finally {
        patch.dispose();
        material.dispose();
      }
    }};
  });
}

export function whiteAtlas(views: WhiteView[], groups: GeometryPreviewGroup[], count: number,
  numbers = new Map<string, number>(), cuts: WhiteCut[] = [], front: WhiteView[] = [], fixedNumbers = false) {
  const children=cuts.flatMap(c=>c.children);
  // A crowded front view must leave IDs for children. On the reverse side
  // reserve those slots until the child actually has a visible marker.
  const reserved = new Set(children.map(g => g.id));
  const limit = numbers.size ? WHITE_REGION_LIMIT : WHITE_REGION_LIMIT - 2*WHITE_CUT_LIMIT;
  const faceMap = new Uint32Array(count);
  groups.forEach((g, i) => { for (const face of g.faceIndices) faceMap[face] = i+1; });
  const visible: number[][] = [];
  const sheets = views.map(({image, ids}) => {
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
      if (!fixedNumbers && !numbers.has(key) && numbers.size < limit - reserved.size) numbers.set(key, numbers.size+1);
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
    return canvas;
  });
  const joints:number[][]=[];
  for (const [i,cut] of cuts.entries()) {
    const [a,b]=cut.children;
    if (!cut.joint || !sheets[i] || !numbers.has(a.id) || !numbers.has(b.id)) continue;
    const mask=new Uint8Array(count);
    for (const f of a.faceIndices) mask[f]=1;
    for (const f of b.faceIndices) mask[f]=2;
    const poses=jointViews([...front,...views],mask,cut.joint);
    if (!poses.length) continue;
    const pair=[numbers.get(a.id)!,numbers.get(b.id)!];
    joints.push(pair);
    visible[i]=[...new Set([...visible[i],...pair])];
    const canvas=document.createElement("canvas");
    canvas.width=SIDE*2; canvas.height=SIDE*1.5;
    const ctx=canvas.getContext("2d")!;
    ctx.drawImage(sheets[i],0,0);
    const tile=SIDE/2;
    ctx.fillStyle="#343c46"; ctx.fillRect(0,SIDE,canvas.width,tile);
    for (const [j,v] of poses.entries()) {
      const x=2*j*tile+(poses.length===1 ? tile : 0);
      drawContext(v,mask,ctx,x,SIDE,SIDE/2);
      ctx.fillStyle="#101828";
      ctx.fillRect(x,SIDE,200,44);
      ctx.font="bold 32px sans-serif";
      ctx.fillStyle="#14e0bf"; ctx.fillText("#"+pair[0],x+8,SIDE+34);
      ctx.fillStyle="#f4af36"; ctx.fillText("#"+pair[1],x+105,SIDE+34);
    }
    sheets[i]=canvas;
  }
  const extension=cuts.find(c=>c.limb);
  const child=extension?.children[0];
  const id=child && numbers.get(child.id);
  if (extension?.limb && child && id) {
    const mask=new Uint8Array(count);
    for (const f of child.faceIndices) mask[f]=2;
    const neighbor=groups.find(g=>g.id===extension.limb!.proximal);
    const neighborNumber=neighbor && numbers.get(neighbor.id);
    if (neighborNumber) for (const f of neighbor.faceIndices) mask[f]=1;
    const ranks=[...front,...views].map(view=>{
      const hits=[0,0,0];
      for (const face of view.ids) if (mask[face]) hits[mask[face]]++;
      return {view,hits};
    });
    const peak=[1,2].map(i=>Math.max(1,...ranks.map(rank=>rank.hits[i])));
    const pairs=ranks.filter(({hits})=>Math.min(hits[1],hits[2])>=64).map(({view,hits})=>({
      view,
      score:Math.min(hits[1]/peak[0],hits[2]/peak[1])*(front.includes(view) ? 1.2 : 1),
    })).sort((a,b)=>b.score-a.score);
    const first=pairs.find(row=>row.view===front[0] && row.score>=.5*pairs[0].score) ?? pairs[0];
    const alternative=first && pairs.filter(row=>row.score>=.35*first.score &&
      Math.abs(row.view.direction.dot(first.view.direction))<Math.cos(Math.PI/6));
    const second=alternative?.find(row=>front.includes(row.view)) ?? alternative?.[0];
    const paired=!!first;
    const source=first?.view ?? ranks.sort((a,b)=>b.hits[2]-a.hits[2]).find(row=>row.hits[2]>=64)?.view;
    if (source && (paired || !visible.some(row=>row.includes(id)))) {
      if (!paired) for (const f of neighbor?.faceIndices ?? []) mask[f]=0;
      const slot=sheets.reduce((best,sheet,i)=>sheet.height<sheets[best].height ? i : best,0);
      const base=sheets[slot], tile=SIDE/2;
      const canvas=document.createElement("canvas");
      canvas.width=base.width;
      canvas.height=base.height+tile;
      const ctx=canvas.getContext("2d")!;
      ctx.drawImage(base,0,0);
      ctx.fillStyle="#343c46";
      ctx.fillRect(0,base.height,canvas.width,tile);
      for (const [i,view] of (second ? [source,second.view] : [source]).entries()) {
        const x=second ? i*SIDE : SIDE/2;
        drawContext(view,mask,ctx,x,base.height,tile);
        ctx.fillStyle="#101828";
        ctx.fillRect(x,base.height,paired ? 200 : 80,46);
        ctx.font="bold 32px sans-serif";
        if (paired) {
          ctx.fillStyle="#46ffe1";
          ctx.fillText("#"+neighborNumber,x+5,base.height+34);
        }
        ctx.fillStyle="#ffbf51";
        ctx.fillText("#"+id,x+(paired ? 105 : 5),base.height+34);
      }
      visible[slot]=[...new Set([...visible[slot],id,...(paired && neighborNumber ? [neighborNumber] : [])])];
      sheets[slot]=canvas;
    }
  }
  return {images:sheets.map(c=>c.toDataURL("image/jpeg",.92)),visible,numbers,joints};
}

// Optimize visibility of the weaker half and projected joint span together.
// A second view must differ by at least 30° around the local axis, not just roll.
export function jointViews(views:WhiteView[], mask:Uint8Array, joint:Joint) {
  const axis=new T.Vector3().fromArray(joint.axis);
  // Require at least an 8 x 8 pixel equivalent to support a local cue.
  const ranked=views.map(view=>{
    const n=[0,0,0];
    for (const f of view.ids) if (mask[f]) n[mask[f]]++;
    const lateral=view.direction.clone().projectOnPlane(axis);
    const score=Math.min(n[1],n[2])*lateral.lengthSq();
    return {view,score,lateral:lateral.normalize()};
  }).filter(x=>x.score>=64).sort((a,b)=>b.score-a.score);
  if (!ranked.length) return [];
  // Preserve the user's anchor view when both halves are well exposed.
  const first=ranked.find(r=>r.view===views[0] && r.score>=ranked[0].score/2) ?? ranked[0];
  const next=ranked.find(r=>Math.abs(r.lateral.dot(first.lateral))<Math.cos(Math.PI/6));
  return next ? [first.view,next.view] : [first.view];
}

function drawContext(view:WhiteView,mask:Uint8Array,ctx:CanvasRenderingContext2D,left:number,y:number,tile:number,
  figure = false) {
  const layer=view.image.getContext("2d")!.getImageData(0,0,SIDE,SIDE);
  let x0=SIDE,y0=SIDE,x1=0,y1=0;
  for (let i=0; i<view.ids.length; i++) {
    if (!mask[view.ids[i]]) continue;
    const x=i%SIDE, y=Math.floor(i/SIDE);
    x0=Math.min(x0,x); y0=Math.min(y0,y); x1=Math.max(x1,x); y1=Math.max(y1,y);
    const shade = layer.data[i*4];
    layer.data.set(mask[view.ids[i]]===2 ? [shade,shade*.72,shade*.18,255] : [shade*.06,shade,shade*.87,255],i*4);
  }
  const tinted=document.createElement("canvas");
  tinted.width=tinted.height=SIDE;
  tinted.getContext("2d")!.putImageData(layer,0,0);
  const span = Math.max(x1-x0+1,y1-y0+1);
  // Leave enough room around a fragment to see its attachment or contact.
  const side = Math.min(SIDE, Math.ceil(Math.max(1.45*span, figure ? .4*SIDE : 0)));
  const origin = (a:number,b:number) => Math.max(0,Math.min(SIDE-side,Math.floor((a+b-side)/2)));
  const cropX=origin(x0,x1), cropY=origin(y0,y1);
  const unroll=figure && view.rolledProbe;
  if (unroll) {
    // Undo only the synthetic half-turn used to challenge the first inference.
    ctx.save();
    ctx.translate(2*left+2*tile,2*y+tile);
    ctx.rotate(Math.PI);
  }
  const overviewX=unroll ? left+tile : left;
  const closeupX=unroll ? left : left+tile;
  ctx.drawImage(tinted,overviewX,y,tile,tile);
  ctx.drawImage(tinted,cropX,cropY,side,side,closeupX,y,tile,tile);
  if (figure && side<SIDE) {
    const scale=tile/SIDE;
    ctx.save();
    ctx.strokeStyle="rgba(255,255,255,.75)";
    ctx.lineWidth=1.5;
    ctx.setLineDash([6,4]);
    ctx.strokeRect(overviewX+cropX*scale,y+cropY*scale,side*scale,side*scale);
    ctx.restore();
  }
  if (unroll) ctx.restore();
}

// Prefer the user's pose if the target retains half its best pixel count.
// Below an 8 × 8 patch even a high relative score is not informative.
function figureDetailView(hits: {view: WhiteView; target: number}[], best: WhiteView, pixels:number) {
  const readable=hits.filter(hit=>hit.target>=Math.max(64,pixels/2));
  return readable.find(hit=>!hit.view.review)?.view ?? best;
}

// Show disputed surfaces with their cut partner when available.
export function detailAtlas(views: WhiteView[], targets: GeometryPreviewGroup[],
  numbers: Map<string,number>, count: number, cuts:WhiteCut[] = [], figure = false) {
  const images: string[] = [], visible: number[][] = [];
  const mask = new Uint8Array(count);
  const tile=400;
  let canvas: HTMLCanvasElement;
  let row=0;
  for (const group of targets) {
    const id = numbers.get(group.id);
    if (!id) continue;
    mask.fill(0);
    for (const f of group.faceIndices) mask[f] = 1;
    const cut=cuts.find(c=>c.children.some(g=>g.id===group.id));
    const other=cut?.children.find(g=>g.id!==group.id);
    const pair=other && numbers.has(other.id) && cut?.joint ? {other:other.faceIndices,joint:cut.joint} : undefined;
    if (pair) for (const f of pair.other) mask[f]=2;
    const hits: {view:WhiteView; target:number}[] = [];
    let best: WhiteView | undefined, pixels = 0;
    for (const view of views) {
      let target=0;
      for (const face of view.ids) {
        if (mask[face]===1) target++;
      }
      if (target>pixels) { best=view; pixels=target; }
      if (figure) hits.push({view,target});
    }
    if (!best) continue;
    const alternate=cut?.children[1]?.id===group.id;
    if (figure && !pair) best=figureDetailView(hits,best,pixels);
    else if (pair) {
      const poses=jointViews(views,mask,pair.joint);
      best=poses[alternate ? 1 : 0] ?? poses[0] ?? best;
    }
    if (!row) {
      canvas = document.createElement("canvas");
      canvas.width=canvas.height=tile*4;
      visible.push([]);
    }
    const ctx=canvas!.getContext("2d")!;
    const y=row*tile;
    drawContext(best,mask,ctx,0,y,tile,figure);
    best.isolate(group.faceIndices,ctx,y,tile,pair);
    ctx.fillStyle="#101828";
    ctx.fillRect(0,y,80,46);
    ctx.fillStyle="white";
    ctx.font="bold 32px sans-serif";
    ctx.fillText("#"+id,5,y+34);
    if (pair && other && pair.joint.proximal) {
      const near=pair.joint.proximal===group.id;
      const ids=near ? [id,numbers.get(other.id)] : [numbers.get(other.id),id];
      for (const [j,n] of ids.entries()) {
        const top=y+(j===0 ? 0 : tile-46);
        ctx.fillStyle="#101828";
        ctx.fillRect(2*tile,top,80,46);
        ctx.fillStyle=n===id ? "#46ffe1" : "#ffbf51";
        ctx.fillText("#"+n,2*tile+5,top+34);
      }
    }
    visible[visible.length-1].push(id);
    if (++row===4) {
      images.push(canvas!.toDataURL("image/jpeg",.92));
      row=0;
      if (images.length===3) break;
    }
  }
  if (row) {
    const cropped=document.createElement("canvas");
    cropped.width=tile*4;
    cropped.height=tile*row;
    cropped.getContext("2d")!.drawImage(canvas!,0,0);
    images.push(cropped.toDataURL("image/jpeg",.92));
  }
  return {images, visible, numbers};
}
