import type { SiteLocale } from "@/lib/i18n";
import {
  FEATURE_DOC_TARGETS,
  landingCopy,
  type FeatureId,
} from "@/components/landing/copy";
import {
  CardAnnotation,
  FEATURE_META,
  PixelStamp,
  SketchIllustration,
} from "@/components/landing/sketches";

type DocFeatureCardProps = {
  id: FeatureId;
  lang?: SiteLocale;
};

/**
 * Illustrated feature card embedded inside documentation sections so landing
 * cards jump straight to a matching visual landmark in the docs.
 */
export function DocFeatureCard({ id, lang = "en" }: DocFeatureCardProps) {
  const item = landingCopy[lang].features[id];
  const meta = FEATURE_META[id];
  const target = FEATURE_DOC_TARGETS[id];

  return (
    <figure
      id={target.anchor}
      className="doc-feature-card not-prose"
      data-chapter={target.chapter}
    >
      <div className="doc-fc-head">
        <PixelStamp id={id} />
        <div className="doc-fc-title">{item.title}</div>
      </div>
      <p className="doc-fc-desc">{item.description}</p>
      <div className="doc-fc-theatre" aria-hidden="true">
        <CardAnnotation label={meta.left} />
        <SketchIllustration
          index={meta.sketchIndex}
          defsPrefix={`doc-${id}`}
          inlineDefs
        />
        <CardAnnotation label={meta.right} />
      </div>
      <ul className="doc-fc-list">
        {item.details.map(([lead, body]) => (
          <li key={lead}>
            <strong>{lead}</strong> {body}
          </li>
        ))}
      </ul>
    </figure>
  );
}
