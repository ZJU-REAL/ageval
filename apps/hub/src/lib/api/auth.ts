/** Hub GitHub web OAuth endpoints. */

import { requestJson } from "./client";

/** Hub browser OAuth (Authorization Code). */
export async function startWebLogin(
  redirectUri: string,
): Promise<{ authorize_url: string; state: string }> {
  return requestJson("/v1/auth/github/web/start", {
    method: "POST",
    body: { redirect_uri: redirectUri },
  });
}

export async function completeWebLogin(opts: {
  code: string;
  state: string;
  redirectUri: string;
}): Promise<{
  token: string;
  github_user?: string;
  github_name?: string;
  github_id?: number;
  avatar_url?: string;
  scopes?: string[];
}> {
  return requestJson("/v1/auth/github/web/callback", {
    method: "POST",
    body: {
      code: opts.code,
      state: opts.state,
      redirect_uri: opts.redirectUri,
    },
  });
}
