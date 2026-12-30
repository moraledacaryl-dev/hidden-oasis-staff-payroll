"use client";

import { useState } from "react";
import { STAFF_SESSION_CHANGE_KEY } from "@/lib/session-client";

export function ImpersonationBanner({
  targetName,
  targetRole,
  sessionReference,
}: {
  targetName: string;
  targetRole: string;
  sessionReference?: string;
}) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  async function stop() {
    setBusy(true);
    setMessage("");
    const response = await fetch("/api/session/impersonate/stop", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ expected_session: sessionReference }) });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      setMessage(data.message || "Could not restore the Owner session.");
      setBusy(false);
      return;
    }
    try { localStorage.setItem(STAFF_SESSION_CHANGE_KEY, crypto.randomUUID()); } catch { /* storage may be disabled */ }
    window.location.replace("/settings/users");
  }

  return (
    <div className="impersonation-banner" data-impersonation-banner>
      <div>
        <strong>Viewing as {targetName}</strong>
        <span>{targetRole}</span>
      </div>
      <button className="button small" disabled={busy} onClick={stop} type="button">
        {busy ? "Returning..." : "Return to Owner"}
      </button>
      {message ? <span className="error-text">{message}</span> : null}
    </div>
  );
}
