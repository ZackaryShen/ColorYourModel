import * as T from "three";

const colors = [0x16848a, 0xf4e5c6, 0xf1a23c, 0x163748, 0x4dacc0, 0xf2764c, 0x197078, 0xf9d488, 0x224757, 0xffce65, 0xfff5d8, 0x248990];
type Part = { geometry: T.BufferGeometry; label: number };

export function buildSubmarine() {
  const parts: Part[] = [];
  function part(label: number, geometry: T.BufferGeometry, x: number, y: number, z: number) {
    parts.push({ geometry: geometry.translate(x, y, z), label });
  }
  function oval(label: number, x: number, y: number, z: number, a: number, b: number, c: number, tilt = 0, detail = 24) {
    part(label, new T.SphereGeometry(1, detail, detail / 2).scale(a,b,c).rotateZ(tilt), x,y,z);
  }
  function ring(label: number, x: number, y: number, z: number, r: number, w: number, yaw = 0) {
    part(label, new T.TorusGeometry(r, w, 10, 40).rotateY(yaw), x,y,z);
  }
  function tube(label: number, x: number, y: number, z: number, r: number, h: number, tilt = 0) {
    part(label, new T.CylinderGeometry(r,r,h,32).rotateZ(tilt), x,y,z);
  }
  const right = Math.PI / 2;
  const hull = new T.CapsuleGeometry(17, 26, 16, 64).rotateZ(right).translate(4,0,0);
  part(0,hull,0,0,0);
  part(1,new T.CapsuleGeometry(16.2,26,16,64).rotateZ(right),4,-2,0);
  for (const x of [-10, -7.6]) ring(2,x,0,0,16.83,.68,right);
  oval(6,-24,0,0,10,7,7);
  oval(6,-23,0,0,5.8,14,2.1,.38);
  oval(6,-23,0,0,5.8,2,14);
  tube(3,-34,0,0,2.35,7,right);
  for (let i=0; i<3; i++) {
    part(2,new T.SphereGeometry(1,20,12).scale(1.3,5.6,2.6).rotateY(.32).translate(0,5.1,0).rotateX(i*Math.PI*2/3+.5),-36,0,0);
  }
  oval(5,-36.7,0,0,3,3.3,3.3);
  for (const side of [-1,1]) {
    for (const [x,r] of [[2,4.35],[16,5.65]]) {
      oval(3,x,1,side*16.6,r+1,r+1,1.8);
      ring(7,x,1,side*17.45,r,.97);
      oval(8,x,1,side*17.8,r-.75,r-.75,1.64);
      oval(4,x-.75,2,side*18.65,r*.54,r*.54,.92);
      oval(10,x-1.3,2.25,side*19.48,.78,1,.23,-.6,12);
    }
    oval(5,6,-9,side*15,9,1.9,6.2,.1);
  }
  oval(3,32,0,0,3.4,7.5,7.5);
  ring(2,34,0,0,5.9,1.1,right);
  oval(9,34,0,0,3.5,5,5);
  oval(11,4,16,0,11,7.2,8.5);
  oval(1,4,20,0,10.3,4.3,8.2);
  oval(6,4,22.7,0,9.8,2.3,7.7);
  for (const x of [0,4,8]) for (const sign of [-1,1]) {
    oval(3,x,20.4,sign*(x===4?8:7.42),1.12,1.1,.66,0,16);
  }
  tube(3,4,26,0,1.8,6);
  tube(2,4,29,0,2,3);
  oval(2,4,30.4,0,2,2,2);
  tube(2,6,30.4,0,2,4,right);
  tube(3,8.4,30.4,0,2.6,1.8,right);
  oval(4,9.2,30.4,0,.65,2,2);
  tube(3,-2,25,0,.58,5);
  oval(5,-2,27.5,0,1.5,1.5,1.5);
  return parts;
}

export function samplePayload(parts: Part[]) {
  const vertices: number[][] = [], faces: number[][] = [], labels: number[] = [];
  let bottom = Infinity;
  for (const {geometry,label} of parts) {
    const pos = geometry.getAttribute("position");
    const ids = new Map<string,number>();
    const local = Array.from({length:pos.count}, (_,i) => {
      const point = [pos.getX(i), -pos.getZ(i), pos.getY(i)].map(v => Math.round(v*10000)/10000);
      const key = point.join(",");
      if (!ids.has(key)) {
        bottom = Math.min(bottom,point[2]);
        ids.set(key,vertices.push(point)-1);
      }
      return ids.get(key)!;
    });
    const indices = geometry.index!;
    for (let i=0; i<indices.count; i+=3) {
      const face = [0,1,2].map(j => local[indices.getX(i+j)]);
      if (new Set(face).size < 3) continue;
      faces.push(face);
      labels.push(label);
    }
  }
  for (const vertex of vertices) vertex[2] -= bottom;
  return {vertices,faces,labels,colors: colors.map(c => [c>>16,(c>>8)&255,c&255,255])};
}

export const sampleColors = colors;
