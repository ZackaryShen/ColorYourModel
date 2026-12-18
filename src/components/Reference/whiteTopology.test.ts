import { expect, it } from "vitest";
import { whiteTopology, graphHints, type Join } from "./whiteTopology";
import { mergeWhiteRegions, readNames, reconcile } from "./whiteReview";

const ids = [1,2,3].map(i=>"geometry:0:6:"+i+":pending");
const numbers = new Map(ids.map((id,i)=>[id,i+1]));
const observe = (roll=0) => readNames({
  roll, parts:[[1,"shell"],[2,"shell"],[3,"shell"]], split:[],
  merges:[[1,2],[1,3],[2,3],[3,4],[1,1],[1,2,3]],
},[[1,2,3]],numbers);

it("uses physical seam length and 3D normals, rejecting non-manifold and point-only contact", () => {
  const vertices=[0,0,0, 1,0,0, 1,1,0, 0,1,0, 1,1,1, 0,0,2, 2,0,2];
  const faces=[0,1,2, 0,2,3, 2,1,4, 0,5,6];
  const build = () => whiteTopology({mode:"white-topology",mesh:{vertices,faces},
    groups: Array.from({length:faces.length/3},(_,i)=>({
      id:String(i),name:"region",source:null,faceIndices:[i],
    }))});
  const graph=build();
  expect(graph.joins).toHaveLength(2);
  expect(graph.joins[0]).toMatchObject({a:"0",b:"1",edges:1,angle:0,sharp:0});
  expect(graph.joins[0].length).toBeCloseTo(Math.SQRT2);
  expect(graph.joins[1]).toMatchObject({a:"0",b:"2",angle:90,sharp:1});
  expect(graphHints(graph,new Map([["0",1],["1",2]]),[[2]])).toEqual({
    boxes:[[2,0,0,0,50,50,0]],links:[],
  });
  faces.push(0,2,4);
  expect(build().joins.some(j=>j.a==="0" && j.b==="1")).toBe(false);
});

function edge(i:number,j:number,angle=5): Join {
  return {a:ids[i],b:ids[j],edges:4,length:10,angle,sharp:0};
}
it("grows chains, blocking a bypass around a hard seam or a cut", () => {
  const passes=[observe(),observe()];
  const names=reconcile(numbers,passes);
  const joins=[edge(0,1),edge(1,2)];
  expect(mergeWhiteRegions({bounds:{},joins},passes,names,[])).toEqual([{name:"shell",members:ids}]);
  expect(mergeWhiteRegions({bounds:{},joins:[...joins,edge(0,2,70)]},passes,names,[]))
    .toEqual([{name:"shell",members:ids.slice(0,2)}]);
  expect(mergeWhiteRegions({bounds:{},joins},passes,names,[{parent:ids[1],children:[]}])).toEqual([]);
  expect(mergeWhiteRegions({bounds:{},joins:[]},passes,names,[])).toEqual([]);
  expect(mergeWhiteRegions({bounds:{},joins:[{...joins[0],sharp:.5}]},passes,names,[])).toEqual([]);
});

it("accepts quarter turns only, withholds unknown merges and single-round names", () => {
  expect(observe(180).roll).toBe(180);
  expect(observe(3600).roll).toBe(0);
  expect(observe().merges).toHaveLength(3);
  const passes=[observe()];
  expect(mergeWhiteRegions({bounds:{},joins:[edge(0,1)]},passes,reconcile(numbers,passes),[])).toEqual([]);
});
