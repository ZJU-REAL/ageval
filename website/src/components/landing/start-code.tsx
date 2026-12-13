"use client";

import { useEffect, useRef, useState } from "react";
import { Check, Copy } from "lucide-react";

const QUICK_COMMANDS = [
  "uv tool install ageval-cli",
  "npx skills add ZJU-REAL/ageval",
] as const;

const SOURCE_COMMANDS = [
  "git clone https://github.com/ZJU-REAL/ageval.git && cd ageval",
  "uv sync --frozen --all-packages",
] as const;

type StartCodeProps = {
  ariaLabel: string;
  tabs: readonly [string, string];
  copyLabel: string;
  copiedLabel: string;
};

export function StartCode({ ariaLabel, tabs, copyLabel, copiedLabel }: StartCodeProps) {
  const [tab, setTab] = useState(0);
  const [copied, setCopied] = useState(false);
  const panelRef = useRef<HTMLPreElement>(null);
  const timerRef = useRef<number | null>(null);
  const lines = tab === 0 ? QUICK_COMMANDS : SOURCE_COMMANDS;

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    };
  }, []);

  async function handleCopy() {
    const payload = lines.join("\n");
    let ok = false;
    try {
      await navigator.clipboard.writeText(payload);
      ok = true;
    } catch {
      const ta = document.createElement("textarea");
      ta.value = payload;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try {
        ok = document.execCommand("copy");
      } catch {
        ok = false;
      }
      ta.remove();
    }

    if (ok) {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current);
      setCopied(true);
      timerRef.current = window.setTimeout(() => {
        setCopied(false);
        timerRef.current = null;
      }, 1600);
    }
  }

  function handleTabKey(event: React.KeyboardEvent) {
    const delta = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (!delta) return;
    event.preventDefault();
    const next = (tab + delta + tabs.length) % tabs.length;
    setTab(next);
    document.getElementById(`fn-start-tab-${next}`)?.focus();
  }

  return (
    <aside className="fn-start-code" aria-label={ariaLabel}>
      <div className="fn-start-head">
        <div className="fn-start-tabs" role="tablist" onKeyDown={handleTabKey}>
          {tabs.map((label, index) => (
            <button
              key={label}
              type="button"
              role="tab"
              id={`fn-start-tab-${index}`}
              aria-selected={tab === index}
              aria-controls="fn-start-panel"
              tabIndex={tab === index ? 0 : -1}
              className="fn-start-tab"
              onClick={() => {
                setTab(index);
                setCopied(false);
              }}
            >
              {label}
            </button>
          ))}
        </div>

        <button
          type="button"
          className={copied ? "fn-start-copy is-copied" : "fn-start-copy"}
          onClick={handleCopy}
          aria-live="polite"
        >
          {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
          <span>{copied ? copiedLabel : copyLabel}</span>
        </button>
      </div>

      <pre ref={panelRef} className="fn-start-snippet" id="fn-start-panel" role="tabpanel" tabIndex={0}>
        {lines.map((line, idx) => (
          <span key={line} className="fn-start-line">
            <span className="fn-start-prompt" aria-hidden="true">
              $
            </span>
            <span>{line}</span>
            {idx < lines.length - 1 ? "\n" : null}
          </span>
        ))}
      </pre>
    </aside>
  );
}
