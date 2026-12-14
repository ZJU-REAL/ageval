import { ArrowUpRight } from "lucide-react";

import { ChapterGroupHead } from "@ageval/shared/components/chapter-head";
import { LabMark } from "@ageval/shared/components/lab-mark";
import { EXTERNAL_LINK_CLASS } from "@ageval/shared/lib/links";
import { LAB_INFO } from "@ageval/shared/lib/model-pin";

export function LabGroupHead({
  lab,
  name,
  count,
  index,
}: {
  lab: string;
  name: string;
  count: number;
  index?: number;
}) {
  const info = lab ? LAB_INFO[lab] : undefined;
  return (
    <ChapterGroupHead
      index={index}
      mark={lab ? <LabMark lab={lab} size={20} /> : null}
      title={
        info?.website ? (
          <a
            href={info.website}
            target="_blank"
            rel="noreferrer"
            title={info.website}
            className={`inline-flex items-center gap-1 ${EXTERNAL_LINK_CLASS}`}
          >
            {name}
            <ArrowUpRight className="size-3.5 text-mute" aria-hidden />
          </a>
        ) : (
          name
        )
      }
      description={info?.description}
      count={count}
    />
  );
}
