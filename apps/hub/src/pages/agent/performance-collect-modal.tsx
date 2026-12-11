import { useEffect, useState } from "react";

import {
  setPerformanceCollect,
  type PerformanceCollect,
  type PerformanceCollectMode,
} from "@/lib/api";
import { toastError } from "@/lib/toast-error";
import { Button } from "@ageval/shared/components/ui/button";
import { Modal } from "@ageval/shared/components/ui/confirm-dialog";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@ageval/shared/components/ui/select";
import { toast } from "@ageval/shared/components/ui/toast";

function collectDraftFromMode(mode: PerformanceCollectMode): {
  auto: boolean;
  range: "official" | "official_and_personal";
} {
  if (mode === "off") return { auto: false, range: "official" };
  if (mode === "official_and_personal") {
    return { auto: true, range: "official_and_personal" };
  }
  return { auto: true, range: "official" };
}

function modeFromCollectDraft(draft: {
  auto: boolean;
  range: "official" | "official_and_personal";
}): PerformanceCollectMode {
  if (!draft.auto) return "off";
  return draft.range;
}

export function PerformanceCollectModal({
  open,
  agentId,
  token,
  initialMode,
  onClose,
  onSaved,
}: {
  open: boolean;
  agentId: string;
  token: string | null;
  initialMode: PerformanceCollectMode;
  onClose: () => void;
  onSaved: (next: PerformanceCollect) => void;
}) {
  const [draft, setDraft] = useState(() => collectDraftFromMode(initialMode));
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (open) setDraft(collectDraftFromMode(initialMode));
  }, [open, initialMode]);

  async function save() {
    if (!token) return;
    setBusy(true);
    try {
      const next = await setPerformanceCollect(
        agentId,
        modeFromCollectDraft(draft),
        token,
      );
      onSaved(next);
      onClose();
      toast("Performance collection saved");
    } catch (err) {
      toastError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal
      open={open}
      title="Performance collection"
      description="Choose whether this builtin agent auto-collects Dataset Leaderboard Performance. Off means only Maintainer attach or an approved request."
      onClose={onClose}
    >
      <div className="space-y-4">
        <label className="flex items-center gap-2 text-sm text-ink">
          <input
            type="checkbox"
            checked={draft.auto}
            onChange={(event) =>
              setDraft((prev) => ({ ...prev, auto: event.target.checked }))
            }
          />
          Auto-collect from Dataset Leaderboards
        </label>
        <div className="space-y-1.5">
          <p className="text-xs text-mute">Range</p>
          <Select
            value={draft.range}
            onValueChange={(value) =>
              setDraft((prev) => ({
                ...prev,
                range: value as "official" | "official_and_personal",
              }))
            }
            disabled={!draft.auto}
          >
            <SelectTrigger aria-label="Collection range" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="official" mono={false}>
                Official datasets
              </SelectItem>
              <SelectItem value="official_and_personal" mono={false}>
                Official and personal
              </SelectItem>
            </SelectContent>
          </Select>
        </div>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="outline" size="sm" onClick={onClose}>
            Cancel
          </Button>
          <Button
            type="button"
            size="sm"
            disabled={busy}
            onClick={() => void save()}
          >
            Save
          </Button>
        </div>
      </div>
    </Modal>
  );
}
