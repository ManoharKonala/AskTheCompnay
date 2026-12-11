// Runs with Node's built-in test runner: `npm test` (node --test --experimental-strip-types).
import assert from "node:assert/strict";
import { test } from "node:test";

import { base64Url, buildAuthorizeUrl, codeChallenge, parseCallback, randomToken } from "./pkce.ts";

test("code challenge matches the RFC 7636 appendix B example", async () => {
  const verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk";
  assert.equal(await codeChallenge(verifier), "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM");
});

test("random tokens are URL-safe, long enough for a verifier, and unique", () => {
  const a = randomToken();
  const b = randomToken();
  assert.match(a, /^[A-Za-z0-9_-]{43,128}$/);
  assert.notEqual(a, b);
  assert.equal(base64Url(new Uint8Array([251, 255])), "-_8");
});

test("authorize URL carries the PKCE and state parameters", () => {
  const url = new URL(
    buildAuthorizeUrl("https://idp.example.com/auth", {
      clientId: "askthecompany-app",
      redirectUri: "http://localhost:3000/login/callback",
      state: "s1",
      challenge: "c1",
    }),
  );
  assert.equal(url.origin + url.pathname, "https://idp.example.com/auth");
  assert.equal(url.searchParams.get("response_type"), "code");
  assert.equal(url.searchParams.get("client_id"), "askthecompany-app");
  assert.equal(url.searchParams.get("redirect_uri"), "http://localhost:3000/login/callback");
  assert.equal(url.searchParams.get("scope"), "openid profile email");
  assert.equal(url.searchParams.get("state"), "s1");
  assert.equal(url.searchParams.get("code_challenge"), "c1");
  assert.equal(url.searchParams.get("code_challenge_method"), "S256");
});

test("callback returns the code only when the state matches", () => {
  assert.equal(parseCallback("?code=abc&state=s1", "s1"), "abc");
  assert.throws(() => parseCallback("?code=abc&state=evil", "s1"), /state/);
  assert.throws(() => parseCallback("?code=abc&state=s1", null), /state/);
  assert.throws(() => parseCallback("?state=s1", "s1"), /code/);
  assert.throws(
    () => parseCallback("?error=access_denied&error_description=User+cancelled&state=s1", "s1"),
    /User cancelled/,
  );
});
