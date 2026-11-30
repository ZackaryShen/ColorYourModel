import * as T from "three";
import { BVHShaderGLSL, MeshBVH, MeshBVHUniformStruct } from "three-mesh-bvh";
import type { Params } from "./projection";

// Cast towards the projector from the actual fragment. Excluding the receiving
// triangle avoids the depth bias that leaks a decal through closely spaced walls.
const visibility = `
  ${BVHShaderGLSL.common_functions}
  ${BVHShaderGLSL.bvh_struct_definitions}
  ${BVHShaderGLSL.bvh_ray_functions}
  uniform BVH occluders;
  flat in uint receiver;

  bool obstructed(vec3 origin, vec3 direction) {
    uint stack[BVH_STACK_DEPTH];
    stack[0] = 0u;
    int top = 0;
    while (top >= 0) {
      uint node = stack[top--];
      float nearDistance;
      if (!intersectsBVHNodeBounds(origin, direction, occluders.bvhBounds, node, nearDistance)) continue;
      uvec2 info = uTexelFetch1D(occluders.bvhContents, node).xy;
      if ((info.x & 0xffff0000u) == 0u) {
        stack[++top] = node + 1u;
        stack[++top] = info.y;
        continue;
      }
      uint end = info.y + (info.x & 0xffffu);
      for (uint i = info.y; i < end; ++i) {
        uvec3 indices = uTexelFetch1D(occluders.index, i).xyz;
        uint face = indices.x / 3u;
        if (face == receiver) continue;
        vec3 a = texelFetch1D(occluders.position, indices.x).xyz;
        vec3 b = texelFetch1D(occluders.position, indices.y).xyz;
        vec3 c = texelFetch1D(occluders.position, indices.z).xyz;
        vec3 barycentric, normal;
        float distance, side;
        if (intersectsTriangle(origin, direction, a, b, c, barycentric, normal, distance, side) &&
            (distance > 0. || (distance == 0. && face < receiver))) return true;
      }
    }
    return false;
  }
`;

export function projectorMaterial() {
  return new T.ShaderMaterial({
    side: T.DoubleSide,
    vertexColors: true,
    uniforms: {
      image: { value: null },
      occluders: { value: new MeshBVHUniformStruct() },
      whole: { value: false },
      hasImage: { value: false },
      anchor: { value: new T.Vector3() },
      right: { value: new T.Vector3() },
      up: { value: new T.Vector3() },
      span: { value: new T.Vector2() },
      turning: { value: new T.Vector2() },
    },
    vertexShader: `
      varying vec3 p, n, viewNormal, base;
      #ifdef PROJECTOR_BVH
        flat out uint receiver;
      #endif
      void main() {
        p = position; n = normal; viewNormal = normalMatrix * normal; base = color;
        #ifdef PROJECTOR_BVH
          receiver = uint(gl_VertexID) / 3u;
        #endif
        gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.);
      }`,
    fragmentShader: `
      uniform sampler2D image;
      uniform bool whole, hasImage;
      uniform vec3 anchor, right, up;
      uniform vec2 span, turning;
      varying vec3 p, n, viewNormal, base;
      #ifdef PROJECTOR_BVH
        ${visibility}
      #endif

      vec4 texel(vec2 at) {
        vec4 c = texture2D(image, at);
        return vec4(c.rgb*c.a,c.a);
      }
      // Filter pre-multiplied linear samples, including across repeat seams.
      vec4 sampleInk(vec2 uv) {
        vec2 size = vec2(textureSize(image, 0));
        vec2 pixel = uv*size - .5;
        vec2 start = (floor(pixel)+.5)/size;
        vec2 blend = fract(pixel), stepUV = 1./size;
        vec4 a = mix(texel(start), texel(start+vec2(stepUV.x,0.)), blend.x);
        vec4 b = mix(texel(start+vec2(0.,stepUV.y)), texel(start+stepUV), blend.x);
        return mix(a,b,blend.y);
      }
      vec4 tile(vec2 coord) {
        vec2 uv = vec2(dot(turning, coord), turning.y*coord.x-turning.x*coord.y) / span;
        return sampleInk(uv);
      }
      void main() {
        vec3 normal = normalize(n);
        vec4 ink = vec4(0.);
        if (hasImage && whole) {
          vec3 w = abs(normal); w /= max(w.x+w.y+w.z, .00001);
          ink = w.x*tile(vec2(sign(normal.x)*p.y,p.z))
              + w.y*tile(vec2(-sign(normal.y)*p.x,p.z))
              + w.z*tile(vec2(sign(normal.z)*p.x,p.y));
        }
        #ifdef PROJECTOR_BVH
          else if (hasImage && dot(cross(right,up),normal) > 0.) {
            vec2 offset = vec2(dot(p-anchor,right),dot(p-anchor,up));
            vec2 uv = vec2(dot(turning,offset),turning.y*offset.x-turning.x*offset.y)/span + .5;
            if (all(greaterThanEqual(uv,vec2(0.))) && all(lessThanEqual(uv,vec2(1.))) &&
                !obstructed(p, cross(right,up))) ink = sampleInk(uv);
          }
        #endif
        vec3 rgb = base * (1.-ink.a) + ink.rgb;
        vec3 visibleNormal = gl_FrontFacing ? normalize(viewNormal) : -normalize(viewNormal);
        float light = .72 + .28 * max(0.,dot(visibleNormal,normalize(vec3(-.35,.55,.85))));
        gl_FragColor = vec4(rgb*light,1.);
        #include <colorspace_fragment>
      }`,
  });
}

export function setProjectionGeometry(
  material: T.ShaderMaterial,
  geometry: T.BufferGeometry,
  local: boolean,
) {
  const count = geometry.index?.count ?? geometry.getAttribute("position").count;
  const enabled = local && count > 0;
  const previous = material.defines.PROJECTOR_BVH === 1;
  const occluders: MeshBVHUniformStruct = material.uniforms.occluders.value;
  let tree: MeshBVH | null = null;
  if (enabled) {
    // Independent face corners retain the original ID through visibility filtering.
    // Keep the tree shallower than the shader traversal stack.
    const options = { indirect: true, maxDepth: 48 };
    tree = new MeshBVH(geometry, options);
    occluders.updateFrom(tree);
    material.defines.PROJECTOR_BVH = 1;
  } else {
    occluders.dispose();
    delete material.defines.PROJECTOR_BVH;
  }
  if (previous !== enabled) material.needsUpdate = true;
  return tree;
}

export function setProjectionUniforms(material: T.ShaderMaterial, params: Params, aspect: number) {
  const u = material.uniforms;
  u.whole.value = params.mode === "whole";
  u.anchor.value.fromArray(params.anchor);
  u.right.value.fromArray(params.right);
  u.up.value.fromArray(params.up);
  u.span.value.set(params.widthMm, params.widthMm / aspect);
  const angle = (params.rotationDeg * Math.PI) / 180;
  u.turning.value.set(Math.cos(angle), Math.sin(angle));
}
