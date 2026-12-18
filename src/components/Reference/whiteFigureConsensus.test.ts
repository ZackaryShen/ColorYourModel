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
