"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { errorMessage, setStoredSession } from "@/lib/api";
import { completeOidcLogin } from "@/lib/oidc";

export default function OidcCallbackPage() {
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);
  // React strict mode runs effects twice in development; the code can only be exchanged once.
  const started = useRef(false);

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    completeOidcLogin(window.location.search)
      .then((user) => {
        setStoredSession(user.username, user.groups);
        router.replace("/");
      })
      .catch((err) => setError(errorMessage(err, "Single sign-on failed")));
  }, [router]);

  return (
    <div className="max-w-md mx-auto py-16 text-center space-y-4">
      {error ? (
        <>
          <h1 className="text-lg font-bold text-white">Single sign-on failed</h1>
          <p role="alert" className="text-sm text-rose-300">{error}</p>
          <Link href="/login" className="inline-block text-sm text-blue-400 hover:text-blue-300">
            Back to sign in
          </Link>
        </>
      ) : (
        <p className="text-sm text-slate-400">Completing single sign-on…</p>
      )}
    </div>
  );
}
