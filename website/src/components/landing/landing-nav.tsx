"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import Link from "next/link";
import { Languages, Menu, Moon, Sun } from "lucide-react";
import { useTheme } from "next-themes";
import { OwlFlatIcon } from "@/components/owl-flat";
import type { SiteLocale } from "@/lib/i18n";
import { sitePath } from "@/lib/shared";
import type { LandingCopy } from "./copy";

type LandingNavProps = {
  lang: SiteLocale;
  copy: LandingCopy["nav"];
  navAria: string;
  repoUrl: string;
  hubUrl: string | null;
};

const SECTIONS = [
  ["setup", "01", "setup"],
  ["execution", "02", "execution"],
  ["evidence", "03", "evidence"],
  ["faq", "04", "faq"],
] as const;

const SECTION_IDS = SECTIONS.map(([id]) => id);

function GitHubIcon() {
  return (
    <svg aria-hidden="true" viewBox="0 0 24 24" fill="currentColor">
      <path d="M12 .6a11.7 11.7 0 0 0-3.7 22.8c.6.1.8-.26.8-.56v-2.2c-3.27.72-3.96-1.4-3.96-1.4-.54-1.36-1.3-1.72-1.3-1.72-1.06-.73.08-.72.08-.72 1.18.08 1.8 1.2 1.8 1.2 1.04 1.8 2.74 1.28 3.4.98.1-.76.4-1.28.75-1.57-2.62-.3-5.37-1.3-5.37-5.82 0-1.29.46-2.34 1.21-3.16-.13-.3-.53-1.5.12-3.12 0 0 .98-.32 3.23 1.2a11.7 11.7 0 0 1 5.9 0c2.24-1.52 3.23-1.2 3.23-1.2.64 1.62.24 2.82.11 3.12.76.82 1.21 1.87 1.21 3.16 0 4.52-2.75 5.51-5.38 5.8.43.38.8 1.1.8 2.21v3.24c0 .3.22.68.83.56A11.7 11.7 0 0 0 12 .6Z" />
    </svg>
  );
}

const emptySubscribe = () => () => {};

function ThemeToggle({ toDark, toLight }: { toDark: string; toLight: string }) {
  const { resolvedTheme, setTheme } = useTheme();
  const mounted = useSyncExternalStore(
    emptySubscribe,
    () => true,
    () => false,
  );
  const dark = mounted && resolvedTheme === "dark";
  return (
    <button
      type="button"
      className="fn-tool-btn"
      aria-label={dark ? toLight : toDark}
      title={dark ? toLight : toDark}
      onClick={() => setTheme(dark ? "light" : "dark")}
    >
      {dark ? <Sun aria-hidden="true" /> : <Moon aria-hidden="true" />}
    </button>
  );
}

export function LandingNav({ lang, copy, navAria, repoUrl, hubUrl }: LandingNavProps) {
  const headerRef = useRef<HTMLElement>(null);
  const drawerRef = useRef<HTMLDetailsElement>(null);
  const otherLang = lang === "zh-CN" ? "en" : "zh-CN";
  const [active, setActive] = useState<string | null>(null);
  const [scrolled, setScrolled] = useState(false);

  useEffect(() => {
    const spy = 110;
    let raf = 0;

    function update() {
      setScrolled(window.scrollY > 18);
      const nearBottom =
        window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 24;
      let current: string | null = nearBottom ? SECTION_IDS[SECTION_IDS.length - 1] : null;
      if (!current) {
        for (const id of SECTION_IDS) {
          const el = document.getElementById(id);
          if (!el) continue;
          if (el.getBoundingClientRect().top <= spy) current = id;
        }
      }
      setActive((prev) => (prev === current ? prev : current));
    }

    function onScroll() {
      if (raf) return;
      raf = requestAnimationFrame(() => {
        raf = 0;
        update();
      });
    }

    update();
    window.addEventListener("scroll", onScroll, { passive: true });
    window.addEventListener("resize", onScroll, { passive: true });
    window.addEventListener("hashchange", update);
    return () => {
      window.removeEventListener("scroll", onScroll);
      window.removeEventListener("resize", onScroll);
      window.removeEventListener("hashchange", update);
      if (raf) cancelAnimationFrame(raf);
    };
  }, []);

  useEffect(() => {
    const root = headerRef.current?.closest(".ageval-landing");
    if (!root || typeof IntersectionObserver === "undefined") return;

    const targets = Array.from(
      root.querySelectorAll<HTMLElement>(".fn-tape, .fn-stage-card"),
    );
    if (targets.length === 0) return;

    const io = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          entry.target.toggleAttribute("data-offscreen", !entry.isIntersecting);
        }
      },
      { rootMargin: "200px 0px" },
    );

    for (const target of targets) io.observe(target);
    return () => {
      io.disconnect();
      for (const target of targets) target.removeAttribute("data-offscreen");
    };
  }, []);

  function closeDrawer() {
    if (drawerRef.current) drawerRef.current.open = false;
  }

  return (
    <header ref={headerRef} className={scrolled ? "fn-header is-scrolled" : "fn-header"}>
      <div className="fn-header-inner">
        <a className="fn-brand" href="#top">
          <OwlFlatIcon className="fn-brand-owl" />
          <span>ageval</span>
        </a>

        <nav className="fn-nav" aria-label={navAria}>
          {SECTIONS.map(([id, num, key]) => (
            <a
              key={id}
              href={`#${id}`}
              aria-current={active === id ? "location" : undefined}
            >
              <b>{num}</b>
              {copy[key]}
            </a>
          ))}
        </nav>

        <div className="fn-tools">
          <Link className="fn-tool-link" href={`/${lang}/docs`}>
            {copy.docs}
          </Link>
          {hubUrl ? (
            <a
              className="fn-tool-link"
              href={hubUrl}
              target="_blank"
              rel="noopener noreferrer"
            >
              {copy.hub}
            </a>
          ) : null}
          <a
            className="fn-tool-link fn-lang-link"
            href={sitePath(`/${otherLang}`)}
            aria-label={copy.lang}
          >
            <Languages aria-hidden="true" />
            <span>{copy.lang}</span>
          </a>
          <ThemeToggle toDark={copy.themeToDark} toLight={copy.themeToLight} />
          <a
            className="fn-tool-btn fn-repo-btn"
            href={repoUrl}
            target="_blank"
            rel="noopener noreferrer"
            aria-label={copy.repo}
            title={copy.repo}
          >
            <GitHubIcon />
          </a>

          <details ref={drawerRef} className="fn-drawer">
            <summary className="fn-tool-btn" aria-label={copy.menu}>
              <Menu aria-hidden="true" />
            </summary>
            <div className="fn-drawer-panel">
              {SECTIONS.map(([id, num, key]) => (
                <a
                  key={id}
                  href={`#${id}`}
                  aria-current={active === id ? "location" : undefined}
                  onClick={closeDrawer}
                >
                  <b>{num}</b>
                  {copy[key]}
                </a>
              ))}
              <div className="fn-drawer-split" />
              <Link href={`/${lang}/docs`} onClick={closeDrawer}>
                {copy.docs}
              </Link>
              {hubUrl ? (
                <a
                  href={hubUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  onClick={closeDrawer}
                >
                  {copy.hub}
                </a>
              ) : null}
              <a
                href={repoUrl}
                target="_blank"
                rel="noopener noreferrer"
                onClick={closeDrawer}
              >
                {copy.repo}
              </a>
              <a href={sitePath(`/${otherLang}`)} onClick={closeDrawer}>
                <Languages aria-hidden="true" />
                {copy.lang}
              </a>
            </div>
          </details>
        </div>
      </div>
    </header>
  );
}
