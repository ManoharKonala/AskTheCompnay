// Browser side of SSO: OpenID Connect Authorization Code flow with PKCE.
// 1. beginOidcLogin() stores a verifier + state in sessionStorage and redirects to the IdP.
// 2. The IdP redirects back to /login/callback?code=...&state=...
// 3. completeOidcLogin() checks the state, exchanges the code (public client, no secret) and
//    hands the access token to the API, which verifies it and sets the HttpOnly session cookie.
// The access token is never stored by the frontend.
import { API_URL, type SessionUser } from "./api";
import { buildAuthorizeUrl, codeChallenge, parseCallback, randomToken } from "./pkce";

export const AUTH_MODE = (process.env.NEXT_PUBLIC_AUTH_MODE || "local").toLowerCase();
const ISSUER = (process.env.NEXT_PUBLIC_OIDC_ISSUER_URL || "").replace(/\/+$/, "");
const CLIENT_ID = process.env.NEXT_PUBLIC_OIDC_CLIENT_ID || "";

const VERIFIER_KEY = "atc_oidc_verifier";
const STATE_KEY = "atc_oidc_state";

interface Discovery {
  authorization_endpoint: string;
  token_endpoint: string;
}

/** True when the build is configured for SSO; otherwise the button explains what is missing. */
export function oidcConfigured(): boolean {
  return AUTH_MODE === "oidc" && Boolean(ISSUER && CLIENT_ID);
}

function redirectUri(): string {
  return `${window.location.origin}/login/callback`;
}

async function discover(): Promise<Discovery> {
  const res = await fetch(`${ISSUER}/.well-known/openid-configuration`);
  if (!res.ok) throw new Error(`Could not reach the identity provider at ${ISSUER}`);
  const doc = (await res.json()) as Partial<Discovery>;
  if (!doc.authorization_endpoint || !doc.token_endpoint) {
    throw new Error("The identity provider's discovery document is missing its endpoints.");
  }
  return { authorization_endpoint: doc.authorization_endpoint, token_endpoint: doc.token_endpoint };
}

export async function beginOidcLogin(): Promise<void> {
  if (!oidcConfigured()) {
    throw new Error(
      "SSO is not configured. Build the frontend with NEXT_PUBLIC_AUTH_MODE=oidc, " +
        "NEXT_PUBLIC_OIDC_ISSUER_URL and NEXT_PUBLIC_OIDC_CLIENT_ID.",
    );
  }
  const { authorization_endpoint } = await discover();
  const verifier = randomToken();
  const state = randomToken();
  sessionStorage.setItem(VERIFIER_KEY, verifier);
  sessionStorage.setItem(STATE_KEY, state);
  window.location.assign(
    buildAuthorizeUrl(authorization_endpoint, {
      clientId: CLIENT_ID,
      redirectUri: redirectUri(),
      state,
      challenge: await codeChallenge(verifier),
    }),
  );
}

export async function completeOidcLogin(search: string): Promise<SessionUser> {
  const expectedState = sessionStorage.getItem(STATE_KEY);
  const verifier = sessionStorage.getItem(VERIFIER_KEY);
  // One-time values: clear them whatever happens next.
  sessionStorage.removeItem(STATE_KEY);
  sessionStorage.removeItem(VERIFIER_KEY);

  const code = parseCallback(search, expectedState);
  if (!verifier) throw new Error("Sign-in session expired; please start the login again.");

  const { token_endpoint } = await discover();
  const tokenRes = await fetch(token_endpoint, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "authorization_code",
      code,
      redirect_uri: redirectUri(),
      client_id: CLIENT_ID,
      code_verifier: verifier,
    }).toString(),
  });
  if (!tokenRes.ok) throw new Error("The identity provider rejected the sign-in code.");
  const { access_token: accessToken } = (await tokenRes.json()) as { access_token?: string };
  if (!accessToken) throw new Error("The identity provider returned no access token.");

  const sessionRes = await fetch(`${API_URL}/auth/oidc/session`, {
    method: "POST",
    credentials: "include",
    headers: { Authorization: `Bearer ${accessToken}`, "X-Requested-With": "XMLHttpRequest" },
  });
  if (!sessionRes.ok) {
    const err = await sessionRes.json().catch(() => ({ detail: "" }));
    throw new Error(err.detail || "AskTheCompany did not accept this account.");
  }
  return (await sessionRes.json()) as SessionUser;
}
