import type { ReactNode } from "react";
import type { FeatureId } from "./copy";
import { DSH_WHALE_PATH } from "./dsh-whale";
import { assetPath } from "@/lib/shared";

export type BrandName =
  | "Claude Code"
  | "Codex"
  | "Pi"
  | "OpenCode"
  | "DSH"
  | "NOOA"
  | "mini-SWE-agent"
  | "E2B"
  | "Daytona"
  | "Docker";

export const MARQUEE_BRANDS: readonly BrandName[] = [
  "Claude Code",
  "Codex",
  "Pi",
  "OpenCode",
  "DSH",
  "NOOA",
  "mini-SWE-agent",
  "E2B",
  "Daytona",
  "Docker",
];

/** Inline brand marks using `currentColor` (or fixed brand color where appropriate). */
export function BrandMark({ name }: { name: BrandName }) {
  switch (name) {
    case "Codex":
      return (
        <svg aria-hidden="true" viewBox="0 0 24 24">
          <path
            d="M9.064 3.344a4.578 4.578 0 012.285-.312c1 .115 1.891.54 2.673 1.275.01.01.024.017.037.021a.09.09 0 00.043 0 4.55 4.55 0 013.046.275l.047.022.116.057a4.581 4.581 0 012.188 2.399c.209.51.313 1.041.315 1.595a4.24 4.24 0 01-.134 1.223.123.123 0 00.03.115c.594.607.988 1.33 1.183 2.17.289 1.425-.007 2.71-.887 3.854l-.136.166a4.548 4.548 0 01-2.201 1.388.123.123 0 00-.081.076c-.191.551-.383 1.023-.74 1.494-.9 1.187-2.222 1.846-3.711 1.838-1.187-.006-2.239-.44-3.157-1.302a.107.107 0 00-.105-.024c-.388.125-.78.143-1.204.138a4.441 4.441 0 01-1.945-.466 4.544 4.544 0 01-1.61-1.335c-.152-.202-.303-.392-.414-.617a5.81 5.81 0 01-.37-.961 4.582 4.582 0 01-.014-2.298.124.124 0 00.006-.056.085.085 0 00-.027-.048 4.467 4.467 0 01-1.034-1.651 3.896 3.896 0 01-.251-1.192 5.189 5.189 0 01.141-1.6c.337-1.112.982-1.985 1.933-2.618.212-.141.413-.251.601-.33.215-.089.43-.164.646-.227a.098.098 0 00.065-.066 4.51 4.51 0 01.829-1.615 4.535 4.535 0 011.837-1.388zm3.482 10.565a.637.637 0 000 1.272h3.636a.637.637 0 100-1.272h-3.636zM8.462 9.23a.637.637 0 00-1.106.631l1.272 2.224-1.266 2.136a.636.636 0 101.095.649l1.454-2.455a.636.636 0 00.005-.64L8.462 9.23z"
            fill="currentColor"
          />
        </svg>
      );
    case "Claude Code":
      return (
        <svg aria-hidden="true" viewBox="0 0 24 24">
          <path
            clipRule="evenodd"
            fillRule="evenodd"
            fill="currentColor"
            d="M20.998 10.949H24v3.102h-3v3.028h-1.487V20H18v-2.921h-1.487V20H15v-2.921H9V20H7.488v-2.921H6V20H4.487v-2.921H3V14.05H0V10.95h3V5h17.998v5.949zM6 10.949h1.488V8.102H6v2.847zm10.51 0H18V8.102h-1.49v2.847z"
          />
        </svg>
      );
    case "OpenCode":
      return (
        <svg aria-hidden="true" viewBox="0 0 24 24" fill="currentColor" fillRule="evenodd">
          <path d="M16 6H8v12h8V6zm4 16H4V2h16v20z" />
        </svg>
      );
    case "Pi":
      return (
        <svg aria-hidden="true" viewBox="0 0 24 24" fill="currentColor" fillRule="evenodd">
          <path clipRule="evenodd" d="M1 1h16.5v11H12v5.5H6.5V23H1V1zm5.5 5.5V12H12V6.5H6.5z" />
          <path d="M17.5 12H23v11h-5.5V12z" />
        </svg>
      );
    case "DSH":
      return (
        <svg aria-hidden="true" viewBox="0 0 512 509.64">
          <path fill="currentColor" fillRule="nonzero" d={DSH_WHALE_PATH} />
        </svg>
      );
    case "Docker":
      return (
        <svg aria-hidden="true" viewBox="0 0 24 24">
          <path
            fill="currentColor"
            d="M13.983 11.078h2.119a.186.186 0 00.186-.185V9.006a.186.186 0 00-.186-.186h-2.119a.185.185 0 00-.185.185v1.888c0 .102.083.185.185.185m-2.954-5.43h2.118a.186.186 0 00.186-.186V3.574a.186.186 0 00-.186-.185h-2.118a.185.185 0 00-.185.185v1.888c0 .102.082.185.185.185m0 2.716h2.118a.187.187 0 00.186-.186V6.29a.186.186 0 00-.186-.185h-2.118a.185.185 0 00-.185.185v1.887c0 .102.082.185.185.186m-2.93 0h2.12a.186.186 0 00.184-.186V6.29a.185.185 0 00-.185-.185H8.1a.185.185 0 00-.185.185v1.887c0 .102.083.185.185.186m-2.964 0h2.119a.186.186 0 00.185-.186V6.29a.185.185 0 00-.185-.185H5.136a.186.186 0 00-.186.185v1.887c0 .102.084.185.186.186m5.893 2.715h2.118a.186.186 0 00.186-.185V9.006a.186.186 0 00-.186-.186h-2.118a.185.185 0 00-.185.185v1.888c0 .102.082.185.185.185m-2.93 0h2.12a.185.185 0 00.184-.185V9.006a.185.185 0 00-.184-.186h-2.12a.185.185 0 00-.184.185v1.888c0 .102.083.185.185.185m-2.964 0h2.119a.185.185 0 00.185-.185V9.006a.185.185 0 00-.184-.186h-2.12a.186.186 0 00-.186.186v1.887c0 .102.084.185.186.185m-2.92 0h2.12a.185.185 0 00.184-.185V9.006a.185.185 0 00-.184-.186h-2.12a.185.185 0 00-.184.185v1.888c0 .102.082.185.185.185M23.763 9.89c-.065-.051-.672-.51-1.954-.51-.338.001-.676.03-1.01.087-.248-1.7-1.653-2.53-1.716-2.566l-.344-.199-.226.327c-.284.438-.49.922-.612 1.43-.23.97-.09 1.882.403 2.661-.595.332-1.55.413-1.744.42H.751a.751.751 0 00-.75.748 11.376 11.376 0 00.692 4.062c.545 1.428 1.355 2.48 2.41 3.124 1.18.723 3.1 1.137 5.275 1.137.983.003 1.963-.086 2.93-.266a12.248 12.248 0 003.823-1.389c.98-.567 1.86-1.288 2.61-2.136 1.252-1.418 1.998-2.997 2.553-4.4h.221c1.372 0 2.215-.549 2.68-1.009.309-.293.55-.65.707-1.046l.098-.288Z"
          />
        </svg>
      );
    case "E2B":
      return (
        <svg aria-hidden="true" viewBox="0 0 20.4 18">
          <path
            d="M20.2235 0V4.67645H5.49328C5.04263 4.67661 4.67645 5.0426 4.67645 5.49328V5.84494C4.67645 6.29563 5.04263 6.66161 5.49328 6.66178H20.2235V11.3382H5.49328C5.04263 11.3384 4.67645 11.7044 4.67645 12.1551V12.5067C4.67657 12.9573 5.04271 13.3222 5.49328 13.3223H20.2235V18H3.12668C1.39998 17.9996 1.98414e-05 16.5989 0 14.8721V3.12668C0.000280465 1.40008 1.40013 0.000432767 3.12668 0H20.2235Z"
            fill="currentColor"
          />
        </svg>
      );
    case "Daytona":
      return (
        <svg aria-hidden="true" viewBox="0 0 275 287" fill="none">
          <path d="M14.5584 193.736H114.275V227.925H14.5584V193.736Z" fill="currentColor" />
          <path d="M148.464 74.076H262.426V108.265H148.464V74.076Z" fill="currentColor" />
          <path
            d="M88.6338 84.6127L173.246 0L197.422 24.175L112.809 108.788L88.6338 84.6127Z"
            fill="currentColor"
          />
          <path
            d="M89.157 170.084L24.175 105.102L0 129.277L64.9819 194.259L89.157 170.084Z"
            fill="currentColor"
          />
          <path
            d="M174.629 217.911L106.133 286.407L81.9577 262.232L150.454 193.736L174.629 217.911Z"
            fill="currentColor"
          />
          <path
            d="M174.106 132.44L250.66 208.994L274.835 184.819L198.281 108.265L174.106 132.44Z"
            fill="currentColor"
          />
          <path d="M88.6338 48.434V131.057H54.4451L54.4451 48.434H88.6338Z" fill="currentColor" />
          <path d="M208.294 168.094V270.66H174.106V168.094H208.294Z" fill="currentColor" />
        </svg>
      );
    case "NOOA":
      return (
        <svg aria-hidden="true" viewBox="0 0 24 24">
          <path
            d="M10.212 8.976V7.62c.127-.01.256-.017.388-.021 3.596-.117 5.957 3.184 5.957 3.184s-2.548 3.647-5.282 3.647a3.227 3.227 0 01-1.063-.175v-4.109c1.4.174 1.681.812 2.523 2.258l1.873-1.627a4.905 4.905 0 00-3.67-1.846 6.594 6.594 0 00-.729.044m0-4.476v2.025c.13-.01.259-.019.388-.024 5.002-.174 8.261 4.226 8.261 4.226s-3.743 4.69-7.643 4.69c-.338 0-.675-.031-1.007-.092v1.25c.278.038.558.057.838.057 3.629 0 6.253-1.91 8.794-4.169.421.347 2.146 1.193 2.501 1.564-2.416 2.083-8.048 3.763-11.24 3.763-.308 0-.603-.02-.894-.048V19.5H24v-15H10.21zm0 9.756v1.068c-3.356-.616-4.287-4.21-4.287-4.21a7.173 7.173 0 014.287-2.138v1.172h-.005a3.182 3.182 0 00-2.502 1.178s.615 2.276 2.507 2.931m-5.961-3.3c1.436-1.935 3.604-3.148 5.961-3.336V6.523C5.81 6.887 2 10.723 2 10.723s2.158 6.427 8.21 7.015v-1.166C5.77 16 4.25 10.958 4.25 10.958h-.002z"
            fill="#74B71B"
            fillRule="nonzero"
          />
        </svg>
      );
    case "mini-SWE-agent":
      return (
        <img
          src={assetPath("/images/harness/miniswe.svg")}
          alt=""
          width={24}
          height={24}
          draggable={false}
          className="fn-brand-img"
        />
      );
  }
}

export type FeatureMeta = {
  sketchIndex: number;
  left: string | readonly BrandName[];
  right: string | readonly BrandName[];
  stampColor: string;
  pixelPath: string;
};

/** Same 10-card sketch, annotation, stamp ink, and 12x12 pixel icon set as prototype 05. */
export const FEATURE_META: Record<FeatureId, FeatureMeta> = {
  automation: {
    sketchIndex: 0,
    left: "Skills",
    right: "Log",
    stampColor: "#b4542b",
    pixelPath:
      "M7 0h4v1h-1v2H9v1h3v2h-1v1h-1v1H9v1H8v1H7v1H6v1H5v-2h1V8h1V7H4V5h1V3h1V1h1ZM0 2h4v1H0ZM0 5h3v1H0ZM0 8h5v1H0Z",
  },
  recovery: {
    sketchIndex: 1,
    left: "Save",
    right: "Restore",
    stampColor: "#ad4850",
    pixelPath: "M1 1h2V0h4v1h2v1h2v6H8V7H6V6H3v6H1Z",
  },
  branching: {
    sketchIndex: 2,
    left: "Model A",
    right: "Model B",
    stampColor: "#337d75",
    pixelPath:
      "M1 0h4v4H4v3h2V6h2V5h1V4H8V0h4v4h-1v2h-1v1H9v1H7v1H5v3H1V8h1V4H1ZM2 1v2h2V1ZM9 1v2h2V1ZM2 9v2h2V9Z",
  },
  replay: {
    sketchIndex: 3,
    left: "Record",
    right: "Replay",
    stampColor: "#5968a0",
    pixelPath:
      "M0 1h1v2h1V2h1V1h1V0h5v1h1v1h1v2h1v4h-1v2h-1v1H9v1H4v-1H2v-1H1V8h2v1h1v1h5V9h1V3H9V2H5v1H4v1h1v1H0ZM5 4h1v1h2v1h1v1H8v1H6v1H5Z",
  },
  grading: {
    sketchIndex: 4,
    left: "Output",
    right: "Verdict",
    stampColor: "#a76824",
    pixelPath:
      "M4 0h4v1h3v11H1V1h3ZM4 2v1h4V2ZM2 3v8h8V3H9v1H3V3ZM3 7h1v1h1V7h1V6h1V5h2v2H8v1H7v1H6v1H5V9H4V8H3Z",
  },
  sharing: {
    sketchIndex: 5,
    left: "Dataset",
    right: "Hub",
    stampColor: "#80609b",
    pixelPath:
      "M8 0h4v4H8V3H7v1H5v1H4v2h1v1h2v1h1V8h4v4H8v-1H7v-1H5V9H3V8H0V4h3V3h2V2h2V1h1Z",
  },
  plugins: {
    sketchIndex: 6,
    left: "Model",
    right: ["Claude Code", "Codex", "OpenCode"],
    stampColor: "#49699e",
    pixelPath: "M3 0h2v3h2V0h2v3h2v2h-1v2H9v1H8v1H7v3H5V9H4V8H3V7H2V5H1V3h2ZM3 5v1h6V5Z",
  },
  environments: {
    sketchIndex: 7,
    left: "Local",
    right: ["Docker", "E2B", "Daytona"],
    stampColor: "#ae623b",
    pixelPath:
      "M5 0h2v1h2v1h2v1h1v6h-2v1H8v1H7v1H5v-1H4v-1H2V9H0V3h1V2h2V1h2ZM2 4v4h2v1h1V5H4V4ZM7 5v4h1V8h2V4H8v1Z",
  },
  "config-lock": {
    sketchIndex: 8,
    left: "Profile",
    right: "Lock",
    stampColor: "#287869",
    pixelPath: "M4 0h4v1h1v1h1v3h1v7H1V5h1V2h1V1h1ZM4 2v3h4V2ZM5 7v3h2V7Z",
  },
  archive: {
    sketchIndex: 9,
    left: "Trace",
    right: "Viewer",
    stampColor: "#45668a",
    pixelPath: "M0 1h12v4h-1v6H1V5H0ZM2 3v1h8V3ZM4 6v2h4V6Z",
  },
};

export function SketchSvgDefs() {
  return (
    <svg aria-hidden="true" width="0" height="0" className="fn-svg-defs">
      <defs>
        <pattern
          id="fn-hatch"
          width="4"
          height="4"
          patternUnits="userSpaceOnUse"
          patternTransform="rotate(29)"
        >
          <path d="M0 0V4" stroke="var(--pen)" strokeWidth="1.05" />
        </pattern>
        <filter
          id="fn-graphite"
          x="-10%"
          y="-10%"
          width="120%"
          height="120%"
          colorInterpolationFilters="sRGB"
        >
          <feTurbulence
            type="fractalNoise"
            baseFrequency=".066"
            numOctaves="3"
            seed="7"
            result="fibres"
          />
          <feDisplacementMap
            in="SourceGraphic"
            in2="fibres"
            scale="1.5"
            xChannelSelector="R"
            yChannelSelector="G"
          />
        </filter>
      </defs>
    </svg>
  );
}

const PEN = "var(--pen)";
const OUTER_PEN = "var(--outer-pen, var(--pen))";
const SURFACE = "var(--surface, var(--wash))";
const GOLD = "var(--gold)";
const GREEN = "var(--aqua)";
const BLUE = "var(--indigo)";
const RUST = "var(--red)";
const GREY = "var(--shade)";

function Glint({ x, y, size = 1 }: { x: number; y: number; size?: number }) {
  return (
    <g transform={`translate(${x} ${y}) scale(${size})`}>
      <path d="M0 -9Q1 -1 7 0Q1 1 0 9Q-1 1 -7 0Q-1 -1 0 -9Z" fill={GOLD} strokeWidth={1.4} />
    </g>
  );
}

function Ticks({ x, y, n, space = 4 }: { x: number; y: number; n: number; space?: number }) {
  return (
    <>
      {Array.from({ length: n }, (_, i) => (
        <path key={i} d={`M${x + i * space} ${y}l-3 5`} fill="none" strokeWidth={1.1} />
      ))}
    </>
  );
}

function Pin({ x, y, fill }: { x: number; y: number; fill: string }) {
  return (
    <g transform={`translate(${x} ${y})`}>
      <ellipse cx={0} cy={0} rx={5} ry={5} fill={fill} strokeWidth={1.8} />
      <ellipse cx={0} cy={0} rx={1.3} ry={1.3} fill={PEN} strokeWidth={0} />
    </g>
  );
}

function OwlEye({ x }: { x: number }) {
  return (
    <>
      <ellipse cx={x} cy={74} rx={21.5} ry={23} fill={SURFACE} strokeWidth={1.8} />
      <ellipse cx={x + 1} cy={74} rx={13.5} ry={15} fill={GREEN} strokeWidth={1.45} />
      <ellipse cx={x + 2} cy={74} rx={9.3} ry={11.8} fill={PEN} strokeWidth={1.8} />
      <ellipse cx={x + 5} cy={69} rx={3.8} ry={4} fill={SURFACE} strokeWidth={0} />
      <ellipse cx={x} cy={79} rx={1.5} ry={1.6} fill={SURFACE} strokeWidth={0} />
    </>
  );
}

function renderSketchBody(index: number, hatchId: string): ReactNode {
  const hatch = `url(#${hatchId})`;
  switch (index) {
    case 0: // Surveyor owl with map
      return (
        <>
          <path d="M49 104Q52 138 73 143L93 150 117 141Q133 134 129 95Z" fill={GREEN} strokeWidth={1.9} />
          <path d="M66 129Q63 111 90 104Q119 106 115 133L92 146Z" fill={SURFACE} strokeWidth={1.9} />
          <path d="M60 112Q73 107 61 130L46 139Q35 124 46 103Z" fill={BLUE} strokeWidth={1.9} />
          <path
            d="M118 100Q145 96 157 115L150 114L154 121L145 118L147 124Q124 121 118 112Z"
            fill={GREEN}
            strokeWidth={1.9}
          />
          <path
            d="M38 34Q52 46 69 42Q85 37 92 41Q109 35 124 41L145 28Q143 48 137 56Q151 77 137 96Q121 115 90 112Q54 115 42 98Q30 84 42 58Z"
            fill={GREEN}
            strokeWidth={2.5}
          />
          <path d="M41 45L55 54L45 58ZM136 43L131 55L122 51" fill={hatch} strokeWidth={1.1} />
          <path
            d="M45 81Q38 56 59 49Q80 44 90 61Q111 36 130 56Q151 83 122 99Q106 104 91 109Q41 101 45 81Z"
            fill={SURFACE}
            strokeWidth={1.5}
          />
          <OwlEye x={67} />
          <OwlEye x={114} />
          <path d="M86 86Q90 82 96 86L91 96Z" fill={GOLD} strokeWidth={1.9} />
          <path
            d="M50 90l-2 4m6-3-2 5m79-5 1 4m-5-3 1 5M80 45l4 5 3-6m6-1 3 4 4-6"
            fill="none"
            strokeWidth={1.1}
          />
          <path d="M48 102Q84 113 128 100L127 111Q93 126 49 113Z" fill={RUST} strokeWidth={1.9} />
          <path
            d="M123 103Q147 88 166 92L159 99L166 105Q151 102 135 110L151 119 141 126Q127 123 120 111Z"
            fill={RUST}
            strokeWidth={1.9}
          />
          <path
            d="M124 109Q138 98 155 98M124 110l14 7M52 110Q90 120 112 109"
            fill="none"
            strokeWidth={1.1}
          />
          <path
            d="M34 122L63 116L92 125L127 114L132 151L99 160L64 152L34 161Z"
            fill={SURFACE}
            strokeWidth={1.9}
          />
          <path d="M63 116L92 125L99 160L64 152Z" fill={GOLD} strokeWidth={1.3} />
          <path
            d="M36 144l10-11 7 5 6-7M104 141l9-12 7 7 7-4M41 154Q53 138 69 143"
            fill="none"
            strokeWidth={1.1}
          />
          <path d="M70 143Q102 152 106 132" fill="none" strokeWidth={1.3} strokeDasharray="3 3" />
          <Pin x={107} y={131} fill={RUST} />
          <path d="M53 111Q28 116 39 140Q54 136 60 121Z" fill={GREEN} strokeWidth={1.9} />
          <path d="M43 128l4-4m-3 9 6-5" fill="none" strokeWidth={1.1} />
          <path d="M61 156q3-9 8 0q4-9 7 1M102 158q4-11 8-1q3-10 7-2" fill={GOLD} strokeWidth={1.9} />
          <path d="M58 42Q58 18 81 19Q104 15 116 39Q85 32 58 42Z" fill={GOLD} strokeWidth={1.9} />
          <path d="M54 42Q77 30 115 36L119 42Q82 37 54 48Z" fill={GOLD} strokeWidth={1.9} />
          <path d="M72 36Q72 20 83 19Q94 23 95 35" fill="none" strokeWidth={1.1} />
          <ellipse cx={84} cy={20} rx={5} ry={2.8} fill={RUST} strokeWidth={1.8} />
          <Ticks x={62} y={38} n={3} space={3} />
          <Glint x={24} y={75} size={0.76} />
          <Glint x={151} y={55} size={0.58} />
        </>
      );
    case 1: // Alpine checkpoints
      return (
        <>
          <path d="M13 137L50 74L64 87L102 35L164 136L87 150Z" fill={SURFACE} strokeWidth={1.9} />
          <path d="M102 35L100 80L112 95L107 110L131 140L164 136Z" fill={BLUE} strokeWidth={1.9} />
          <path d="M13 137L50 74L41 109L51 109L45 138Z" fill={hatch} strokeWidth={1.1} />
          <path
            d="M13 137L40 117L60 123L96 109L109 123L131 114L164 136L87 150Z"
            fill={GREEN}
            strokeWidth={1.9}
          />
          <path
            d="M64 87L83 75L88 84L101 70L112 78L121 65M50 74L53 88L64 87"
            fill="none"
            strokeWidth={1.9}
          />
          <path
            d="M102 36L100 9M101 10Q114 3 130 13L123 18L132 25L102 23"
            fill={RUST}
            strokeWidth={1.9}
          />
          <path
            d="M74 91L56 111L65 109M103 82L122 104L117 104L129 115M106 88L115 102M138 132l12-1"
            fill="none"
            strokeWidth={1.1}
          />
          <path
            d="M45 136Q87 122 89 113T83 96Q78 91 93 82L101 57"
            fill="none"
            strokeWidth={2.4}
            strokeDasharray="3 5"
          />
          <Pin x={47} y={135} fill={SURFACE} />
          <Pin x={88} y={112} fill={GOLD} />
          <Pin x={93} y={81} fill={RUST} />
          <Glint x={62} y={41} />
          <path d="M17 66Q13 58 24 58Q27 43 40 55Q49 56 47 63Z" fill={SURFACE} strokeWidth={1.4} />
          <Ticks x={117} y={82} n={3} space={3} />
        </>
      );
    case 2: // Model fork signpost
      return (
        <>
          <path d="M47 149Q86 136 130 148Q102 159 43 155Z" fill={hatch} strokeWidth={1.1} />
          <path d="M81 147L77 22L91 17L100 147Z" fill={GOLD} strokeWidth={1.9} />
          <path d="M82 30L87 102M85 118L89 142M92 106L96 139" fill="none" strokeWidth={1.1} />
          <path d="M39 50L130 27L158 38L142 59L48 80Z" fill={GREEN} strokeWidth={1.9} />
          <path d="M41 76L137 101L130 131L37 108L18 86Z" fill={RUST} strokeWidth={1.9} />
          <path
            d="M52 75L140 54L152 41M24 91L42 104L128 126M55 54l20-5M44 84l21 6"
            fill="none"
            strokeWidth={1.1}
          />
          <path d="M105 49l22-6m-9-5 9 5-6 9M66 99l-21-6m9-4-9 4 6 9" fill="none" strokeWidth={3} />
          <ellipse cx={86} cy={55} rx={3} ry={3} fill={SURFACE} strokeWidth={1.8} />
          <ellipse cx={90} cy={104} rx={3} ry={3} fill={SURFACE} strokeWidth={1.8} />
          <path
            d="M59 149L50 134L65 144Q66 133 71 130L72 147M112 148l5-11 2 8 11-4"
            fill={GREEN}
            strokeWidth={1.9}
          />
          <Glint x={36} y={32} />
          <Glint x={148} y={82} size={0.75} />
        </>
      );
    case 3: // Recorded terminal cassette
      return (
        <>
          <g transform="rotate(-10 90 92)">
            <path d="M23 47L148 43L157 52L157 135L149 142L26 144L18 137V55Z" fill={GREY} strokeWidth={1.9} />
            <path d="M18 52L24 44H145L151 51V132L146 137H24L18 131Z" fill={BLUE} strokeWidth={1.9} />
            <path d="M30 56H139V113H30Z" fill={SURFACE} strokeWidth={1.9} />
            <path d="M49 87H121V103H49Z" fill={GREY} strokeWidth={1.9} />
            {[53, 116].map((x) => (
              <g key={x}>
                <ellipse cx={x} cy={91} rx={14} ry={14} fill={GOLD} strokeWidth={1.8} />
                <ellipse cx={x} cy={91} rx={8} ry={8} fill={SURFACE} strokeWidth={1.8} />
                {Array.from({ length: 6 }, (_, j) => (
                  <g key={j} transform={`rotate(${j * 60} ${x} 91)`}>
                    <path d={`M${x} 83v3`} fill="none" strokeWidth={1.1} />
                  </g>
                ))}
              </g>
            ))}
            <path d="M42 137L50 119L119 119L128 137Z" fill={SURFACE} strokeWidth={1.9} />
            <path d="M39 64H126M39 70H100M54 132l3-7h56l2 7" fill="none" strokeWidth={1.1} />
            {[29, 140].map((x) => (
              <ellipse key={x} cx={x} cy={126} rx={2} ry={2} fill={PEN} strokeWidth={1.8} />
            ))}
          </g>
          <path d="M52 34Q85 0 126 26L119 11M126 26L109 28" fill="none" stroke={OUTER_PEN} strokeWidth={3} />
          <Glint x={23} y={33} size={0.7} />
        </>
      );
    case 4: // Scoring sheet
    case 8: // Locked configuration
      return (
        <>
          <g transform={index === 8 ? "rotate(-8 88 89)" : "rotate(9 88 89)"}>
            <path d="M44 23H137V153L39 156Z" fill={index === 8 ? BLUE : GREEN} strokeWidth={1.9} />
            <path d="M39 21H131L133 148H34Z" fill={SURFACE} strokeWidth={1.9} />
            <path d="M64 33V16H74Q80 1 91 16H103V32Z" fill={GREY} strokeWidth={1.9} />
            <ellipse cx={82} cy={16} rx={2.6} ry={2.6} fill={SURFACE} strokeWidth={1.8} />
            {[0, 1, 2].map((i) => (
              <g key={i} transform={`translate(49 ${50 + i * 25})`}>
                <path d="M0 1H12V13H0Z" fill={SURFACE} strokeWidth={1.45} />
                <path d="M2 4l5 5 10-14" fill="none" strokeWidth={2.6} />
                <path d="M24 2h42M24 9h33" fill="none" strokeWidth={1.1} />
              </g>
            ))}
            <Ticks x={48} y={132} n={8} />
          </g>
          {index === 8 ? (
            <g transform="rotate(-9 128 119)">
              <path
                d="M108 116V97C108 65 149 65 149 97V116H140V98C140 79 117 80 117 98V116Z"
                fill={GREY}
                strokeWidth={1.9}
              />
              <path d="M101 108H156V149H101Z" fill={GOLD} strokeWidth={1.9} />
              <ellipse cx={128} cy={124} rx={4} ry={4} fill={PEN} strokeWidth={1.8} />
              <path d="M128 127v10" fill="none" strokeWidth={3} />
              <Ticks x={109} y={140} n={4} />
            </g>
          ) : (
            <>
              <path d="M114 126l-4 34 13-6 10 8 5-36Z" fill={RUST} strokeWidth={1.9} />
              <ellipse cx={126} cy={119} rx={22} ry={22} fill={GOLD} strokeWidth={1.8} />
              <ellipse cx={126} cy={119} rx={16} ry={16} fill={SURFACE} strokeWidth={1.8} />
              <path d="M115 119l7 7 14-16" fill="none" strokeWidth={3.5} />
            </>
          )}
          <Glint x={148} y={42} size={0.86} />
        </>
      );
    case 5: // Dataset archive box
    case 9: // Evidence archive with magnifier
      return (
        <>
          <g transform={index === 9 ? "rotate(4 90 90)" : "rotate(-9 90 90)"}>
            <path d="M23 42L115 29L153 49V135L61 155L22 136Z" fill={GOLD} strokeWidth={1.9} />
            <path d="M29 45L26 29L92 19L109 30L139 26L136 67L35 79Z" fill={SURFACE} strokeWidth={1.9} />
            <path d="M42 65L49 38L150 47L147 112Z" fill={GREY} strokeWidth={1.9} />
            <path d="M30 59L116 47L138 91L37 91Z" fill={SURFACE} strokeWidth={1.9} />
            <path d="M44 65l56-9M43 70l64-10M73 39l28-3" fill="none" strokeWidth={1.1} />
            <path d="M20 53L61 74V155L20 136Z" fill={index === 9 ? BLUE : RUST} strokeWidth={1.9} />
            <path d="M61 74L158 58L151 137L61 155Z" fill={index === 9 ? GREEN : GOLD} strokeWidth={1.9} />
            <path d="M84 88L133 79L131 102L83 110Z" fill={SURFACE} strokeWidth={1.9} />
            <path
              d="M91 95L123 89M91 101l22-4M27 62l26 14M68 149l75-15"
              fill="none"
              strokeWidth={1.1}
            />
            <Ticks x={29} y={124} n={6} />
            <ellipse cx={104} cy={123} rx={9} ry={7} fill={SURFACE} strokeWidth={1.8} />
            <ellipse cx={104} cy={123} rx={4} ry={3} fill={GREY} strokeWidth={1.8} />
          </g>
          <Glint x={151} y={26} />
          {index === 9 ? (
            <>
              <path d="M134 124l23 27 8-7-24-27Z" fill={RUST} strokeWidth={1.9} />
              <ellipse cx={122} cy={105} rx={27} ry={27} fill={GREEN} strokeWidth={1.8} />
              <ellipse cx={122} cy={105} rx={21} ry={21} fill={SURFACE} strokeWidth={1.8} />
              <path d="M107 109l8-10 8 7 11-13M109 115h25" fill="none" strokeWidth={1.1} />
              <Ticks x={126} y={118} n={2} />
            </>
          ) : null}
        </>
      );
    case 6: // Agent robot module
      return (
        <>
          <g transform="rotate(-8 90 90)">
            <path
              d="M48 43Q24 39 27 71L30 112Q31 126 51 129L129 131Q149 131 150 108L151 64Q150 45 127 43Z"
              fill={GREEN}
              strokeWidth={1.9}
            />
            <path d="M48 43Q36 46 37 71L38 109Q37 124 53 128" fill="none" strokeWidth={1.9} />
            <path d="M80 42V25L104 20" fill="none" stroke={OUTER_PEN} strokeWidth={1.9} />
            <ellipse cx={107} cy={19} rx={8} ry={8} fill={RUST} strokeWidth={1.8} />
            <path
              d="M50 60Q50 54 62 54H120Q137 53 137 67V86Q137 95 125 96H64Q50 95 50 83Z"
              fill={SURFACE}
              strokeWidth={1.9}
            />
            <ellipse cx={74} cy={74} rx={8} ry={11} fill={PEN} strokeWidth={1.8} />
            <ellipse cx={113} cy={74} rx={8} ry={11} fill={PEN} strokeWidth={1.8} />
            <ellipse cx={77} cy={70} rx={3} ry={4} fill={SURFACE} strokeWidth={0} />
            <ellipse cx={116} cy={70} rx={3} ry={4} fill={SURFACE} strokeWidth={0} />
            <path d="M88 83l6-5 6 5-6 7Z" fill={GOLD} strokeWidth={1.9} />
            <path
              d="M27 64Q13 62 15 78V94L28 99ZM151 65L161 67V95L149 98ZM56 118V105H123V118Z"
              fill={GOLD}
              strokeWidth={1.9}
            />
            {Array.from({ length: 6 }, (_, i) => (
              <path key={i} d={`M${66 + i * 9} 108v7`} fill="none" strokeWidth={1.1} />
            ))}
            <path d="M44 131V143H68V131M110 131V143H133V129" fill={GREY} strokeWidth={1.9} />
          </g>
          <Glint x={37} y={27} size={0.86} />
          <Glint x={151} y={35} size={0.7} />
        </>
      );
    case 7: // Sandbox container
      return (
        <>
          <path d="M26 56L87 26L156 54L154 121L87 153L25 125Z" fill={SURFACE} strokeWidth={1.9} />
          <path d="M25 56L88 82L87 153L25 125Z" fill={GREEN} strokeWidth={1.9} />
          <path d="M88 82L156 54L154 121L87 153Z" fill={BLUE} strokeWidth={1.9} />
          <path d="M31 65L81 86L80 143L31 121ZM95 88L150 63L149 117L94 143Z" fill="none" strokeWidth={1.1} />
          {Array.from({ length: 5 }, (_, i) => (
            <path
              key={i}
              d={`M${38 + i * 9} ${76 + i * 3.7}v36M${103 + i * 9} ${93 - i * 4}v37`}
              fill="none"
              strokeWidth={1.1}
            />
          ))}
          <path d="M51 44L117 70L131 64L67 36Z" fill={GOLD} strokeWidth={1.9} />
          <path d="M117 70v19l7-7 7 2V64Z" fill={RUST} strokeWidth={1.9} />
          <Glint x={36} y={30} />
          <Glint x={141} y={30} size={0.75} />
        </>
      );
    default:
      return null;
  }
}

export function SketchIllustration({
  index,
  defsPrefix = "fn",
  inlineDefs = false,
}: {
  index: number;
  defsPrefix?: string;
  inlineDefs?: boolean;
}) {
  const hatchId = `${defsPrefix}-hatch`;
  const filterId = `${defsPrefix}-graphite`;
  return (
    <svg
      className="fn-sketch"
      aria-hidden="true"
      viewBox="0 0 180 176"
      stroke="var(--pen)"
      strokeLinejoin="round"
      strokeLinecap="round"
    >
      {inlineDefs ? (
        <defs>
          <pattern
            id={hatchId}
            width="4"
            height="4"
            patternUnits="userSpaceOnUse"
            patternTransform="rotate(29)"
          >
            <path d="M0 0V4" stroke="var(--pen)" strokeWidth="1.05" />
          </pattern>
          <filter
            id={filterId}
            x="-10%"
            y="-10%"
            width="120%"
            height="120%"
            colorInterpolationFilters="sRGB"
          >
            <feTurbulence
              type="fractalNoise"
              baseFrequency=".066"
              numOctaves="3"
              seed="7"
              result="fibres"
            />
            <feDisplacementMap
              in="SourceGraphic"
              in2="fibres"
              scale="1.5"
              xChannelSelector="R"
              yChannelSelector="G"
            />
          </filter>
        </defs>
      ) : null}
      <g filter={`url(#${filterId})`}>{renderSketchBody(index, hatchId)}</g>
    </svg>
  );
}

export function PixelStamp({ id }: { id: FeatureId }) {
  const meta = FEATURE_META[id];
  return (
    <span
      className="fn-stamp"
      aria-hidden="true"
      style={{ backgroundColor: meta.stampColor }}
    >
      <svg viewBox="0 0 12 12">
        <path fillRule="evenodd" fill="white" d={meta.pixelPath} />
      </svg>
    </span>
  );
}

export function CardAnnotation({ label }: { label: string | readonly BrandName[] }) {
  return (
    <span className="fn-annotation">
      {Array.isArray(label) ? (
        <span className="fn-brands">
          {(label as readonly BrandName[]).map((name) => (
            <BrandMark key={name} name={name} />
          ))}
        </span>
      ) : (
        label
      )}
      <svg
        viewBox="0 0 84 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
      >
        <path d="M4 17Q39-8 79 17" strokeDasharray="3 5" />
        <path d="M75 9l5 9-10 1" />
      </svg>
    </span>
  );
}

function buildContourPaths(x: number, y: number, sx: number, sy: number, count: number): string[] {
  return Array.from({ length: count }, (_, i) => {
    const r = 6 + i * 7;
    let d = "";
    for (let k = 0; k < 121; k++) {
      const a = (2 * Math.PI * k) / 120;
      const v =
        r *
        (1 +
          0.11 * Math.sin(3 * a + i * 0.06) +
          0.054 * Math.cos(6 * a - r * 0.01) +
          0.04 * Math.sin(9 * a + 0.12 * i));
      d += `${k ? "L" : "M"}${(x + sx * v * Math.cos(a)).toFixed(1)} ${(y + sy * v * Math.sin(a)).toFixed(1)}`;
    }
    return `${d}Z`;
  });
}

const CONTOUR_PATHS = [
  ...buildContourPaths(330, 327, 1.75, 0.93, 34),
  ...buildContourPaths(1080, 350, 2, 1.05, 34),
];

export function ContourBackdrop() {
  return (
    <svg
      className="fn-contours"
      aria-hidden="true"
      viewBox="0 0 1450 310"
      preserveAspectRatio="none"
    >
      {CONTOUR_PATHS.map((d, i) => (
        <path key={i} d={d} fill="none" stroke="var(--contours)" strokeWidth="0.74" />
      ))}
    </svg>
  );
}
