import type { MeshData } from "../../types/mesh";

type Mesh = Pick<MeshData,"vertices"|"faces">;
type Crossing = [face: number, length: number];
type Section = {box:number[]; owner:number; crossings:Crossing[]};
type Support = { end:number; boxes:number[][]; witnesses?: Crossing[][][]; normal?: [number,number,number] };

// Rasterize triangle/plane segments rather than sample vertex density. The
// 256-cell grid joins small STL cracks, but never changes face ownership.
function sections({vertices:v,faces:f}:Mesh, mask:Uint8Array, plane:number,
  x:number,y:number,z:number,low:number[],span:number) {
  const size=256, stride=size+2;
  const grid=new Uint8Array(stride*stride);
  const crossings = new Map<number, Crossing[]>();
  for (let e=0;e<f.length;e+=3) {
    const a=v[3*f[e]+z], b=v[3*f[e+1]+z], c=v[3*f[e+2]+z];
    if (Math.min(a,b,c)>plane || Math.max(a,b,c)<=plane) continue;
    const points:number[]=[];
    for (let j=0;j<3;j++) {
      const i=3*f[e+j], k=3*f[e+(j+1)%3];
      if ((v[i+z]>plane)===(v[k+z]>plane)) continue;
      const t=(plane-v[i+z])/(v[k+z]-v[i+z]);
      for (const d of [x,y])
        points.push((size-1)*(v[i+d]+t*(v[k+d]-v[i+d])-low[d])/span);
    }
    const [u,w,r,s]=points.map(p=>1+Math.round(p));
    const n=Math.max(1,Math.abs(u-r),Math.abs(w-s));
    const length=Math.hypot(points[0]-points[2],points[1]-points[3]);
    for (let i=0;i<=n;i++) {
      const cell=Math.round(w+(s-w)*i/n)*stride+Math.round(u+(r-u)*i/n);
      grid[cell]|=4|mask[e/3];
      if (i===Math.floor(n/2) && length>0) {
        const sample=crossings.get(cell) ?? [];
        sample.push([e/3,length]);
        crossings.set(cell,sample);
      }
    }
  }
  const results:Section[]=[];
  const steps=[-1,1,-stride,stride,-stride-1,-stride+1,stride-1,stride+1];
  for (let i=0;i<grid.length;i++) {
    if (!grid[i]) continue;
    const stack=[i];
    const witness:Crossing[]=[];
    let owner=0,u=size,w=size,r=0,s=0;
    while (stack.length) {
      const p=stack.pop()!;
      if (!grid[p]) continue;
      owner|=grid[p]&3;
      grid[p]=0;
      for (const crossing of crossings.get(p) ?? []) witness.push(crossing);
      const x=p%stride-1,y=Math.floor(p/stride)-1;
      u=Math.min(u,x); w=Math.min(w,y); r=Math.max(r,x); s=Math.max(s,y);
      for (const step of steps) if (grid[p+step]) stack.push(p+step);
    }
    if (Math.min(r-u,s-w)<3) continue;
    const box=[(u+r)/2,(w+s)/2,r-u,s-w].map(t=>Math.round(t*100/(size-1)));
    results.push({owner,box,crossings:witness});
  }
  return results.sort((a,b)=>b.box[2]*b.box[3]-a.box[2]*a.box[3]);
}

// Look for a broad deck near either end of a joint in any principal print
// orientation. A tilted or ambiguous support provides no anatomical vote.
export function supportSections(mesh:Mesh, regions:number[][], axis:number[]): Support | undefined {
  const {vertices:v,faces:f}=mesh;
  const z=axis.map(Math.abs).indexOf(Math.max(...axis.map(Math.abs)));
  if (Math.abs(axis[z])<Math.cos(Math.PI/6)) return;
  const x=(z+1)%3, y=(z+2)%3;
  const low=[Infinity,Infinity,Infinity], high=[-Infinity,-Infinity,-Infinity];
  for (let i=0;i<v.length;i++) {
    low[i%3]=Math.min(low[i%3],v[i]);
    high[i%3]=Math.max(high[i%3],v[i]);
  }
  const spans=high.map((h,i)=>h-low[i]);
  const span=Math.max(...spans);
  if (!(Math.min(...spans)>0)) return;
  const mask=new Uint8Array(f.length/3);
  const ends=regions.map((faces,i)=>{
    let lo=Infinity,hi=-Infinity;
    for (const t of faces) {
      mask[t]=i+1;
      for (let j=0;j<3;j++) {
        const h=v[3*f[3*t+j]+z];
        lo=Math.min(lo,h);
        hi=Math.max(hi,h);
      }
    }
    return [lo,hi];
  });
  // Match the offline support_height test: bottom quarter, broad flat area,
  // 0.1% height bins. Ignore the outermost 1% (the underside of the base).
  const bins=new Float64Array(1001);
  for (let e=0;e<f.length;e+=3) {
    const a=f[e]*3,b=f[e+1]*3,c=f[e+2]*3;
    if (Math.max(v[a+z],v[b+z],v[c+z])-Math.min(v[a+z],v[b+z],v[c+z])>spans[z]*.0002) continue;
    const h=((v[a+z]+v[b+z]+v[c+z])/3-low[z])/spans[z];
    const depth=Math.min(h,1-h);
    if (depth<.01 || depth>.25) continue;
    bins[Math.round(1000*h)]+=Math.abs((v[b+x]-v[a+x])*(v[c+y]-v[a+y])-(v[b+y]-v[a+y])*(v[c+x]-v[a+x]))/2;
  }
  const peak=bins.indexOf(Math.max(...bins));
  if (bins[peak]<.04*spans[x]*spans[y]) return;
  const deck=low[z]+spans[z]*peak/1000;
  const sign=peak<500 ? 1 : -1;
  // Sample far enough above the deck to skip shallow bevels. Require the
  // same child and distinct footprints at two heights before reporting them.
  const near=ends.map(pair=>Math.abs(pair[sign>0 ? 0 : 1]-deck)<span*.015);
  if (near[0]===near[1]) return;
  const end=near[0] ? 0 : 1;
  const [a,b]=[.02,.03].map(h=>sections(mesh,mask,deck+sign*h*span,x,y,z,low,span));
  if (a.length<2 || a.length>8 || a.length!==b.length ||
      a.filter(s=>s.owner).length!==1 || !a.some(s=>s.owner===end+1)) return;
  const rest=b.slice();
  const witnesses: Crossing[][][] = [];
  for (const {owner,box,crossings} of a) {
    const j=rest.findIndex(s=>s.owner===owner && Math.hypot(s.box[0]-box[0],s.box[1]-box[1])<=3);
    if (j<0) return;
    witnesses.push([crossings,rest[j].crossings]);
    rest.splice(j,1);
  }
  const normal: [number,number,number] = [0,0,0];
  normal[z] = sign;
  return {end, boxes:a.map(s=>[s.owner ? 1 : 0,...s.box]), witnesses, normal};
}
