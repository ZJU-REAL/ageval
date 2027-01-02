import { useEffect, useMemo, useState } from "react";
import { CircleMinus, Settings, Share2, Trash2 } from "lucide-react";

import { FieldLabel } from "@/components/field-label";
import {
  ATTACH_ROLE_ALL,
  composeAttachSpec,
  defaultAttachChoice,
  overlayModelsForAttach,
  overlayRoles,
} from "@/lib/agent-attach";
import {
  addResultShare,
  applyRequest,
  deleteResult,
  isBuiltinPackage,
  latestPackageByDataset,
  listPackages,
  listPackageVersionsWithPerformances,
  listResultShares,
  listSuiteRequests,
  RegistryHttpError,
  removeResultShare,
  setResultVisibility,
  type JobOverlay,
  type PackageRelease,
  type ResourceRequest,
  type ResultShare,
  type SuiteRow,
} from "@/lib/api";
import { toastError } from "@/lib/toast-error";
import { Button } from "@ageval/shared/components/ui/button";
import { ConfirmDialog, Modal } from "@ageval/shared/components/ui/confirm-dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  dropdownDangerItemClass,
} from "@ageval/shared/components/ui/dropdown-menu";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@ageval/shared/components/ui/select";
import { toast } from "@ageval/shared/components/ui/toast";
import { joinOverlay, loadModelPin } from "@ageval/shared/lib/model-pin";
import { overlayHarnessIds } from "@ageval/shared/lib/utils";

import {
  AttachAgentSection,
  performanceKey,
} from "./result-ops/attach-agent-section";
import { ShareTargetsSection } from "./result-ops/share-targets-section";

export function ResultOwnerOps({
  kind,
  resultId,
  visibility,
  complete,
  boundKind,
  boardListed,
  canManage,
  token,
  onVisibility,
  onDeleted,
  onAttached,
  jobOverlay,
  variant = "menu",
  canDetachPerformance = false,
  onRemovePerformance,
}: {
  kind: "attempt" | "suite";
  resultId: string;
  visibility?: string;
  complete?: boolean;
  boundKind?: string;
  boardListed?: boolean;
  canManage: boolean;
  token: string | null;
  onVisibility?: (next: "public" | "private") => void;
  onDeleted?: () => void;
  onAttached?: (suite: Partial<SuiteRow>) => void;
  jobOverlay?: JobOverlay | null;
  /** `menu` = overflow + share modal. `panel` = inline share form. `delete` = overflow delete only. */
  variant?: "menu" | "panel" | "delete";
  canDetachPerformance?: boolean;
  onRemovePerformance?: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [shares, setShares] = useState<ResultShare[]>([]);
  const [requests, setRequests] = useState<ResourceRequest[]>([]);
  const [targetType, setTargetType] = useState<"org" | "user">("org");
  const [targetId, setTargetId] = useState("");
  const [shareOpen, setShareOpen] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [confirmDetach, setConfirmDetach] = useState(false);
  const [withAttempts, setWithAttempts] = useState(false);
  const [agentRef, setAgentRef] = useState("");
  const [attachRole, setAttachRole] = useState(ATTACH_ROLE_ALL);
  const [attachCanonical, setAttachCanonical] = useState("");
  const [harnessAgents, setHarnessAgents] = useState<Record<string, string>>(
    {},
  );
  const [agentCatalog, setAgentCatalog] = useState<PackageRelease[]>([]);

  const loadShares = variant === "panel" || shareOpen;

  useEffect(() => {
    if (!loadShares || !canManage || !token || !resultId) return;
    let cancelled = false;
    setShares([]);
    setRequests([]);
    setAgentRef("");
    setAttachRole(ATTACH_ROLE_ALL);
    setAttachCanonical("");
    setHarnessAgents({});
    listPackages(token, { packageKind: "agent" })
      .then((items) => {
        if (!cancelled) setAgentCatalog(latestPackageByDataset(items));
      })
      .catch(() => {
        if (!cancelled) setAgentCatalog([]);
      });
    const roles = kind === "suite" ? overlayRoles(jobOverlay) : [];
    const ids = kind === "suite" ? overlayHarnessIds(jobOverlay) : [];
    const builtinLoad =
      ids.length > 0
        ? Promise.all(
            ids.map((id) =>
              listPackageVersionsWithPerformances(id, token, {
                packageKind: "agent",
              })
                .then((listed) => listed.items.find(isBuiltinPackage) ?? null)
                .catch(() => null),
            ),
          ).then((rows) => {
            const map: Record<string, string> = {};
            ids.forEach((id, index) => {
              const hit = rows[index];
              const agentId = hit?.dataset_id?.trim();
              if (agentId) map[id] = agentId;
            });
            const choice = defaultAttachChoice(
              roles,
              (harness) => map[harness] || "",
            );
            if (!cancelled) {
              setHarnessAgents(map);
              setAttachRole(choice.role);
              setAgentRef(choice.agent);
            }
          })
        : Promise.resolve();
    const shareLoad = listResultShares(kind, resultId, token)
      .then((rows) => {
        if (!cancelled) setShares(rows);
      })
      .catch(() => {
        if (!cancelled) setShares([]);
      });
    const requestLoad =
      kind === "suite"
        ? listSuiteRequests(resultId, token)
            .then((rows) => {
              if (!cancelled) setRequests(rows);
            })
            .catch(() => {
              if (!cancelled) setRequests([]);
            })
        : Promise.resolve();
    void Promise.all([shareLoad, requestLoad, builtinLoad]);
    return () => {
      cancelled = true;
    };
  }, [loadShares, canManage, kind, resultId, token, jobOverlay]);

  const pendingPerformance = useMemo(
    () =>
      requests.filter(
        (row) => row.kind === "agent_performance" && row.status === "pending",
      ),
    [requests],
  );
  const pendingListing = useMemo(
    () =>
      requests.find(
        (row) => row.kind === "leaderboard_list" && row.status === "pending",
      ) ?? null,
    [requests],
  );
  const matchingPerformance = useMemo(() => {
    const want = performanceKey(agentRef);
    if (!want) return undefined;
    return pendingPerformance.find(
      (row) => performanceKey(row.agent_ref) === want,
    );
  }, [pendingPerformance, agentRef]);
  const roleChoices = useMemo(
    () => (kind === "suite" ? overlayRoles(jobOverlay) : []),
    [kind, jobOverlay],
  );
  const attachModelHits = useMemo(() => {
    const pin = loadModelPin();
    const hits = new Set<string>();
    for (const overlay of overlayModelsForAttach(jobOverlay, attachRole)) {
      const joined = joinOverlay(overlay, pin).canonical;
      if (joined) hits.add(joined);
    }
    return [...hits];
  }, [jobOverlay, attachRole]);

  useEffect(() => {
    setAttachCanonical((prev) => {
      if (attachModelHits.length === 1 && attachModelHits[0]) {
        return attachModelHits[0];
      }
      if (attachModelHits.includes(prev)) return prev;
      return "";
    });
  }, [attachModelHits]);

  if ((!canManage && !canDetachPerformance) || !token) return null;
  const authToken = token;

  async function reloadRequests() {
    if (kind !== "suite") return;
    try {
      setRequests(await listSuiteRequests(resultId, authToken));
    } catch {
      /* keep last */
    }
  }

  async function changeVisibility(next: "public" | "private") {
    if (next === visibility) return;
    setBusy(true);
    try {
      await setResultVisibility(kind, resultId, next, authToken);
      onVisibility?.(next);
      toast(`Visibility set to ${next}`);
    } catch (err) {
      toastError(err);
    } finally {
      setBusy(false);
    }
  }

  async function share() {
    const id = targetId.trim();
    if (!id) return;
    setBusy(true);
    try {
      const row = await addResultShare(
        kind,
        resultId,
        { type: targetType, id },
        authToken,
      );
      setShares((prev) => [...prev, row]);
      setTargetId("");
      toast("Share added");
    } catch (err) {
      toastError(err);
    } finally {
      setBusy(false);
    }
  }

  async function unshare(row: ResultShare) {
    setBusy(true);
    try {
      await removeResultShare(
        kind,
        resultId,
        { type: row.target_type as "org" | "user", id: row.target_id },
        authToken,
      );
      setShares((prev) =>
        prev.filter(
          (s) =>
            !(
              s.target_type === row.target_type &&
              s.target_id === row.target_id
            ),
        ),
      );
      toast("Share removed");
    } catch (err) {
      toastError(err);
    } finally {
      setBusy(false);
    }
  }

  async function requestListing() {
    if (kind !== "suite" || pendingListing) return;
    setBusy(true);
    try {
      await applyRequest(
        { kind: "leaderboard_list", suite_run_id: resultId },
        authToken,
      );
      await reloadRequests();
      toast("Listing requested");
    } catch (err) {
      if (err instanceof RegistryHttpError && err.code === "conflict") {
        await reloadRequests();
        toast("Listing request already pending");
      } else {
        toastError(err);
      }
    } finally {
      setBusy(false);
    }
  }

  function agentForRole(role: string): string {
    if (role === ATTACH_ROLE_ALL) {
      if (roleChoices.length === 0) return "";
      const first = harnessAgents[roleChoices[0]?.harness || ""];
      if (!first) return "";
      return roleChoices.every(
        (row) => (harnessAgents[row.harness] || "") === first,
      )
        ? first
        : "";
    }
    const hit = roleChoices.find((row) => row.id === role);
    return hit ? harnessAgents[hit.harness] || "" : "";
  }

  function onAttachRoleChange(next: string) {
    setAttachRole(next);
    const agent = agentForRole(next);
    if (agent) setAgentRef(agent);
  }

  async function attachOrRequest() {
    const spec = composeAttachSpec(attachRole, agentRef);
    if (!spec || kind !== "suite" || matchingPerformance) return;
    setBusy(true);
    try {
      const row = await applyRequest(
        {
          kind: "agent_performance",
          suite_run_id: resultId,
          agent: spec,
          ...(attachCanonical ? { canonical_model: attachCanonical } : {}),
        },
        authToken,
      );
      if (row.direct_attach || row.attached) {
        onAttached?.(row as Partial<SuiteRow>);
        toast("Agent attached");
        setAgentRef("");
      } else {
        await reloadRequests();
        toast("Performance requested");
      }
    } catch (err) {
      if (err instanceof RegistryHttpError && err.code === "conflict") {
        await reloadRequests();
        toast("Performance request already pending");
      } else {
        toastError(err);
      }
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    setBusy(true);
    try {
      await deleteResult(kind, resultId, authToken, {
        withAttempts: kind === "suite" && withAttempts,
      });
      setConfirmDelete(false);
      toast("Result deleted");
      onDeleted?.();
    } catch (err) {
      toastError(err);
    } finally {
      setBusy(false);
    }
  }

  const current = visibility === "public" ? "public" : "private";

  const shareForm = (
    <div className="space-y-4">
      <div className="space-y-2">
        <FieldLabel>Visibility</FieldLabel>
        <Select
          value={current}
          onValueChange={(value) => {
            if (value === "public" || value === "private") {
              void changeVisibility(value);
            }
          }}
          disabled={busy}
        >
          <SelectTrigger
            aria-label="Result visibility"
            className="h-8 min-w-0 w-auto"
          >
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="public">public</SelectItem>
            <SelectItem value="private">private</SelectItem>
          </SelectContent>
        </Select>
      </div>

      {kind === "suite" ? (
        <AttachAgentSection
          token={authToken}
          busy={busy}
          attachRole={attachRole}
          roleChoices={roleChoices}
          agentRef={agentRef}
          agentCatalog={agentCatalog}
          attachCanonical={attachCanonical}
          attachModelHits={attachModelHits}
          matchingPerformance={matchingPerformance}
          pendingPerformance={pendingPerformance}
          onAttachRoleChange={onAttachRoleChange}
          onAgentRefChange={setAgentRef}
          onCanonicalChange={setAttachCanonical}
          onSubmit={() => void attachOrRequest()}
        />
      ) : null}

      {kind === "suite" &&
      ((complete &&
        (boundKind === "release" || boundKind === "source") &&
        !boardListed) ||
        pendingListing) ? (
        <div className="space-y-2">
          <FieldLabel>Public board</FieldLabel>
          {pendingListing ? (
            <p className="text-sm text-pretty break-words text-body">
              Listing request pending. Waiting on the dataset org owner.
            </p>
          ) : (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => void requestListing()}
            >
              Request listing
            </Button>
          )}
        </div>
      ) : null}

      <ShareTargetsSection
        busy={busy}
        targetType={targetType}
        targetId={targetId}
        shares={shares}
        onTargetTypeChange={setTargetType}
        onTargetIdChange={setTargetId}
        onShare={() => void share()}
        onUnshare={(row) => void unshare(row)}
      />
    </div>
  );

  if (variant === "panel") return shareForm;

  const showShare = variant === "menu";

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label="Job settings"
            aria-haspopup="menu"
          >
            <Settings className="h-4 w-4" aria-hidden />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          {showShare && canManage ? (
            <DropdownMenuItem onSelect={() => setShareOpen(true)}>
              <Share2 className="h-3.5 w-3.5" aria-hidden />
              Share
            </DropdownMenuItem>
          ) : null}
          {canDetachPerformance && onRemovePerformance ? (
            <DropdownMenuItem onSelect={() => setConfirmDetach(true)}>
              <CircleMinus className="h-3.5 w-3.5" aria-hidden />
              Remove
            </DropdownMenuItem>
          ) : null}
          {showShare && canManage ? <DropdownMenuSeparator /> : null}
          {canManage ? (
            <DropdownMenuItem
              className={dropdownDangerItemClass}
              onSelect={() => setConfirmDelete(true)}
            >
              <Trash2 className="h-3.5 w-3.5" aria-hidden />
              Delete
            </DropdownMenuItem>
          ) : null}
        </DropdownMenuContent>
      </DropdownMenu>

      {showShare ? (
        <Modal
          open={shareOpen}
          title="Share"
          description={
            kind === "suite" ? undefined : "Who can see this attempt."
          }
          onClose={() => {
            if (!busy) setShareOpen(false);
          }}
        >
          {shareForm}
        </Modal>
      ) : null}

      <ConfirmDialog
        open={confirmDelete}
        title={kind === "suite" ? "Delete suite result" : "Delete attempt"}
        description={
          kind === "suite"
            ? "This removes the suite row from the Registry. Linked Attempts stay unless you also delete them below."
            : "This removes this Attempt result and its uploaded evidence from the Registry."
        }
        confirmLabel="Delete"
        busy={busy}
        onCancel={() => {
          if (!busy) setConfirmDelete(false);
        }}
        onConfirm={() => void remove()}
      >
        {kind === "suite" ? (
          <label className="flex items-center gap-2 text-sm text-body">
            <input
              type="checkbox"
              checked={withAttempts}
              disabled={busy}
              onChange={(e) => setWithAttempts(e.target.checked)}
            />
            Also delete linked Attempts
          </label>
        ) : null}
      </ConfirmDialog>

      <ConfirmDialog
        open={confirmDetach}
        title="Remove"
        description="Un-attach this role. You can attach it again. Plaza collection still follows the Collect setting. Listing and PASS are unchanged."
        confirmLabel="Remove"
        confirmVariant="default"
        busy={busy}
        onCancel={() => {
          if (!busy) setConfirmDetach(false);
        }}
        onConfirm={() => {
          setConfirmDetach(false);
          onRemovePerformance?.();
        }}
      />
    </>
  );
}
