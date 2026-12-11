import { useState, type ReactNode } from "react";

import {
  AgentSearchModal,
  attachSpecFromPackage,
} from "@/components/agent-search-modal";
import { FieldLabel } from "@/components/field-label";
import { ModelSearchModal } from "@/components/model-search-modal";
import { DashButton, DashMenuItem } from "@/components/ui/dash-button";
import { ATTACH_ROLE_ALL, attachSpecBody } from "@/lib/agent-attach";
import {
  packageDisplayTitle,
  type PackageRelease,
  type ResourceRequest,
} from "@/lib/api";
import { BrandMark } from "@ageval/shared/components/brand-mark";
import { DisabledTip } from "@ageval/shared/components/hover-tip";
import { LabMark } from "@ageval/shared/components/lab-mark";
import { Button } from "@ageval/shared/components/ui/button";
import { markFromPackage } from "@ageval/shared/lib/brand-marks";
import { loadModelPin, pinnedModel } from "@ageval/shared/lib/model-pin";

function SentenceBlank({
  value,
  placeholder,
  icon,
  onClick,
  disabled,
  menu,
}: {
  value: string;
  placeholder: string;
  icon?: ReactNode;
  onClick?: () => void;
  disabled?: boolean;
  menu?: ReactNode;
}) {
  const empty = !value.trim();
  return (
    <DashButton
      empty={empty}
      onClick={onClick}
      disabled={disabled}
      menu={menu}
    >
      {icon}
      <span className="truncate">{empty ? placeholder : value}</span>
    </DashButton>
  );
}

function agentSpecId(spec: string): string {
  return attachSpecBody(spec).split("@")[0]?.trim() || "";
}

function agentBlankLabel(spec: string, catalog: PackageRelease[]): string {
  const body = attachSpecBody(spec);
  if (!body) return "";
  const id = body.split("@")[0]?.trim() || body;
  const hit = catalog.find((row) => row.dataset_id === id);
  if (hit) return packageDisplayTitle(hit.dataset_id, hit.display_name);
  return id;
}

function modelBlankLabel(canonical: string): string {
  const id = canonical.trim();
  if (!id) return "";
  return pinnedModel(id, loadModelPin())?.name || id;
}

function agentBlankIcon(spec: string, catalog: PackageRelease[]): ReactNode {
  const body = attachSpecBody(spec);
  if (!body) return null;
  const id = body.split("@")[0]?.trim() || body;
  const hit = catalog.find((row) => row.dataset_id === id);
  if (!hit) return null;
  return <BrandMark mark={markFromPackage(hit)} size={16} />;
}

function modelBlankIcon(canonical: string): ReactNode {
  const info = pinnedModel(canonical.trim(), loadModelPin());
  if (!info?.lab) return null;
  return <LabMark lab={info.lab} size={16} />;
}

function AttachModelMenu({
  selected,
  hits,
  onPick,
}: {
  selected: string;
  hits: string[];
  onPick: (id: string) => void;
}) {
  const pin = loadModelPin();
  const hitSet = new Set(hits);
  const ids = [
    ...hits.filter((id) => pin.models[id]),
    ...Object.keys(pin.models).filter((id) => !hitSet.has(id)),
  ];
  if (!ids.length) {
    return <p className="px-2.5 py-2 text-sm text-mute">No models</p>;
  }
  return (
    <>
      {ids.map((id) => {
        const info = pin.models[id];
        return (
          <DashMenuItem
            key={id}
            selected={selected === id}
            onClick={() => onPick(id)}
          >
            {info?.lab ? <LabMark lab={info.lab} size={16} /> : null}
            <span className="truncate">{info?.name || id}</span>
          </DashMenuItem>
        );
      })}
    </>
  );
}

/** Compare Hub Performance specs: optional `role=`, ignore `+digest`. */
export function performanceKey(value: string | undefined): string {
  let text = (value || "").trim();
  if (!text) return "";
  const eq = text.indexOf("=");
  if (eq > 0 && /^[A-Za-z_][A-Za-z0-9_-]*$/.test(text.slice(0, eq).trim())) {
    text = text.slice(eq + 1).trim();
  }
  const plus = text.indexOf("+");
  if (plus >= 0) text = text.slice(0, plus).trim();
  return text.toLowerCase();
}

export function AttachAgentSection({
  token,
  busy,
  attachRole,
  roleChoices,
  agentRef,
  agentCatalog,
  attachCanonical,
  attachModelHits,
  matchingPerformance,
  pendingPerformance,
  onAttachRoleChange,
  onAgentRefChange,
  onCanonicalChange,
  onSubmit,
}: {
  token: string;
  busy: boolean;
  attachRole: string;
  roleChoices: Array<{ id: string; harness: string }>;
  agentRef: string;
  agentCatalog: PackageRelease[];
  attachCanonical: string;
  attachModelHits: string[];
  matchingPerformance: ResourceRequest | undefined;
  pendingPerformance: ResourceRequest[];
  onAttachRoleChange: (next: string) => void;
  onAgentRefChange: (next: string) => void;
  onCanonicalChange: (next: string) => void;
  onSubmit: () => void;
}) {
  const [pickAgentOpen, setPickAgentOpen] = useState(false);
  const [pickModelOpen, setPickModelOpen] = useState(false);

  return (
    <div className="space-y-2">
      <FieldLabel hint="Which published agent and model this suite run used.">
        Attach agent
      </FieldLabel>
      <p className="text-sm leading-9 text-ink">
        Register{" "}
        <SentenceBlank
          value={attachRole || "all"}
          placeholder="role"
          disabled={busy}
          menu={
            <>
              <DashMenuItem
                selected={attachRole === ATTACH_ROLE_ALL}
                onClick={() => onAttachRoleChange(ATTACH_ROLE_ALL)}
              >
                all
              </DashMenuItem>
              {roleChoices.map((row) => (
                <DashMenuItem
                  key={row.id}
                  selected={attachRole === row.id}
                  onClick={() => onAttachRoleChange(row.id)}
                >
                  {row.id}
                </DashMenuItem>
              ))}
            </>
          }
        />{" "}
        as{" "}
        <SentenceBlank
          value={agentBlankLabel(agentRef, agentCatalog)}
          placeholder="agent"
          icon={agentBlankIcon(agentRef, agentCatalog)}
          disabled={busy}
          onClick={() => setPickAgentOpen(true)}
          menu={
            agentCatalog.length ? (
              agentCatalog.map((row) => (
                <DashMenuItem
                  key={row.dataset_id}
                  selected={agentSpecId(agentRef) === row.dataset_id}
                  onClick={() => onAgentRefChange(attachSpecFromPackage(row))}
                >
                  <BrandMark mark={markFromPackage(row)} size={16} />
                  <span className="truncate">
                    {packageDisplayTitle(row.dataset_id, row.display_name)}
                  </span>
                </DashMenuItem>
              ))
            ) : (
              <p className="px-2.5 py-2 text-sm text-mute">No agents</p>
            )
          }
        />
        &apos;s{" "}
        <SentenceBlank
          value={modelBlankLabel(attachCanonical)}
          placeholder="model"
          icon={modelBlankIcon(attachCanonical)}
          disabled={busy}
          onClick={() => setPickModelOpen(true)}
          menu={
            <AttachModelMenu
              selected={attachCanonical}
              hits={attachModelHits}
              onPick={onCanonicalChange}
            />
          }
        />
        .
      </p>
      <div className="flex justify-end">
        <DisabledTip
          content={
            matchingPerformance
              ? "Performance request pending. Waiting on the agent org owner."
              : agentRef.trim()
                ? undefined
                : "Pick an agent above first."
          }
        >
          <Button
            type="button"
            size="sm"
            disabled={busy || !agentRef.trim() || Boolean(matchingPerformance)}
            onClick={onSubmit}
          >
            {matchingPerformance ? "Pending" : "Apply"}
          </Button>
        </DisabledTip>
      </div>
      {matchingPerformance ? (
        <p className="text-sm text-body">
          Performance request pending for{" "}
          <span>{matchingPerformance.agent_ref}</span>. Waiting on the agent org
          owner.
        </p>
      ) : pendingPerformance.length > 0 ? (
        <ul className="space-y-1 text-sm text-body">
          {pendingPerformance.map((row) => (
            <li key={row.request_id}>
              Pending: <span>{row.agent_ref || "agent"}</span>
            </li>
          ))}
        </ul>
      ) : null}
      <AgentSearchModal
        open={pickAgentOpen}
        onClose={() => setPickAgentOpen(false)}
        token={token}
        onPick={onAgentRefChange}
      />
      <ModelSearchModal
        open={pickModelOpen}
        onClose={() => setPickModelOpen(false)}
        onPick={onCanonicalChange}
      />
    </div>
  );
}
