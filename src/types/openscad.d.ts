declare module "openscad-wasm" {
  export function createOpenSCAD(options?: {
    print?(text: string): void;
    printErr?(text: string): void;
  }): Promise<{
    renderToStl(code: string): Promise<string>;
  }>;
}
