import type { ReactNode } from "react";
import { Navigate, Route, Routes } from "react-router-dom";

import { AgentDetailPage } from "@/pages/AgentDetailPage";
import { AgentsPage } from "@/pages/AgentsPage";
import { AttemptEvidencePage } from "@/pages/AttemptEvidencePage";
import { DatasetDetailPage } from "@/pages/DatasetDetailPage";
import { DatasetsPage } from "@/pages/DatasetsPage";
import { HomePage } from "@/pages/HomePage";
import { LeaderboardPage } from "@/pages/LeaderboardPage";
import { OrganizationDetailPage } from "@/pages/OrganizationDetailPage";
import { OrganizationsPage } from "@/pages/OrganizationsPage";
import { ModelDetailPage } from "@/pages/ModelDetailPage";
import { ModelsPage } from "@/pages/ModelsPage";
import { PluginDetailPage } from "@/pages/PluginDetailPage";
import { PluginsPage } from "@/pages/PluginsPage";
import { ShareAttemptPage } from "@/pages/ShareAttemptPage";
import { ShareSnapshotPage } from "@/pages/ShareSnapshotPage";
import { SuiteDetailPage } from "@/pages/SuiteDetailPage";
import { TaskDetailPage } from "@/pages/TaskDetailPage";
import { UserPage } from "@/pages/UserPage";

/** Shared route table. App passes workspace-only routes (Inbox/login) as children so PeekHost cannot nest them. */
export function HubRoutes({ children }: { children?: ReactNode }) {
  return (
    <Routes>
      <Route path="/" element={<Navigate to="/leaderboard" replace />} />
      <Route path="/home" element={<HomePage />} />
      {children}
      <Route path="/datasets" element={<DatasetsPage />} />
      <Route path="/leaderboard" element={<LeaderboardPage />} />
      <Route path="/datasets/:datasetId" element={<DatasetDetailPage />} />
      <Route
        path="/datasets/:datasetId/suites/:suiteRunId"
        element={<SuiteDetailPage />}
      />
      <Route path="/datasets/:datasetId/tasks/:taskId" element={<TaskDetailPage />} />
      <Route
        path="/datasets/:datasetId/tasks/:taskId/attempts/:runId"
        element={<AttemptEvidencePage />}
      />
      <Route path="/plugins" element={<PluginsPage />} />
      <Route path="/plugins/:pluginId" element={<PluginDetailPage />} />
      <Route path="/agents" element={<AgentsPage />} />
      <Route path="/agents/:agentId" element={<AgentDetailPage />} />
      {/* Model focus is ?model= on the package page, not a nested route. */}
      <Route path="/models" element={<ModelsPage />} />
      <Route path="/models/:modelId" element={<ModelDetailPage />} />
      <Route path="/organizations" element={<OrganizationsPage />} />
      <Route path="/organizations/:orgId" element={<OrganizationDetailPage />} />
      <Route path="/users/:login" element={<UserPage />} />
      <Route path="/s/:token" element={<ShareSnapshotPage />} />
      <Route path="/s/:token/attempts/:runId" element={<ShareAttemptPage />} />
      <Route path="*" element={<Navigate to="/leaderboard" replace />} />
    </Routes>
  );
}
