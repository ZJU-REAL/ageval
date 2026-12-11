import { useState } from "react";
import { useNavigate } from "react-router-dom";

import { createOrg, joinOrgWithInvite } from "@/lib/api";
import { toastError } from "@/lib/toast-error";
import { DisabledTip } from "@ageval/shared/components/hover-tip";
import { Button } from "@ageval/shared/components/ui/button";
import { FloatingField } from "@ageval/shared/components/ui/floating-field";
import { Input } from "@ageval/shared/components/ui/input";

const ORG_SLUG_RE = /^[a-z0-9]([a-z0-9_-]{0,62}[a-z0-9])?$/;

export function CreateOrgDialog({
  open,
  token,
  onClose,
}: {
  open: boolean;
  token: string | null;
  onClose: () => void;
}) {
  const navigate = useNavigate();
  const [orgName, setOrgName] = useState("");
  const [orgDisplayName, setOrgDisplayName] = useState("");
  const [orgDescription, setOrgDescription] = useState("");
  const [busy, setBusy] = useState(false);

  if (!open) return null;
  const orgNameOk = ORG_SLUG_RE.test(orgName.trim().toLowerCase());

  async function submit() {
    if (!token) return;
    const name = orgName.trim().toLowerCase();
    if (!ORG_SLUG_RE.test(name)) {
      toastError("Slug must be lowercase [a-z0-9][a-z0-9_-]*");
      return;
    }
    setBusy(true);
    try {
      const created = await createOrg(
        {
          name,
          display_name: orgDisplayName.trim() || name,
          description: orgDescription.trim(),
        },
        token,
      );
      onClose();
      setOrgName("");
      setOrgDisplayName("");
      setOrgDescription("");
      navigate(`/organizations/${encodeURIComponent(created.org_id || name)}`);
    } catch (err: unknown) {
      toastError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-ink/40"
      role="dialog"
      aria-modal="true"
      aria-labelledby="create-org-title"
      onClick={(e) => {
        if (e.target === e.currentTarget && !busy) onClose();
      }}
    >
      <div className="w-full max-w-md rounded-[14px] border border-hairline bg-canvas shadow-[var(--viewer-shadow-pop)] p-5 space-y-4">
        <div>
          <h2
            id="create-org-title"
            className="text-lg font-semibold tracking-tight text-ink"
          >
            Create organization
          </h2>
          <p className="text-sm text-mute mt-1">
            You become the owner. Packages publish under this slug.
          </p>
        </div>
        <div>
          <label
            htmlFor="org-name-input"
            className="text-sm font-medium text-ink"
          >
            Slug
          </label>
          <Input
            id="org-name-input"
            value={orgName}
            onChange={(e) => setOrgName(e.target.value)}
            placeholder="my-lab"
            className="mt-1.5 text-sm"
            autoFocus
            disabled={busy}
            maxLength={64}
            onKeyDown={(e) => {
              if (e.key === "Enter") void submit();
            }}
          />
          <p className="mt-1 text-xs text-mute">
            Lowercase letters, digits, hyphen, underscore.
          </p>
        </div>
        <div>
          <label
            htmlFor="org-display-input"
            className="text-sm font-medium text-ink"
          >
            Display name
          </label>
          <Input
            id="org-display-input"
            value={orgDisplayName}
            onChange={(e) => setOrgDisplayName(e.target.value)}
            placeholder="Optional; defaults to the slug"
            className="mt-1.5 text-sm"
            disabled={busy}
            maxLength={80}
            onKeyDown={(e) => {
              if (e.key === "Enter") void submit();
            }}
          />
        </div>
        <FloatingField
          multiline
          id="org-description-input"
          label="Description"
          value={orgDescription}
          onChange={(e) => setOrgDescription(e.target.value)}
          disabled={busy}
          maxLength={500}
        />
        <div className="flex justify-end gap-2">
          <Button
            type="button"
            variant="outline"
            disabled={busy}
            onClick={onClose}
          >
            Cancel
          </Button>
          <DisabledTip
            content={
              busy || orgNameOk || !orgName.trim()
                ? undefined
                : "Slug must be lowercase letters, digits, hyphen, underscore."
            }
          >
            <Button
              type="button"
              disabled={busy || !orgNameOk}
              onClick={() => void submit()}
            >
              {busy ? "Creating…" : "Create"}
            </Button>
          </DisabledTip>
        </div>
      </div>
    </div>
  );
}

export function JoinOrgDialog({
  open,
  token,
  onClose,
  onJoined,
}: {
  open: boolean;
  token: string | null;
  onClose: () => void;
  onJoined: (orgId?: string) => void;
}) {
  const [inviteKey, setInviteKey] = useState("");
  const [busy, setBusy] = useState(false);

  if (!open) return null;

  async function submit() {
    if (!token) return;
    const key = inviteKey.trim();
    if (!key) {
      toastError("Invite key is required");
      return;
    }
    setBusy(true);
    try {
      const joined = await joinOrgWithInvite(key, token);
      onClose();
      setInviteKey("");
      onJoined(joined.org_id);
    } catch (err: unknown) {
      toastError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-ink/40"
      role="dialog"
      aria-modal="true"
      aria-labelledby="join-org-title"
      onClick={(e) => {
        if (e.target === e.currentTarget && !busy) onClose();
      }}
    >
      <div className="w-full max-w-md rounded-[14px] border border-hairline bg-canvas shadow-[var(--viewer-shadow-pop)] p-5 space-y-4">
        <div>
          <h2
            id="join-org-title"
            className="text-lg font-semibold tracking-tight text-ink"
          >
            Join organization
          </h2>
          <p className="text-sm text-mute mt-1">
            Paste an invite key from an org owner. You will join as a member.
          </p>
        </div>
        <div>
          <label
            htmlFor="invite-key-input"
            className="text-sm font-medium text-ink"
          >
            Invite key
          </label>
          <Input
            id="invite-key-input"
            value={inviteKey}
            onChange={(e) => setInviteKey(e.target.value)}
            placeholder="ageval-inv_…"
            className="mt-1.5 text-sm"
            autoFocus
            disabled={busy}
            onKeyDown={(e) => {
              if (e.key === "Enter") void submit();
            }}
          />
        </div>
        <div className="flex justify-end gap-2">
          <Button
            type="button"
            variant="outline"
            disabled={busy}
            onClick={onClose}
          >
            Cancel
          </Button>
          <Button
            type="button"
            disabled={busy || !inviteKey.trim()}
            onClick={() => void submit()}
          >
            {busy ? "Joining…" : "Join"}
          </Button>
        </div>
      </div>
    </div>
  );
}
