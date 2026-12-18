import { describe, expect, it } from "vitest";
import { applyFigureConsensus, isFigure } from "./whiteFigureConsensus";
import { mergeWhiteRegions, reconcile, type Names } from "./whiteReview";

const pass=(name:string):Names=>({
  names:new Map([["a","握拳的手"],["b","张开的手"],["c","头部"],["d",name]]),
  roll:0,merges:[],split:new Set(),
});
const numbers=new Map([["d",1]]);
const crease={a:"d",b:"c",edges:12,length:5,angle:50,sharp:.5};
function decide(passes:Names[], joins=[crease]) {
  const rows=reconcile(numbers,passes);
  applyFigureConsensus(rows,passes,{joins,bounds:{}},[]);
  return rows.get("d");
}

describe("figure category evidence",()=>{
  it("needs distinct anatomical regions",()=>{
    const p=pass("车座");
    p.names.delete("c");
    expect(isFigure([p,pass("马甲")])).toBe(true);
    expect(isFigure([p,{...p,names:new Map([["a","头部"]])}])).toBe(false);
    expect(isFigure([{...p,names:new Map([["a","swing arm"],["b","前叉"],["c","head"]])}])).toBe(false);
  });
  it("requires two interface observations and measured sharp contact",()=>{
    const votes=[pass("颈部连接"),pass("肩部连接座"),pass("躯干")];
    expect(decide(votes)).toMatchObject({categoryOnly:true,suggested:"装配接口"});
    for (const joins of [[],[{...crease,edges:1}],[{...crease,angle:12}],[{...crease,sharp:0}]]) {
      expect(decide(votes,joins)?.suggested).toBeUndefined();
    }
    expect(decide(votes.slice(1))?.suggested).toBeUndefined();
    expect(decide([pass("手腕连接榫"),pass("手掌"),pass("手掌")])?.suggested).toBe("手掌");
  });
  it("keeps labels with incompatible regions or a split request unresolved",()=>{
    const votes=[pass("外套"),pass("外套下摆")];
    expect(decide([...votes,pass("马甲")])?.suggested).toBeUndefined();
    expect(decide([...votes,{...pass("外套"),split:new Set(["d"])}])?.suggested).toBeUndefined();
    expect(decide([pass("左手"),pass("右手")])?.suggested).toBeUndefined();
  });
  it("does not turn shared categories into permission to merge",()=>{
    const votes=[pass("base"),pass("rock base")];
    const row=decide(votes)!;
    expect(row).toMatchObject({suggested:"Base",categoryOnly:true});
    const a="x:y:z:1", b="x:y:z:2";
    const agreeing=Array.from({length:2},()=>({...pass("base"),names:new Map([[a,"base"],[b,"base"]])}));
    const graph={bounds:{},joins:[{...crease,a,b,angle:5,sharp:0}]};
    const rows=new Map([[a,row],[b,{...row,number:2}]]);
    expect(mergeWhiteRegions(graph,agreeing,rows,[])).toEqual([]);
  });
});

describe("contact safeguards on figure suggestions",()=>{
  it("flags a whole head and overlapping layers instead of applying a majority name",()=>{
    for (const [a,b,c] of [["头发","头发","头部"],["vest","coat","vest"]]) {
      const result=decide([pass(a),pass(b),pass(c)]);
      expect(result?.scopeConflict).toBe(true);
      expect(result?.suggested).toBeUndefined();
      expect(result?.choices).toEqual(expect.arrayContaining([a,b]));
    }
    expect(decide([pass("头发"),pass("头发"),pass("头发")])?.suggested).toBe("头发");
  });

  const edge=(a:string,b:string,length=10)=>({...crease,a,b,length,angle:10,sharp:0});
  function contact(sets:Record<string,string>[],joins:typeof crease[]) {
    const keyOf=(key:string)=>key.includes(":") ? key : "geometry:0:1:seed-"+key;
    const observations=sets.map(set=>{
      const p=pass("other");
      p.names.delete("d");
      for (const [key,value] of Object.entries(set)) p.names.set(key,value);
      p.names=new Map([...p.names].map(([k,v])=>[keyOf(k),v]));
      return p;
    });
    const ids=new Map([...new Set(observations.flatMap(p=>[...p.names.keys()]))].map((key,i)=>[key,i+1]));
    const rows=reconcile(ids,observations);
    const edges=joins.map(j=>({...j,a:keyOf(j.a),b:keyOf(j.b)}));
    applyFigureConsensus(rows,observations,{bounds:{},joins:edges},[]);
    return {get:(id:string)=>rows.get(keyOf(id))};
  }
  it("needs both a broad leg seam and a minor base contact to support footwear",()=>{
    const views=[{sole:"shoe",leg:"trouser leg",platform:"base"},{platform:"base"}];
    const mesh=[edge("sole","leg"),edge("sole","platform",1)];
    expect(contact(views,mesh).get("sole")).toMatchObject({suggested:"Shoe",contactEvidence:true});
    for (const links of [mesh.slice(0,1),mesh.slice(1),mesh.slice().reverse().map(j=>({...j,length:1}))]) {
      expect(contact(views,links).get("sole")?.suggested).toBeUndefined();
    }
  });
  it("requires an independent head contact as well as an adjacent hair anchor",()=>{
    const views=[{tip:"hair",lock:"hair"},{lock:"hair"}];
    const links=[edge("tip","lock"),edge("tip","c")];
    expect(contact(views,links).get("tip")?.suggested).toBe("Hair");
    expect(contact(views,links.slice(0,1)).get("tip")?.suggested).toBeUndefined();
    expect(contact(views,links.map(j=>({...j,sharp:1}))).get("tip")?.suggested).toBeUndefined();
  });
  it("does not cascade along a chain or cross authored objects",()=>{
    const first="geometry:0:1:a",second="geometry:0:1:b",third="geometry:0:1:c",other="geometry:0:2:d";
    const views=[{[first]:"裤腿",[second]:"裤腿",[third]:"裤腿",[other]:"裤腿"},{[first]:"裤腿"}];
    const rows=contact(views,[edge(first,second),edge(second,third),edge(first,other)]);
    expect(rows.get(second)?.contactEvidence).toBe(true);
    expect(rows.get(third)?.suggested).toBeUndefined();
    expect(rows.get(other)?.suggested).toBeUndefined();
  });
  it("requires an independently supported second socket on the same host",()=>{
    const views=[{left:"connector",right:"socket",host:"chest"},{right:"connector",host:"torso"}];
    const links=[{...crease,a:"left",b:"host"},{...crease,a:"right",b:"host"}];
    expect(contact(views,links).get("left")?.suggested).toBe("Assembly interface");
    expect(contact(views,links.slice(0,1)).get("left")?.suggested).toBeUndefined();
  });
});
