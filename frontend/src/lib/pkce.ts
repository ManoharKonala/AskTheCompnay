// Pure helpers for the OAuth 2.0 Authorization Code flow with PKCE (RFC 7636).
// Kept free of browser state and app imports so Node's test runner can exercise them.

export const OIDC_SCOPE = "openid profile email";

export function base64Url(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** A random URL-safe string from 32 bytes (43 characters): used for the verifier and the state. */
export function randomToken(): string {
  const bytes = new Uint8Array(32);
  crypto.getRandomValues(bytes);
  return base64Url(bytes);
}

/** S256 code challenge: base64url(SHA-256(verifier)). */
export async function codeChallenge(verifier: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return base64Url(new Uint8Array(digest));
}

export function buildAuthorizeUrl(
  authorizationEndpoint: string,
  params: { clientId: string; redirectUri: string; state: string; challenge: string },
): string {
  const url = new URL(authorizationEndpoint);
  url.searchParams.set("response_type", "code");
  url.searchParams.set("client_id", params.clientId);
  url.searchParams.set("redirect_uri", params.redirectUri);
  url.searchParams.set("scope", OIDC_SCOPE);
  url.searchParams.set("state", params.state);
  url.searchParams.set("code_challenge", params.challenge);
  url.searchParams.set("code_challenge_method", "S256");
  return url.toString();
}

/** The authorization code from the redirect, after checking the state we sent (CSRF protection). */
export function parseCallback(search: string, expectedState: string | null): string {
  const params = new URLSearchParams(search);
  const error = params.get("error");
  if (error) {
    throw new Error(params.get("error_description") || `Sign-in failed: ${error}`);
  }
  if (!expectedState || params.get("state") !== expectedState) {
    throw new Error("Sign-in state did not match; please start the login again.");
  }
  const code = params.get("code");
  if (!code) {
    throw new Error("The identity provider returned no authorization code.");
  }
  return code;
}
