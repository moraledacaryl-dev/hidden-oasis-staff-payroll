"use client";

import { clientRequest } from "@/lib/client-request";

import { useMemo, useState } from "react";
import { useSearchParams } from "next/navigation";
import { LogIn } from "lucide-react";
import { postLoginDestination, STAFF_SESSION_CHANGE_KEY } from "@/lib/session-client";
import type { RoleKey } from "@/lib/types";

type SecondFactorMode = "authenticator" | "recovery";

export function LoginForm({ logoutPending = false, priorReference = null }: { logoutPending?: boolean; priorReference?: string | null }) {
  const searchParams = useSearchParams();
  const [displayName, setDisplayName] = useState("");
  const [secret, setSecret] = useState("");
  const [otp, setOtp] = useState("");
  const [recoveryCode, setRecoveryCode] = useState("");
  const [mfaRequired, setMfaRequired] = useState(false);
  const [secondFactorMode, setSecondFactorMode] = useState<SecondFactorMode>("authenticator");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const next = useMemo(() => searchParams.get("next"), [searchParams]);

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setBusy(true);
    const response = await clientRequest("/api/session/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        display_name: displayName,
        password: secret,
        otp: mfaRequired && secondFactorMode === "authenticator" ? otp.trim() || undefined : undefined,
        recovery_code: mfaRequired && secondFactorMode === "recovery" ? recoveryCode.trim() || undefined : undefined,
      }),
    });
    if (!response.ok) {
      const failed = await response.json().catch(() => ({}));
      if (response.status === 428) {
        setMfaRequired(true);
        setOtp("");
        setRecoveryCode("");
        setError("Enter your authenticator code or use a recovery code.");
      } else {
        setError(failed.message || "Sign in failed.");
      }
      setBusy(false);
      return;
    }
    const data = await response.json().catch(() => null);
    if (!data?.user) { setBusy(false); setError("The server response could not be read. Please try again."); return; }
    const actualRole = (data.user?.role_key || "staff") as RoleKey;
    const destination = postLoginDestination(actualRole, next,
      Boolean(data.user?.password_change_required), Boolean(data.user?.mfa_setup_required));
    try { localStorage.setItem(STAFF_SESSION_CHANGE_KEY, crypto.randomUUID()); } catch { /* storage may be disabled */ }
    window.location.replace(destination);
  }

  async function finishLogout() {
    setBusy(true);
    setError("");
    const response = await clientRequest("/api/session/logout", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(logoutPending ? { retry: true } : { expected_session: priorReference }),
    });
    const data = await response.json().catch(() => ({}));
    if (response.ok && data.revoked === true) {
      try { localStorage.setItem(STAFF_SESSION_CHANGE_KEY, crypto.randomUUID()); } catch { /* storage may be disabled */ }
      window.location.replace("/login");
      return;
    }
    if (data.pending && !logoutPending) {
      try { localStorage.setItem(STAFF_SESSION_CHANGE_KEY, crypto.randomUUID()); } catch { /* storage may be disabled */ }
      window.location.replace("/login");
      return;
    }
    setError(data.message || "Server sign-out is not confirmed. Retry before sharing this computer.");
    setBusy(false);
  }

  if (logoutPending || priorReference) {
    return (
      <section className="login-card" aria-label="Previous session sign-out">
        <h1>{logoutPending ? "Sign-out pending" : "Previous session"}</h1>
        <p role="status">{logoutPending ? "This browser is locked. Server sign-out has not been confirmed. Retry before the next employee signs in." : "Finish signing out the previous browser session before signing in."}</p>
        <button className="primary-button" disabled={busy} type="button" onClick={finishLogout}>{busy ? "Signing out…" : logoutPending ? "Retry secure sign-out" : "Sign out previous session"}</button>
        {priorReference && !logoutPending ? <button className="button ghost" type="button" onClick={() => window.location.replace("/")}>Return to current account</button> : null}
        {error ? <p className="badge danger" role="alert">{error}</p> : null}
      </section>
    );
  }

  return (
    <form className="login-card" onSubmit={submit}>
      <div className="brand-mark">HO</div>
      <div className="grid"><span className="eyebrow">Staff Payroll</span><h1>Sign in</h1></div>
      <div className="field"><label htmlFor="displayName">Display name</label><input id="displayName" value={displayName} onChange={(event) => setDisplayName(event.target.value)} autoComplete="username" required /></div>
      <div className="field"><label htmlFor="secret">Password</label><input id="secret" type="password" value={secret} onChange={(event) => setSecret(event.target.value)} autoComplete="current-password" required /></div>

      {mfaRequired ? (
        <div className="grid">
          {secondFactorMode === "authenticator" ? (
            <div className="field">
              <label htmlFor="otp">Authenticator code</label>
              <input
                id="otp"
                value={otp}
                onChange={(event) =>
                  setOtp(event.target.value.replace(/\D/g, "").slice(0, 6))
                }
                inputMode="numeric"
                autoComplete="one-time-code"
                pattern="[0-9]{6}"
                maxLength={6}
                placeholder="123456"
                autoFocus
                required
              />
            </div>
          ) : (
            <div className="field">
              <label htmlFor="recoveryCode">Recovery code</label>
              <input
                id="recoveryCode"
                value={recoveryCode}
                onChange={(event) => setRecoveryCode(event.target.value.toUpperCase())}
                autoComplete="one-time-code"
                placeholder="XXXXXXXX-XXXXXXXX"
                autoFocus
                required
              />
            </div>
          )}

          <button
            className="link-button"
            type="button"
            disabled={busy}
            onClick={() => {
              setSecondFactorMode((current) => current === "authenticator" ? "recovery" : "authenticator");
              setOtp("");
              setRecoveryCode("");
              setError("");
            }}
          >
            {secondFactorMode === "authenticator"
              ? "Use a recovery code instead"
              : "Use authenticator code instead"}
          </button>
        </div>
      ) : null}

      {error ? <p className="badge danger" role="alert">{error}</p> : null}
      <button className="primary-button" type="submit" disabled={busy}>
        <LogIn aria-hidden="true" size={17} />
        {busy
          ? "Signing in..."
          : mfaRequired
            ? "Verify and sign in"
            : "Sign in"}
      </button>
    </form>
  );
}
