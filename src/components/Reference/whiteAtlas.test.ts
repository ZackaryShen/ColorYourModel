import { afterEach, expect, it, vi } from "vitest";
import { Vector3 } from "three";
import { detailAtlas, SIDE, type WhiteView } from "./whiteAtlas";

function canvasCalls() {
  const context = {
    getImageData: vi.fn(() => ({data:new Uint8ClampedArray(4*SIDE*SIDE).fill(200)})),
    putImageData: vi.fn<(image: ImageData, x: number, y: number) => void>(), drawImage: vi.fn(), save: vi.fn(), restore: vi.fn(),
    translate: vi.fn(), rotate: vi.fn(), setLineDash: vi.fn(), strokeRect: vi.fn(),
    fillRect: vi.fn(), fillText: vi.fn(),
  };
  vi.spyOn(HTMLCanvasElement.prototype,"getContext").mockReturnValue(context as unknown as CanvasRenderingContext2D);
  vi.spyOn(HTMLCanvasElement.prototype,"toDataURL").mockImplementation(function(this: HTMLCanvasElement) {
    return `${this.width}x${this.height}`;
  });
  return context;
}

function view(target: number, neighbor = 0, options: Partial<WhiteView> = {}) {
  const ids = new Int32Array(SIDE*SIDE).fill(-1);
  const start = 200*SIDE + 250;
  ids.fill(0,start,start+target);
  ids.fill(1,start+SIDE,start+SIDE+neighbor);
  return {ids,image:document.createElement("canvas"),direction:new Vector3(1,0,0),
    restore:vi.fn(),...options,isolate:vi.fn()};
}

const target = {id:"target",name:"",source:null,faceIndices:[0]};
const numbers = new Map([[target.id,25]]);

afterEach(() => vi.restoreAllMocks());

it("keeps the anchor pose, maps the crop to that pose, and preserves the four-column budget", () => {
  const context = canvasCalls();
  const anchor = view(80);
  const obscured = view(25);
  const probe = view(110,0,{review:true,rolledProbe:true});
  const atlas = detailAtlas([anchor,obscured,probe],[target],numbers,2,[],true);
  expect(atlas).toEqual({images:["1600x400"],visible:[[25]],numbers});
  expect(anchor.isolate).toHaveBeenCalledOnce();
  expect(probe.isolate).not.toHaveBeenCalled();
  expect(context.rotate).not.toHaveBeenCalled();
  expect(context.drawImage).toHaveBeenNthCalledWith(2,expect.any(HTMLCanvasElement),129,40,320,320,400,0,400,400);
  expect(context.strokeRect).toHaveBeenCalledWith(64.5,20,160,160);
  const [layer] = context.putImageData.mock.calls[0];
  const offset = (200*SIDE+250)*4;
  expect(Array.from(layer.data.subarray(offset-4,offset+4))).toEqual([200,200,200,200,12,200,174,255]);
});

it("uses the visible probe for an obscured target and rotates both context panes together", () => {
  const context = canvasCalls();
  const anchor = view(12);
  const probe = view(100,0,{review:true,rolledProbe:true});
  detailAtlas([anchor,probe],[target],numbers,2,[],true);
  expect(probe.isolate).toHaveBeenCalledOnce();
  expect(context.translate).toHaveBeenCalledWith(800,400);
  expect(context.rotate).toHaveBeenCalledWith(Math.PI);
  expect(context.drawImage).toHaveBeenNthCalledWith(1,expect.any(HTMLCanvasElement),400,0,400,400);
  expect(context.drawImage).toHaveBeenNthCalledWith(2,expect.any(HTMLCanvasElement),139,40,320,320,0,0,400,400);
  expect(context.strokeRect).toHaveBeenCalledWith(469.5,20,160,160);
});

it("defaults to the previous crop and most visible view for non-figure rows", () => {
  const context = canvasCalls();
  const anchor = view(80);
  const probe = view(100,0,{review:true,rolledProbe:true});
  detailAtlas([anchor,probe],[target],numbers,2);
  expect(probe.isolate).toHaveBeenCalledOnce();
  expect(context.rotate).not.toHaveBeenCalled();
  expect(context.strokeRect).not.toHaveBeenCalled();
  expect(context.drawImage).toHaveBeenNthCalledWith(2,expect.any(HTMLCanvasElement),227,127,145,145,400,0,400,400);
});
