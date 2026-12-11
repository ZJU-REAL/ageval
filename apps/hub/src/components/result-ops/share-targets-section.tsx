import { FieldLabel } from "@/components/field-label";
import type { ResultShare } from "@/lib/api";
import { DisabledTip } from "@ageval/shared/components/hover-tip";
import { Button } from "@ageval/shared/components/ui/button";
import { Input } from "@ageval/shared/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@ageval/shared/components/ui/select";

export function ShareTargetsSection({
  busy,
  targetType,
  targetId,
  shares,
  onTargetTypeChange,
  onTargetIdChange,
  onShare,
  onUnshare,
}: {
  busy: boolean;
  targetType: "org" | "user";
  targetId: string;
  shares: ResultShare[];
  onTargetTypeChange: (next: "org" | "user") => void;
  onTargetIdChange: (next: string) => void;
  onShare: () => void;
  onUnshare: (row: ResultShare) => void;
}) {
  return (
    <div className="space-y-2">
      <FieldLabel hint="Share this suite with an organization or GitHub user.">
        Share with
      </FieldLabel>
      <div className="flex flex-wrap items-center gap-2">
        <Select
          value={targetType}
          onValueChange={(value) => {
            if (value === "org" || value === "user") onTargetTypeChange(value);
          }}
          disabled={busy}
        >
          <SelectTrigger
            aria-label="Share target type"
            className="h-8 min-w-0 w-auto text-xs"
          >
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="org">org</SelectItem>
            <SelectItem value="user">user</SelectItem>
          </SelectContent>
        </Select>
        <Input
          value={targetId}
          onChange={(e) => onTargetIdChange(e.target.value)}
          placeholder={targetType === "org" ? "org-id" : "github-login"}
          className="h-8 min-w-0 flex-1 text-xs"
          disabled={busy}
          onKeyDown={(e) => {
            if (e.key === "Enter") onShare();
          }}
        />
        <DisabledTip
          content={
            busy || targetId.trim()
              ? undefined
              : "Enter an org id or GitHub login first."
          }
        >
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={busy || !targetId.trim()}
            onClick={onShare}
          >
            Share
          </Button>
        </DisabledTip>
      </div>
      {shares.length === 0 ? (
        <p className="text-xs text-mute">Not shared with anyone yet.</p>
      ) : (
        <ul className="divide-y divide-hairline rounded-[14px] border border-hairline bg-canvas">
          {shares.map((row) => (
            <li
              key={`${row.target_type}:${row.target_id}`}
              className="flex items-center justify-between gap-2 px-3 py-1.5"
            >
              <span className="text-xs text-body">
                {row.target_type}/{row.target_id}
              </span>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                disabled={busy}
                onClick={() => onUnshare(row)}
              >
                Revoke
              </Button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
