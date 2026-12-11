import type { ComponentType } from "react";
import {
  BotMessageSquare,
  Brain,
  Eye,
  FilePenLine,
  FileSearch,
  MessageSquare,
  Shield,
  SquareTerminal,
  User,
  Wrench,
  type LucideIcon,
} from "lucide-react";

import type { TrajectoryStep } from "@ageval/shared/lib/trial-types";

export type IconComp = ComponentType<{ className?: string; "aria-hidden"?: boolean }>;

export type StepMajor =
  | "user"
  | "agent"
  | "thought"
  | "tool_call"
  | "observation"
  | "terminal"
  | "permission"
  | "message";

export type BodyKind = "markdown" | "json" | "text";

export type TrajectoryKind = "all" | StepMajor;

/* Per-major-type icon tone; reuses the shared categorical token palette. */
export const STEP_TONE: Record<StepMajor, string> = {
  user: "text-link",
  agent: "text-nav-agents",
  thought: "text-warning",
  tool_call: "text-nav-plugins",
  observation: "text-nav-datasets",
  terminal: "text-nav-home",
  permission: "text-nav-inbox",
  message: "text-mute",
};

export const KIND_FILTERS: {
  id: StepMajor;
  label: string;
  icon: LucideIcon;
}[] = [
  { id: "user", label: "User", icon: User },
  { id: "agent", label: "Agent", icon: BotMessageSquare },
  { id: "thought", label: "Thought", icon: Brain },
  { id: "tool_call", label: "Tools", icon: Wrench },
  { id: "observation", label: "Observation", icon: Eye },
  { id: "terminal", label: "Terminal", icon: SquareTerminal },
  { id: "permission", label: "Permission", icon: Shield },
  { id: "message", label: "Message", icon: MessageSquare },
];

/** Sealed jsonl still has these; the panel does not draw the auto-approve pile. */
export function isBatchAutoApprovePermission(step: TrajectoryStep): boolean {
  return (
    (step.type || "") === "permission_decision" &&
    step.policy === "batch_auto_approve"
  );
}

export type StepClassification = {
  major: StepMajor;
  role: string;
  label: string;
  isUser: boolean;
  isAsst: boolean;
  isThought: boolean;
  isToolCall: boolean;
  isObservation: boolean;
  isTerminal: boolean;
  isPermission: boolean;
};

export function classifyStep(s: TrajectoryStep): StepClassification {
  const stepType = (s.type || "").toString();
  const isToolCall = stepType === "tool_call";
  const isObservation = stepType === "observation";
  const isPermission = stepType === "permission_decision";
  const role = (
    s.role ||
    (isToolCall
      ? "tool_call"
      : isObservation
        ? "observation"
        : isPermission
          ? "permission"
          : stepType || "event")
  ).toString();
  const isUser = role === "user";
  const isThought = (s.part || "").toString() === "thought";
  const isAsst = role === "assistant" && !isThought;
  const isTerminal = stepType === "terminal";
  const major: StepMajor = isUser
    ? "user"
    : isThought
      ? "thought"
      : isAsst
        ? "agent"
        : isObservation
          ? "observation"
          : isTerminal
            ? "terminal"
            : isPermission
              ? "permission"
              : isToolCall
                ? "tool_call"
                : "message";
  const label = isToolCall
    ? s.function_name || s.kind || s.title || "tool_call"
    : isObservation
      ? "observation"
      : isThought
        ? "thought"
        : isAsst
          ? "agent"
          : role;
  return {
    major,
    role,
    label,
    isUser,
    isAsst,
    isThought,
    isToolCall,
    isObservation,
    isTerminal,
    isPermission,
  };
}

export function outlineText(s: TrajectoryStep): string {
  const { label, isToolCall } = classifyStep(s);
  if (isToolCall) {
    return (
      (s.function_name || s.kind || s.title || label).toString().trim() || label
    );
  }
  const content = (s.content || "").replace(/\s+/g, " ").trim();
  return content || label;
}

export function stepIcon(opts: {
  isUser: boolean;
  isAsst: boolean;
  isThought: boolean;
  isToolCall: boolean;
  isObservation: boolean;
  isTerminal: boolean;
  isPermission: boolean;
  kind?: string | null;
  functionName?: string | null;
}): IconComp {
  if (opts.isUser) return User;
  if (opts.isThought) return Brain;
  if (opts.isAsst) return BotMessageSquare;
  if (opts.isObservation) return Eye;
  if (opts.isTerminal) return SquareTerminal;
  if (opts.isPermission) return Shield;
  if (opts.isToolCall) {
    const k = (opts.kind || opts.functionName || "").toLowerCase();
    if (k === "execute" || k === "bash" || k === "shell") return SquareTerminal;
    if (k === "read" || k === "search" || k === "fetch") return FileSearch;
    if (k === "edit" || k === "write" || k === "delete" || k === "move") {
      return FilePenLine;
    }
    return Wrench;
  }
  return MessageSquare;
}

export function parsesAsJson(text: string): boolean {
  const t = text.trim();
  if (!t.startsWith("{") && !t.startsWith("[")) return false;
  try {
    const v: unknown = JSON.parse(t);
    return typeof v === "object" && v !== null;
  } catch {
    return false;
  }
}

function asFiniteNumber(value: unknown): number | null {
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  return value;
}

export function stepElapsedMs(s: {
  elapsed_ms?: number | null;
  metadata?: Record<string, unknown> | null;
}): number | null {
  const direct = asFiniteNumber(s.elapsed_ms);
  if (direct != null && direct >= 0) return direct;
  const lat = asFiniteNumber(s.metadata?.latency_ms);
  if (lat != null && lat >= 0) return lat;
  return null;
}

export function formatElapsedMs(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return "";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  const totalS = ms / 1000;
  if (totalS < 10) return `${totalS.toFixed(1)}s`;
  if (totalS < 60) return `${Math.round(totalS)}s`;
  const minutes = Math.floor(totalS / 60);
  const seconds = Math.round(totalS - minutes * 60);
  if (seconds === 60) return `${minutes + 1}m`;
  return seconds
    ? `${minutes}m ${String(seconds).padStart(2, "0")}s`
    : `${minutes}m`;
}

export function resolveStepBody(
  s: TrajectoryStep,
  flags: Pick<
    StepClassification,
    "isToolCall" | "isObservation" | "isPermission" | "isTerminal"
  >,
): { body: string | null; bodyKind: BodyKind } {
  const { isToolCall, isObservation, isPermission, isTerminal } = flags;
  const toolArgsEmpty =
    s.args == null ||
    (typeof s.args === "object" &&
      !Array.isArray(s.args) &&
      Object.keys(s.args).length === 0);
  let body: string | null =
    s.content ||
    (isToolCall && !toolArgsEmpty
      ? typeof s.args === "string"
        ? s.args
        : JSON.stringify(s.args, null, 2)
      : null) ||
    (isToolCall && s.title ? s.title : null) ||
    (isObservation && s.raw_output != null
      ? typeof s.raw_output === "string"
        ? s.raw_output
        : JSON.stringify(s.raw_output, null, 2)
      : null);

  if (!body && isPermission) {
    const bits = [
      s.policy != null && s.policy !== "" ? `policy=${s.policy}` : null,
      s.outcome != null && s.outcome !== "" ? `outcome=${s.outcome}` : null,
      s.option_id != null && s.option_id !== ""
        ? `option_id=${s.option_id}`
        : null,
    ].filter(Boolean) as string[];
    body = bits.length ? bits.join(" · ") : null;
  }

  if (!body && isTerminal) {
    const bits: string[] = [];
    if (s.ok === true) bits.push("ok");
    else if (s.ok === false) bits.push("not ok");
    if (s.stop_reason) bits.push(`stop=${s.stop_reason}`);
    if (s.error) bits.push(`error=${String(s.error)}`);
    if (s.metadata && typeof s.metadata === "object") {
      const meta = s.metadata;
      const metaBits = (
        [
          "executor_kind",
          "acp_entry_id",
          "actual_model",
          "locked_model",
          "protocol_version",
        ] as const
      )
        .filter((k) => meta[k] != null && meta[k] !== "")
        .map((k) => `${k}=${String(meta[k])}`);
      if (metaBits.length) bits.push(metaBits.join(" "));
    }
    body = bits.length ? bits.join(" · ") : null;
  }

  const bodyKind: BodyKind = !body
    ? "text"
    : isTerminal || isPermission
      ? "text"
      : isToolCall || isObservation
        ? parsesAsJson(body)
          ? "json"
          : "text"
        : "markdown";

  return { body, bodyKind };
}
