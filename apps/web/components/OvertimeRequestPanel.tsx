"use client";

import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { clientRequest } from "@/lib/client-request";
import { MobileSection } from "@/components/MobileSection";
import { StatusBadge } from "@/components/StatusBadge";
import type { StaffShift } from "@/components/StaffShiftRequests";

type Item = {
  id: number; shift_date: string; scheduled_start: string; scheduled_end: string;
  requested_minutes: number; reason: string; status: string; decision_reason?: string | null;
  employee_name?: string; department?: string;
};

async function send(body: Record<string, unknown>) {
  const response = await clientRequest("/api/schedule/shifts", {
    method: "POST", headers: { "Content-Type": "application/json" },
    cache: "no-store", body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || "Overtime request unavailable. Please try again.");
  return data;
}

export function OvertimeRequestPanel({ shifts = [], reviewer = false }: { shifts?: StaffShift[]; reviewer?: boolean }) {
  const [items, setItems] = useState<Item[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const key = useRef("");
  const load = useCallback(async () => {
    setError("");
    try {
      const data = await send({ operation: reviewer ? "overtime_review_list" : "overtime_list" });
      setItems(data.items || []);
    } catch (err) {
      setItems(null);
      setError(err instanceof Error ? err.message : "Could not load requests.");
    }
  }, [reviewer]);
  useEffect(() => { void load(); }, [load]);

  async function act(body: Record<string, unknown>, feedback: string, onSuccess?: () => void) {
    setBusy(true); setError(""); setMessage("");
    try {
      await send(body);
      onSuccess?.();
      setMessage(feedback);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Request was not confirmed.");
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    if (!key.current) key.current = crypto.randomUUID();
    void act({ operation: "overtime_submit", shift_id: Number(fields.get("shift")),
      minutes: Number(fields.get("minutes")), reason: String(fields.get("reason") || ""), request_key: key.current },
      "Overtime request submitted.", () => { key.current = ""; form.reset(); });
  }

  const pending = items?.filter(item => item.status === "Pending").length;
  return <MobileSection title={reviewer ? "Review overtime requests" : "Overtime requests"} description={pending == null ? "Request status unavailable" : pending + " pending"}>
    <section className="card staff-section" id="overtime-requests">
      <header><div><h2>{reviewer ? "Overtime approval" : "Request overtime"}</h2>
        <p>Approval authorizes review; actual payable hours still come from attendance and approved payroll.</p></div></header>
      <div className="staff-section-body">
      {!reviewer && <form className="form-panel" onSubmit={submit} onChange={() => { key.current = ""; }}>
        <label>Published shift<select name="shift" required disabled={busy || !items}><option value="">Choose a shift</option>
          {shifts.map(shift => <option key={shift.id} value={shift.id}>{shift.shift_date} · {shift.start_time}–{shift.end_time}{shift.end_time < shift.start_time ? " +1 day" : ""}</option>)}
        </select></label>
        <label>Requested minutes<input name="minutes" type="number" min={1} max={720} required disabled={busy || !items} /></label>
        <label>Reason<textarea name="reason" minLength={3} maxLength={500} required disabled={busy || !items} /></label>
        <button type="submit" className="button" disabled={busy || !items || !shifts.length}>Submit request</button>
      </form>}
      {error && <p role="alert" className="form-feedback">{error} <button type="button" className="button small secondary" disabled={busy} onClick={() => void load()}>Refresh</button></p>}
      {message && <p role="status" className="form-feedback">{message}</p>}
      {items == null ? <p className="muted">Requests have not been loaded.</p> :
        !items.length ? <p className="muted">No requests yet.</p> : items.map(item => (
          <article className="staff-section" key={item.id}>
            <div className="staff-section-body">
              {reviewer && <strong>{item.employee_name} · {item.department}</strong>}
              <div>{item.shift_date} · {item.scheduled_start}–{item.scheduled_end} · {item.requested_minutes} min</div>
              <StatusBadge label={item.status} tone={item.status === "Pending" ? "warning" : item.status === "Approved" ? "ok" : "danger"}/>
              <p>{item.reason}</p>{item.decision_reason && <p>Decision: {item.decision_reason}</p>}
              {!reviewer && item.status === "Pending" && <button type="button" disabled={busy} className="button small secondary"
                onClick={() => void act({ operation: "overtime_withdraw", request_id: item.id }, "Request withdrawn.")}>Withdraw</button>}
              {reviewer && item.status === "Pending" && <form className="form-panel" onSubmit={(event) => {
                event.preventDefault(); const f = new FormData(event.currentTarget);
                void act({operation:"overtime_decide",request_id:item.id,decision:String(f.get("decision")),reason:String(f.get("reason")||"")}, "Decision recorded. Payroll remains unchanged.");
              }}>
                <label>Decision<select name="decision" required disabled={busy}><option value="">Choose a decision</option><option value="Approved">Approve request</option><option value="Rejected">Reject request</option></select></label>
                <label>Reason<textarea name="reason" minLength={3} maxLength={500} required disabled={busy}/></label>
                <button className="button small" type="submit" disabled={busy}>Save decision</button>
              </form>}
            </div>
          </article>
      ))}
      </div>
    </section>
  </MobileSection>;
}
