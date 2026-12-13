import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { ArrowUpRight, BookOpen, Copyright, Orbit, Plus } from "lucide-react";
import { BackToTop } from "@/components/landing/back-to-top";
import { CapabilityCarousel } from "@/components/landing/capability-carousel";
import {
  FEATURE_DOC_TARGETS,
  landingCopy,
  type FeatureId,
  type FeatureItem,
} from "@/components/landing/copy";
import { DemoVideo } from "@/components/landing/demo-video";
import { KineticTitle } from "@/components/landing/kinetic-title";
import { LandingNav } from "@/components/landing/landing-nav";
import {
  BrandMark,
  CardAnnotation,
  ContourBackdrop,
  FEATURE_META,
  MARQUEE_BRANDS,
  PixelStamp,
  SketchIllustration,
  SketchSvgDefs,
} from "@/components/landing/sketches";
import { StartCode } from "@/components/landing/start-code";
import { isSiteLocale, type SiteLocale } from "@/lib/i18n";
import { gitConfig, hubSiteUrl, sitePath } from "@/lib/shared";

const repoUrl = `https://github.com/${gitConfig.user}/${gitConfig.repo}`;
const hubUrl = hubSiteUrl();

function GitHubMark() {
  return (
    <svg viewBox="0 1 100 97.53" fill="currentColor" aria-hidden="true">
      <path d="M50 1C22.39 1 0 23.386 0 51c0 22.092 14.326 40.835 34.193 47.446 2.499.463 3.416-1.085 3.416-2.405 0-1.192-.046-5.132-.067-9.31-13.91 3.025-16.846-5.899-16.846-5.899-2.274-5.78-5.552-7.316-5.552-7.316-4.536-3.103.342-3.04.342-3.04 5.021.353 7.665 5.153 7.665 5.153 4.46 7.644 11.697 5.434 14.55 4.157.449-3.232 1.745-5.437 3.175-6.686-11.106-1.265-22.78-5.552-22.78-24.71 0-5.46 1.953-9.92 5.151-13.421-.519-1.26-2.23-6.345.485-13.232 0 0 4.198-1.344 13.753 5.125 3.988-1.108 8.266-1.663 12.515-1.682 4.25.018 8.53.574 12.526 1.682 9.543-6.47 13.736-5.125 13.736-5.125 2.722 6.887 1.01 11.972.49 13.232 3.206 3.501 5.146 7.961 5.146 13.42 0 19.204-11.697 23.433-22.83 24.67 1.793 1.553 3.39 4.596 3.39 9.26 0 6.69-.057 12.075-.057 13.722 0 1.33.9 2.89 3.434 2.398C85.691 91.82 100 73.085 100 51.001c0-27.615-22.386-50-50-50" />
    </svg>
  );
}

function featureDocHref(lang: SiteLocale, id: FeatureId): string {
  const target = FEATURE_DOC_TARGETS[id];
  return `${sitePath(`/${lang}${target.route}`)}#${target.anchor}`;
}

type HomeParams = { lang: string };

export async function generateMetadata({
  params,
}: {
  params: Promise<HomeParams>;
}): Promise<Metadata> {
  const { lang } = await params;
  if (!isSiteLocale(lang)) return {};
  const text = landingCopy[lang];
  return {
    title: { absolute: text.metaTitle },
    description: text.metaDescription,
  };
}

function FeatureCard({
  item,
  serial,
  href,
  readDocLabel,
}: {
  item: FeatureItem;
  serial: number;
  href: string;
  readDocLabel: string;
}) {
  const meta = FEATURE_META[item.id];
  return (
    <article
      id={item.id}
      aria-labelledby={`${item.id}-label`}
      className="fn-idea"
      tabIndex={-1}
    >
      <div className="fn-idea-head">
        <PixelStamp id={item.id} />
        <h3 id={`${item.id}-label`}>
          <a className="fn-idea-link" href={href}>
            {item.title}
          </a>
        </h3>
        <span className="fn-idea-cue" aria-hidden="true">
          <span className="fn-serial">{String(serial).padStart(2, "0")}</span>
          <span className="fn-doc-hint">
            {readDocLabel}
            <ArrowUpRight />
          </span>
        </span>
      </div>
      <p>{item.description}</p>
      <div className="fn-theatre" aria-hidden="true">
        <CardAnnotation label={meta.left} />
        <SketchIllustration index={meta.sketchIndex} />
        <CardAnnotation label={meta.right} />
      </div>
      <ul>
        {item.details.map(([lead, body]) => (
          <li key={lead}>
            <strong>{lead}</strong> {body}
          </li>
        ))}
      </ul>
    </article>
  );
}

export default async function HomePage({ params }: { params: Promise<HomeParams> }) {
  const { lang } = await params;
  if (!isSiteLocale(lang)) notFound();
  const text = landingCopy[lang];

  let cardSerial = 0;
  const renderedChapters = text.chapters.map((chapter) => {
    const cards = chapter.cards.map((id) => ({
      item: text.features[id],
      serial: ++cardSerial,
    }));
    const leftCol = cards.filter((_, idx) => idx % 2 === 0);
    const rightCol = cards.filter((_, idx) => idx % 2 === 1);
    return { ...chapter, leftCol, rightCol };
  });

  return (
    <div className="ageval-landing" lang={lang} id="top">
      <a className="skip" href="#main">
        {text.skip}
      </a>

      <SketchSvgDefs />

      <LandingNav
        lang={lang}
        copy={text.nav}
        navAria={text.navAria}
        repoUrl={repoUrl}
        hubUrl={hubUrl}
      />

      <main id="main">
        <div className="fn-cover">
          <div className="fn-stage" aria-hidden="true">
            <ContourBackdrop />
            <div className="fn-noise" />
          </div>

          <section className="fn-hero">
            <KineticTitle
              lang={lang}
              lines={text.hero.titleLines}
              highlights={text.hero.highlights}
            />

            <div className="fn-tape" aria-label={MARQUEE_BRANDS.join(", ")} role="img">
              <div className="fn-belt" aria-hidden="true">
                {[0, 1].map((dup) => (
                  <div key={dup} className="fn-logos">
                    {MARQUEE_BRANDS.map((name) => (
                      <span key={`${dup}-${name}`} className="fn-mark" data-brand={name}>
                        <BrandMark name={name} />
                        {name}
                      </span>
                    ))}
                  </div>
                ))}
              </div>
            </div>

            <p className="fn-desc">
              {text.hero.descLines[0]}
              {text.hero.descLines[1] ? (
                <>
                  <br />
                  {text.hero.descLines[1]}
                </>
              ) : null}
            </p>

            <div className="fn-actions">
              <a
                className="fn-btn fn-btn-primary"
                href={repoUrl}
                target="_blank"
                rel="noopener noreferrer"
              >
                <GitHubMark />
                {text.hero.repo}
              </a>
              <DemoVideo
                className="fn-btn"
                label={text.hero.demo}
                title={text.hero.demoAria}
                closeLabel={text.hero.demoClose}
              />
              {hubUrl ? (
                <a
                  className="fn-btn"
                  href={hubUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  <Orbit aria-hidden="true" />
                  {text.hero.hub}
                </a>
              ) : null}
              <a className="fn-btn" href={sitePath(`/${lang}/docs`)}>
                <BookOpen aria-hidden="true" />
                {text.hero.docs}
              </a>
            </div>

            <StartCode
              ariaLabel={text.hero.startAria}
              tabs={text.hero.startTabs}
              copyLabel={text.hero.copyLabel}
              copiedLabel={text.hero.copiedLabel}
            />
          </section>

          <CapabilityCarousel
            entries={text.carousel.entries}
            ariaLabel={text.carousel.aria}
            prevLabel={text.carousel.prev}
            nextLabel={text.carousel.next}
            detailsLabel={text.carousel.details}
          />
        </div>

        <div className="fn-notebook">
          {renderedChapters.map((chapter) => (
            <section
              key={chapter.id}
              id={chapter.id}
              data-chapter={chapter.id}
              className="fn-chapter"
              aria-labelledby={`chapter-${chapter.id}`}
            >
              <div className="fn-chapter-head">
                <span aria-hidden="true">{chapter.num}</span>
                <h2 id={`chapter-${chapter.id}`}>{chapter.title}</h2>
              </div>
              <div className="fn-waterfall">
                <div className="fn-stream-column">
                  {chapter.leftCol.map(({ item, serial }) => (
                    <FeatureCard
                      key={item.id}
                      item={item}
                      serial={serial}
                      href={featureDocHref(lang, item.id)}
                      readDocLabel={text.hero.readDoc}
                    />
                  ))}
                </div>
                <div className="fn-stream-column">
                  {chapter.rightCol.map(({ item, serial }) => (
                    <FeatureCard
                      key={item.id}
                      item={item}
                      serial={serial}
                      href={featureDocHref(lang, item.id)}
                      readDocLabel={text.hero.readDoc}
                    />
                  ))}
                </div>
              </div>
            </section>
          ))}

          <section
            id="faq"
            data-chapter="faq"
            className="fn-chapter"
            aria-labelledby="chapter-faq"
          >
            <div className="fn-chapter-head">
              <span aria-hidden="true">{text.faq.num}</span>
              <h2 id="chapter-faq">{text.faq.title}</h2>
            </div>
            <div className="fn-faq-list">
              {text.faq.items.map(([question, paragraphs], idx) => (
                <details key={question} className="fn-faq-item">
                  <summary className="fn-faq-q">
                    <span className="fn-faq-num" aria-hidden="true">
                      Q{idx + 1}
                    </span>
                    <span className="fn-faq-text">{question}</span>
                    <span className="fn-faq-plus" aria-hidden="true">
                      <Plus size={18} strokeWidth={2} />
                    </span>
                  </summary>
                  <div className="fn-faq-a">
                    {paragraphs.map((p) => (
                      <p key={p.slice(0, 48)}>{p}</p>
                    ))}
                  </div>
                </details>
              ))}
            </div>
          </section>

          <BackToTop label={text.backToTop} />
        </div>
      </main>

      <footer className="fn-footer">
        <div className="fn-footer-inner">
          <div className="fn-foot-brand">
            <a href="#top">ageval.</a>
            <span className="fn-foot-copy">
              <Copyright aria-hidden="true" />
              {text.footer.copy}
            </span>
          </div>
          <div className="fn-foot-links">
            <Link href={`/${lang}/docs`}>{text.footer.docs}</Link>
            {hubUrl ? (
              <a href={hubUrl} target="_blank" rel="noopener noreferrer">
                {text.footer.hub}
              </a>
            ) : null}
            <a href={repoUrl} target="_blank" rel="noopener noreferrer">
              {text.footer.repo}
            </a>
          </div>
        </div>
      </footer>
    </div>
  );
}
