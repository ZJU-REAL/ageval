import {
  formatDurationMs,
  type PaceDot,
  type PaceTone,
  type SuitePace,
} from "./suite-pace";

const MIN_GAP = 48;
const SCALE_MIN = 0.45;
const SCALE_MAX = 3.5;
const PAD_X = 20;
export const PLOT_SVG_HEIGHT = 132;
const PAD_T = 14;
const PAD_B = 10;
const PLOT_H = PLOT_SVG_HEIGHT - PAD_T - PAD_B;

export const TONE_DOT: Record<PaceTone, string> = {
  pass: "bg-nav-home",
  fail: "bg-error",
  error: "bg-warning",
  forecast: "border border-mute bg-canvas",
};

export type Placed = PaceDot & { x: number; y: number };

/** Even ticks in one unit, with the top a round step above the tallest task. */
function durationAxis(dataMaxMs: number): {
  top: number;
  step: number;
  ticks: number[];
} {
  const peak = Math.max(dataMaxMs, 1);
  const steps = [
    500, 1_000, 2_000, 5_000, 10_000, 15_000, 30_000, 60_000, 120_000, 300_000, 600_000,
    900_000, 1_800_000, 3_600_000, 7_200_000,
  ];
  let step = steps[steps.length - 1] ?? 60_000;
  let best = Infinity;
  for (const candidate of steps) {
    const intervals = Math.ceil(peak / candidate);
    if (intervals < 2 || intervals > 5) continue;
    const score = Math.abs(intervals - 4);
    if (score < best || (score === best && candidate > step)) {
      best = score;
      step = candidate;
    }
  }
  const top = Math.max(step, Math.ceil(peak / step) * step);
  const ticks: number[] = [];
  for (let value = 0; value <= top + step * 0.001; value += step) {
    ticks.push(Math.round(value));
  }
  return { top, step, ticks };
}

export function axisLabel(ms: number, stepMs: number): string {
  if (ms === 0) {
    if (stepMs >= 3_600_000) return "0h";
    if (stepMs >= 60_000) return "0m";
    if (stepMs >= 1_000) return "0s";
    return "0ms";
  }
  return formatDurationMs(ms);
}

export function toneLabel(tone: PaceTone): string {
  if (tone === "pass") return "Pass";
  if (tone === "fail") return "Fail";
  if (tone === "error") return "Error";
  return "Not started";
}

export function smoothPath(points: Placed[]): string {
  if (points.length < 2) return "";
  const start = points[0];
  if (!start) return "";
  let d = `M${start.x.toFixed(1)} ${start.y.toFixed(1)}`;
  for (let i = 0; i < points.length - 1; i += 1) {
    const p0 = points[i - 1] ?? points[i];
    const p1 = points[i];
    const p2 = points[i + 1];
    const p3 = points[i + 2] ?? p2;
    if (!p0 || !p1 || !p2 || !p3) continue;
    const c1x = p1.x + (p2.x - p0.x) / 6;
    const c1y = p1.y + (p2.y - p0.y) / 6;
    const c2x = p2.x - (p3.x - p1.x) / 6;
    const c2y = p2.y - (p3.y - p1.y) / 6;
    d += ` C${c1x.toFixed(1)} ${c1y.toFixed(1)}, ${c2x.toFixed(1)} ${c2y.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
  }
  return d;
}

function gapPx(prev: PaceDot, next: PaceDot, gapMs: number | null, scale: number): number {
  const min = MIN_GAP * scale;
  const max = min * 3;
  if (prev.finishedAt == null || next.finishedAt == null || gapMs == null || gapMs <= 0) {
    return min;
  }
  const dt = next.finishedAt - prev.finishedAt;
  if (dt <= 0) return min;
  return Math.max(min, Math.min(max, (dt / gapMs) * min));
}

export function yOf(ms: number, top: number): number {
  return PAD_T + PLOT_H - (ms / top) * PLOT_H;
}

export function placePaceMarks(
  pace: SuitePace,
  scale: number,
): {
  marks: Placed[];
  width: number;
  axis: { top: number; step: number; ticks: number[] };
} {
  const all = [...pace.dots, ...pace.forecast];
  const peak = Math.max(...all.map((dot) => dot.durationMs), 1);
  const axis = durationAxis(peak);
  let x = PAD_X;
  const marks: Placed[] = [];
  all.forEach((dot, index) => {
    const prev = all[index - 1];
    if (prev) x += gapPx(prev, dot, pace.gapMs, scale);
    marks.push({ ...dot, x, y: yOf(dot.durationMs, axis.top) });
  });
  return { marks, width: Math.max(x + PAD_X, PAD_X * 2), axis };
}

export function clampScale(value: number): number {
  return Math.min(SCALE_MAX, Math.max(SCALE_MIN, value));
}
