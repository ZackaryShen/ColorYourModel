import type { Rgb } from "../../types/export";

export type Hsv = [hue: number, saturation: number, value: number];

export function parseColour(hex: string): Rgb {
  const rgb = parseInt(hex.replace(/^#/, ""), 16);
  return [rgb >> 16, (rgb >> 8) & 255, rgb & 255];
}

export function toHSV(rgb: Rgb, fallbackHue = 0): Hsv {
  const [r, g, b] = rgb;
  const max = Math.max(...rgb);
  const delta = max - Math.min(...rgb);
  if (!delta) return [fallbackHue, 0, max / 255 * 100];
  const sector = max === r ? (g - b) / delta : max === g ? (b - r) / delta + 2 : (r - g) / delta + 4;
  return [(sector * 60 + 360) % 360, delta / max * 100, max / 255 * 100];
}

export function toRGB([h, s, v]: Hsv): Rgb {
  const channel = (n: number) => {
    const k = (n + h / 60) % 6;
    return Math.round(255 * v / 100 * (1 - s / 100 * Math.max(0, Math.min(k, 4 - k, 1))));
  };
  return [channel(5), channel(3), channel(1)];
}
