import { BrowserRouter, Route } from "react-router-dom";

import { Shell } from "@/components/layout";
import { HubRoutes } from "@/hub-routes";
import { InboxPage } from "@/pages/InboxPage";
import { LoginCallbackPage } from "@/pages/LoginCallbackPage";
import { LoginPage } from "@/pages/LoginPage";

export default function App() {
  return (
    <BrowserRouter useTransitions={false}>
      {/* RR7 wraps location in startTransition by default; URL can move while the tree stays put. */}
      <Shell>
        <HubRoutes>
          <Route path="/inbox" element={<InboxPage />} />
          <Route path="/login" element={<LoginPage />} />
          <Route path="/login/callback" element={<LoginCallbackPage />} />
        </HubRoutes>
      </Shell>
    </BrowserRouter>
  );
}
