"use client";

import { useEffect, useState } from "react";
import { STAFF_SESSION_CHANGE_KEY } from "@/lib/session-client";

export function LogoutButton({ sessionReference }: { sessionReference?: string }) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  useEffect(() => {
    // An account transition invalidates pages rendered in sibling tabs. A
    // hard navigation discards their old client state instead of adopting a
    // new employee's cookie while keeping prior forms visible.
    let baseline: string | null = null;
    try { baseline = localStorage.getItem(STAFF_SESSION_CHANGE_KEY); } catch { /* storage may be disabled */ }
    function onStorage(event: StorageEvent) {
      if (event.key === STAFF_SESSION_CHANGE_KEY && event.newValue !== baseline) window.location.replace("/login");
    }
    function onVisible() {
      if (document.visibilityState !== "visible") return;
      try {
        if (baseline !== localStorage.getItem(STAFF_SESSION_CHANGE_KEY)) window.location.replace("/login");
      } catch { /* server still validates the exact bearer */ }
    }
    function onPageShow(event: PageTransitionEvent) {
      if (event.persisted) window.location.replace("/login");
    }
    window.addEventListener("storage", onStorage);
    window.addEventListener("pageshow", onPageShow);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.removeEventListener("storage", onStorage);
      window.removeEventListener("pageshow", onPageShow);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [sessionReference]);

  async function logout() {
    if (busy || !sessionReference) return;
    setBusy(true);
    setMessage("");
    try {
      const response = await fetch("/api/session/logout", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ expected_session: sessionReference }),
        cache: "no-store",
      });
      const data = await response.json().catch(() => ({}));
      if ((response.ok && data.revoked === true) || data.pending === true) {
        try { localStorage.setItem(STAFF_SESSION_CHANGE_KEY, crypto.randomUUID()); } catch { /* storage may be disabled */ }
        window.location.replace("/login");
        return;
      }
      if (response.status === 409) { window.location.replace("/login"); return; }
      setMessage(data.message || "Sign-out was not confirmed. Retry before sharing this computer.");
    } catch {
      // If the browser cannot reach its own server, it cannot move the
      // HttpOnly cookie to a retry state. Lock the current rendered surface.
      window.location.replace("/login");
      return;
    }
    setBusy(false);
  }

  return (
    <div>
      <button className="primary-button sidebar-button" type="button" disabled={busy || !sessionReference} onClick={logout}>
        {busy ? "Signing out…" : "Log out"}
      </button>
      {!sessionReference ? <p role="alert">Session identity unavailable. Reload before signing out.</p> : null}
      {message ? <p role="alert" className="error-text">{message}</p> : null}
    </div>
  );
}
