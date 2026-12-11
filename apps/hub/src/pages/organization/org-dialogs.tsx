import { useState } from "react";

import { Button } from "@ageval/shared/components/ui/button";
import { Input } from "@ageval/shared/components/ui/input";

export type OrgDanger =
  | { kind: "leave" }
  | { kind: "dissolve" }
  | { kind: "remove"; userId: string }
  | { kind: "transfer"; userId: string }
  | { kind: "revoke"; keyId: string };

export function orgDangerCopy(action: OrgDanger): {
  title: string;
  description: string;
  confirmLabel: string;
} {
  if (action.kind === "leave") {
    return {
      title: "Leave organization",
      description:
        "Remove yourself from this organization. You can rejoin later with an invite key.",
      confirmLabel: "Leave",
    };
  }
  if (action.kind === "dissolve") {
    return {
      title: "Dissolve organization",
      description:
        "Permanently delete this org, members, and invite keys. Fails if packages are still published under it.",
      confirmLabel: "Dissolve",
    };
  }
  if (action.kind === "remove") {
    return {
      title: "Remove member",
      description: `Remove @${action.userId} from this organization. They lose access to private org packages.`,
      confirmLabel: "Remove",
    };
  }
  if (action.kind === "transfer") {
    return {
      title: "Transfer ownership",
      description: `Make @${action.userId} the owner. You remain a member.`,
      confirmLabel: "Transfer",
    };
  }
  return {
    title: "Revoke invite key",
    description:
      "This key can no longer be used to join. Existing members are unchanged.",
    confirmLabel: "Revoke",
  };
}

export function AddMemberDialog({
  open,
  busy,
  login,
  onLoginChange,
  onClose,
  onSubmit,
}: {
  open: boolean;
  busy: boolean;
  login: string;
  onLoginChange: (next: string) => void;
  onClose: () => void;
  onSubmit: () => void;
}) {
  if (!open) return null;
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-ink/40"
      role="dialog"
      aria-modal="true"
      aria-labelledby="add-member-title"
      onClick={(e) => {
        if (e.target === e.currentTarget && !busy) onClose();
      }}
    >
      <div className="w-full max-w-md rounded-[14px] border border-hairline bg-canvas shadow-[var(--viewer-shadow-pop)] p-5 space-y-4">
        <div>
          <h2
            id="add-member-title"
            className="text-lg font-semibold tracking-tight text-ink"
          >
            Add member
          </h2>
          <p className="text-sm text-mute mt-1">
            Add by GitHub Id. They join as a member; change the role after if
            needed.
          </p>
        </div>
        <div>
          <label
            htmlFor="add-member-login"
            className="text-sm font-medium text-ink"
          >
            GitHub Id
          </label>
          <Input
            id="add-member-login"
            value={login}
            onChange={(e) => onLoginChange(e.target.value)}
            placeholder="alice"
            className="mt-1.5 text-sm"
            autoFocus
            disabled={busy}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                onSubmit();
              }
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
            disabled={busy || !login.trim()}
            onClick={onSubmit}
          >
            {busy ? "Adding…" : "Add member"}
          </Button>
        </div>
      </div>
    </div>
  );
}

export function InviteKeyRevealDialog({
  revealedKey,
  onClose,
}: {
  revealedKey: string | null;
  onClose: () => void;
}) {
  const [copied, setCopied] = useState(false);
  if (!revealedKey) return null;

  function handleClose() {
    setCopied(false);
    onClose();
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-ink/40"
      role="dialog"
      aria-modal="true"
      aria-labelledby="invite-key-reveal-title"
      onClick={(e) => {
        if (e.target === e.currentTarget) handleClose();
      }}
    >
      <div className="w-full max-w-lg rounded-[14px] border border-hairline bg-canvas shadow-[var(--viewer-shadow-pop)] p-5 space-y-4">
        <div>
          <h2
            id="invite-key-reveal-title"
            className="text-lg font-semibold tracking-tight text-ink"
          >
            Invite key created
          </h2>
          <p className="text-sm text-mute mt-1">
            This is the only time the full key is shown. Copy and store it
            somewhere safe; you cannot view it again.
          </p>
        </div>
        <div className="rounded-[8px] border border-hairline bg-canvas-soft px-3 py-2.5">
          <code className="block font-mono text-sm text-ink break-all select-all">
            {revealedKey}
          </code>
        </div>
        <div className="flex justify-end gap-2">
          <Button
            type="button"
            variant="outline"
            onClick={() => {
              void navigator.clipboard?.writeText(revealedKey).then(() => {
                setCopied(true);
                window.setTimeout(() => setCopied(false), 1500);
              });
            }}
          >
            {copied ? "Copied" : "Copy"}
          </Button>
          <Button type="button" onClick={handleClose}>
            Done
          </Button>
        </div>
      </div>
    </div>
  );
}
