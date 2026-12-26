import { useEffect, useRef, useState } from "react";
import * as T from "three";
import { useAppStore } from "../../store/appStore";
import { WorkspaceIcon } from "../WorkspaceIcon";
import { useRegionCopy } from "../SegmentsPanel/regionCopy";
import { buildSubmarine, sampleColors } from "./submarine";
import "./welcome.css";

function Nautilus() {
  const ref = useRef<HTMLCanvasElement>(null);
  const motion = useAppStore(s => s.motionLevel);
  const quality = useAppStore(s => s.renderQuality);
  const played = useRef(false);
  const [unsupported, setUnsupported] = useState(false);
  useEffect(() => {
    if (unsupported) return;
    const canvas = ref.current!;
    let renderer: T.WebGLRenderer;
    try {
      renderer = new T.WebGLRenderer({ canvas, alpha: true, antialias: quality !== "economy" });
    } catch {
      setUnsupported(true);
      return;
    }
    renderer.setPixelRatio(Math.min(devicePixelRatio, quality === "economy" ? 1 : 2));
    renderer.shadowMap.enabled = quality !== "economy";
    renderer.shadowMap.type = T.PCFSoftShadowMap;
    const camera = new T.OrthographicCamera(-45,45,32,-32,.1,300);
    camera.position.z = 120;
    const scene = new T.Scene();
    const model = new T.Group();
    const phase = {value:0};
    const materials = sampleColors.map(() => {
      const material = new T.MeshStandardMaterial({roughness:.46, metalness:.04});
      material.onBeforeCompile = shader => {
        shader.uniforms.uBoundary = phase;
        shader.fragmentShader = "uniform float uBoundary;\n" + shader.fragmentShader.replace("#include <opaque_fragment>", `
          float rim = pow(1.0 - clamp(dot(normal,normalize(vViewPosition)), 0.0, 1.0), 3.0);
          outgoingLight = mix(outgoingLight,vec3(.08,.32,.39),rim*uBoundary);
          #include <opaque_fragment>
        `);
      };
      return material;
    });
    const parts = buildSubmarine();
    for (const {geometry,label} of parts) {
      const mesh = new T.Mesh(geometry,materials[label]);
      mesh.castShadow = mesh.receiveShadow = true;
      model.add(mesh);
    }
    const light = new T.DirectionalLight(0xfff5e4,2.3);
    light.position.set(-46,88,55);
    light.castShadow = true;
    light.shadow.mapSize.set(1024,1024);
    Object.assign(light.shadow.camera,{left:-50,right:50,top:50,bottom:-50,near:1,far:210});
    light.shadow.normalBias = .18;
    const edge = new T.DirectionalLight(0xe0f8ff,2.1);
    edge.position.set(36,26,-44);
    scene.add(model, new T.HemisphereLight(0xfffcf6,0xbac9de,1.7),light,edge);
    const ivory = new T.Color(0xeee9df);
    const swatches = sampleColors.map(hex => new T.Color(hex));
    const clamp = (x:number) => Math.min(1, Math.max(0,x));
    const media = matchMedia("(prefers-reduced-motion: reduce)");
    const animate = motion === "full" && !media.matches && !played.current;
    let frame = 0, first = 0;
    function draw(ms: number) {
      const settle = 1 - Math.pow(1-clamp(ms/2100),4);
      model.rotation.set(.25,-.91+.48*settle,.08);
      model.position.set(0,-6,0);
      model.scale.setScalar(.88+.12*settle);
      phase.value = Math.max(0,1-Math.abs(ms-540)/380);
      materials.forEach((mat,i) => {
        const p = clamp((ms-560-i*114)/380);
        mat.color.copy(ivory).lerp(swatches[i],p*p*(3-2*p));
        mat.emissive.setHex(0x905b28).multiplyScalar(.23*Math.max(0,1-Math.abs(ms-500-i*24)/190));
      });
      renderer.render(scene,camera);
    }
    const tick = (now:number) => {
      if (!first) first = now;
      draw(now-first);
      if (now-first < 2300) frame = requestAnimationFrame(tick);
      else played.current = true;
    };
    const finish = () => {
      cancelAnimationFrame(frame);
      played.current = true;
      draw(2400);
    };
    const resize = new ResizeObserver(() => {
      if (!canvas.clientHeight) return;
      renderer.setSize(canvas.clientWidth,canvas.clientHeight,false);
      const width = 32*canvas.clientWidth/canvas.clientHeight;
      camera.left = -width;
      camera.right = width;
      camera.updateProjectionMatrix();
      renderer.render(scene,camera);
    });
    resize.observe(canvas);
    if (animate) frame = requestAnimationFrame(tick);
    else finish();
    media.addEventListener("change",finish);
    window.addEventListener("pointerdown",finish,{once:true});
    window.addEventListener("keydown",finish,{once:true});
    return () => {
      cancelAnimationFrame(frame);
      resize.disconnect();
      media.removeEventListener("change",finish);
      window.removeEventListener("pointerdown",finish);
      window.removeEventListener("keydown",finish);
      materials.forEach(m => m.dispose());
      parts.forEach(p => p.geometry.dispose());
      light.shadow.dispose();
      renderer.dispose();
    };
  },[motion,quality,unsupported]);
  if (unsupported) return <WorkspaceIcon name="importMesh" size={48}/>;
  return <div className="nautilus"><canvas aria-hidden ref={ref}/></div>;
}

export function Welcome({ onImport, onExample }: {onImport?: () => void; onExample?: () => void}) {
  const copy = useRegionCopy();
  const zh = useAppStore(s => s.language === "zh");
  return <section className="studio-welcome">
    <Nautilus/>
    <h2>{copy.emptyHint}</h2>
    <p>STL · 3MF · OBJ · GLB · PLY</p>
    <div className="welcome-actions">
      {onImport && <button onClick={onImport}><WorkspaceIcon name="importMesh" size={17}/>{copy.import}</button>}
      {onExample && <button onClick={onExample}>{zh ? "试用示例" : "Try sample"}<WorkspaceIcon name="chevron" size={12}/></button>}
    </div>
  </section>;
}

export function RecentFiles({open}:{open:(path:string)=>void}) {
  const paths = useAppStore(s => s.recentFiles);
  const forget = useAppStore(s => s.forgetFile);
  const zh = useAppStore(s => s.language === "zh");
  if (!paths?.length) return null;
  return <section className="studio-recents"><h3>{zh ? "最近打开" : "Recent files"}</h3>
    {paths.map(path => {
      const name = path.split(/[\\/]/).pop()!;
      return <div key={path}>
        <button title={path} onClick={() => open(path)}><WorkspaceIcon name="history" size={14}/><span>{name}</span></button>
        <button title={zh ? "从列表移除" : "Remove from list"} aria-label={(zh ? "从列表移除 " : "Forget ")+name} onClick={() => forget(path)}><WorkspaceIcon name="close" size={13}/></button>
      </div>;
    })}
  </section>;
}
