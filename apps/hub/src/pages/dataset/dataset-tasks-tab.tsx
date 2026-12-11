import { ListPager } from "@/components/list-pager";
import { TASK_PAGE_SIZE, type PackageTaskRow } from "@/lib/api";
import { Input } from "@ageval/shared/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@ageval/shared/components/ui/table";
import { TableColumnPicker } from "@ageval/shared/components/ui/table-column-picker";
import { useTableColumns } from "@ageval/shared/hooks/use-table-columns";
import { formatScore } from "@ageval/shared/lib/utils";

const TASK_OPTIONAL_COLUMNS = [
  { id: "readme", label: "README" },
  { id: "job_count", label: "Recent jobs" },
] as const;
const TASK_OPTIONAL_IDS = TASK_OPTIONAL_COLUMNS.map((col) => col.id);
const TASK_OPTIONAL_DEFAULT: typeof TASK_OPTIONAL_IDS = ["job_count"];

export function DatasetTasksTab({
  taskRows,
  taskTotal,
  tasksLoading,
  taskQuery,
  taskOffset,
  onTaskQueryChange,
  onTaskOffsetChange,
  onOpenTask,
}: {
  taskRows: PackageTaskRow[];
  taskTotal: number;
  tasksLoading: boolean;
  taskQuery: string;
  taskOffset: number;
  onTaskQueryChange: (next: string) => void;
  onTaskOffsetChange: (next: number) => void;
  onOpenTask: (taskId: string) => void;
}) {
  const [taskColumns, setTaskColumns] = useTableColumns(
    "ageval.hub.columns.dataset-tasks",
    TASK_OPTIONAL_IDS,
    TASK_OPTIONAL_DEFAULT,
  );

  if (tasksLoading && taskRows.length === 0 && !taskQuery.trim()) {
    return <p className="text-sm text-mute">Loading tasks…</p>;
  }
  if (taskTotal === 0 && !taskQuery.trim() && !tasksLoading) {
    return <p className="text-sm text-mute">No tasks/ members found.</p>;
  }

  return (
    <div>
      <div className="mb-2 flex items-center gap-2">
        <Input
          value={taskQuery}
          onChange={(e) => {
            onTaskQueryChange(e.target.value);
            if (taskOffset > 0) onTaskOffsetChange(0);
          }}
          placeholder="Search tasks…"
          aria-label="Search tasks"
          className="min-w-0 w-full max-w-sm focus-visible:border-hairline"
        />
        <TableColumnPicker
          className="ml-auto"
          options={TASK_OPTIONAL_COLUMNS}
          value={taskColumns}
          onChange={setTaskColumns}
          ariaLabel="Optional task columns"
        />
      </div>
      {taskRows.length === 0 ? (
        <p className="text-sm text-mute">
          {tasksLoading ? "Loading tasks…" : "No matching tasks."}
        </p>
      ) : (
        <div className="blob-panel overflow-hidden">
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead>Task</TableHead>
                {taskColumns.includes("readme") ? (
                  <TableHead>README</TableHead>
                ) : null}
                {taskColumns.includes("job_count") ? (
                  <TableHead>Recent jobs</TableHead>
                ) : null}
                <TableHead>Last result</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {taskRows.map((row) => {
                const tid = row.task_id;
                return (
                  <TableRow
                    key={tid}
                    className="cursor-pointer"
                    onClick={() => onOpenTask(tid)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        onOpenTask(tid);
                      }
                    }}
                    tabIndex={0}
                    role="link"
                  >
                    <TableCell className="font-medium">{tid}</TableCell>
                    {taskColumns.includes("readme") ? (
                      <TableCell className="text-body">
                        {row.has_readme ? "yes" : "no"}
                      </TableCell>
                    ) : null}
                    {taskColumns.includes("job_count") ? (
                      <TableCell className="tabular">
                        {row.job_count ?? 0}
                      </TableCell>
                    ) : null}
                    <TableCell className="tabular">
                      {row.last_status
                        ? `${row.last_status}${
                            row.last_score != null
                              ? ` · ${formatScore(row.last_score)}`
                              : ""
                          }`
                        : "-"}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      )}
      <ListPager
        offset={taskOffset}
        limit={TASK_PAGE_SIZE}
        total={taskTotal}
        busy={tasksLoading}
        onOffset={onTaskOffsetChange}
      />
    </div>
  );
}
