import type { BoundingBox } from "../../types/mesh";

/** Sample a bounded number of low vertices to place a soft contact ellipse.
 * Plane XY maps to world X/-Z. The plane is below the lowest model vertex. */
export function studioGround({ min, max }: BoundingBox, vertices: ArrayLike<number>) {
  const x = (min[0] + max[0]) / 2;
  const y = (min[1] + max[1]) / 2;
  const height = max[2] - min[2];
  const span = Math.max(max[0] - min[0], max[1] - min[1], height * .25, .01);
  let left = Infinity, right = -Infinity, front = Infinity, back = -Infinity;
  const stride = 3 * Math.max(1, Math.ceil(vertices.length / (3 * 8192)));
  for (let i = 0; i < vertices.length; i += stride) {
    if (vertices[i + 2] > min[2] + height * .12) continue;
    left = Math.min(left, vertices[i]);
    right = Math.max(right, vertices[i]);
    front = Math.min(front, vertices[i + 1]);
    back = Math.max(back, vertices[i + 1]);
  }
  if (left > right) {
    [left, front] = min;
    [right, back] = max;
  }
  const center: [number, number, number] = [x, min[2] - .001 * span, -y];
  return {
    center, size: span * 3.2,
    contact: [(left + right) / 2 - x, (front + back) / 2 - y],
    radius: [Math.max((right - left) / 2, span * .09), Math.max((back - front) / 2, span * .09)],
    footprint: [Math.max((max[0] - min[0]) / 2, span * .15), Math.max((max[1] - min[1]) / 2, span * .15)],
  };
}

export const groundVertex = `
  varying vec2 point;
  void main() {
    point = position.xy;
    gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.);
  }`;

export const groundFragment = `
  varying vec2 point;
  uniform vec2 contact, radius, footprint;
  uniform float size, shade;
  uniform vec3 ink;
  float grid(vec2 p) {
    vec2 w = max(fwidth(p), vec2(.0001));
    vec2 d = abs(fract(p - .5) - .5) / w;
    return (1. - smoothstep(.05, .88, min(d.x,d.y))) * (1. - smoothstep(.18, .5, max(w.x, w.y)));
  }
  void main() {
    vec2 q = point / size;
    float lines = (.09 * grid(q * 32.) + .065 * grid(q * 8.)) * (1. - smoothstep(.06, .5, length(q)));
    vec2 feet = (point - contact) / radius;
    vec2 body = point / footprint - vec2(.08, .09);
    float shadow = shade * (.17 * exp(-1.3 * dot(feet,feet)) + .105 * exp(-.95 * dot(body,body)));
    gl_FragColor = vec4(mix(ink, vec3(.005,.009,.02), shadow / max(.001, shadow + lines)), lines + shadow);
    #include <colorspace_fragment>
  }`;
