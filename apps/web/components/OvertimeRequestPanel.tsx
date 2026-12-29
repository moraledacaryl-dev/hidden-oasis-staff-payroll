"use client";

import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { clientRequest } from "@/lib/client-request";
import { MobileSection } from "@/components/MobileSection";
import { StatusBadge } from "@/components/StatusBadge";
import type { StaffShift } from "@/components/StaffShiftRequests";

type Item = {
  id: number; shift_date: string; scheduled_start: string; scheduled_end: string;
  requested_minutes: number; reason: string; status: string; decision_reason?: string | null;
  employee_id?: number; independent_reviewer?: boolean; employee_name?: string; department?: string;
};

async function send(body: Record<string, unknown>) {
  const response = await clientRequest("/api/schedule/shifts", {
    method: "POST", headers: { "Content-Type": "application/json" },
    cache: "no-store", body: JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || data?.ok !== true) {
    throw new Error(typeof data?.detail === "string" ? data.detail : "Overtime status unavailable. Refresh to check.");
  }
  return data;
}

type Props = { actorId: number; employeeId: number | null; shifts?: StaffShift[]; reviewer?: boolean; readOnly?: boolean };

export function OvertimeRequestPanel(props: Props) {
  const { actorId, employeeId, reviewer, readOnly } = props;
  return <Requests key={JSON.stringify([actorId, employeeId, reviewer, readOnly])} {...props} />;
}

function Requests({ actorId, employeeId, shifts = [], reviewer, readOnly }: Props) {
  const request = useCallback((body: Record<string, unknown>) => send({
    ...body, expected_actor_id: actorId, expected_employee_id: employeeId,
  }), [actorId, employeeId]);
  const [items, setItems] = useState<Item[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const key = useRef("");
  const sequence = useRef(0);
  const load = useCallback(async () => {
    const current = ++sequence.current;
    setItems(null); setError("");
    try {
      const data = await request({ operation: reviewer ? "overtime_review_list" : "overtime_list" });
      if (!Array.isArray(data.items) || data.items.some((item: Item) =>
        !Number.isSafeInteger(item?.id) || item.id <= 0 ||
        (reviewer && (!item.employee_name || !Number.isSafeInteger(item.employee_id))) ||
        !["Pending", "Withdrawn", "Approved", "Rejected"].includes(item.status))) {
        throw new Error("Request status unavailable.");
      }
      if (current === sequence.current) setItems(data.items);
    } catch (err) {
      if (current !== sequence.current) return;
      setError(err instanceof Error ? err.message : "Could not load requests.");
    }
  }, [request, reviewer]);
  useEffect(() => { void load(); }, [load]);

  async function act(body: Record<string, unknown>, feedback: string, onSuccess?: () => void) {
    setBusy(true); setError(""); setMessage("");
    try {
      const { item } = await request(body);
      const submitted = body.operation === "overtime_submit";
      const expected = submitted ? "Pending" : body.operation === "overtime_withdraw" ? "Withdrawn" : body.decision;
      if (!Number.isSafeInteger(item?.id) || item.id <= 0 || item.status !== expected ||
          (submitted ? item.shift_id !== body.shift_id || item.requested_minutes !== body.minutes || item.reason !== String(body.reason).trim() :
            item.id !== body.request_id) ||
          (body.operation === "overtime_decide" && (!Number.isFinite(Date.parse(item.reviewed_at)) || item.decision_reason !== String(body.reason).trim()))) {
        throw new Error("Update not confirmed. Refresh to check the request.");
      }
      onSuccess?.();
      setMessage(feedback);
      await load();
    } catch (err) {
      setItems(null);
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
      {items && <button type="button" className="button small secondary" disabled={busy}
        onClick={() => { setMessage(""); void load(); }}>Refresh status</button>}
      {readOnly && <p>Read only. Use your own account to make changes.</p>}
      {!reviewer && !readOnly && <form className="form-panel" onSubmit={submit} onChange={() => { key.current = ""; }}>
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
          <article className="staff-section" key={item.id} style={{ overflowWrap: "anywhere" }}>
            <div className="staff-section-body">
              {reviewer && <strong>{item.employee_name} · {item.department}</strong>}
              <div>{item.shift_date} · {item.scheduled_start}–{item.scheduled_end}{item.scheduled_end < item.scheduled_start ? " +1 day" : ""} · {item.requested_minutes} min</div>
              <StatusBadge label={item.status} tone={item.status === "Pending" ? "warning" : item.status === "Approved" ? "ok" : "danger"}/>
              <p>{item.reason}</p>{item.decision_reason && <p>Decision: {item.decision_reason}</p>}
              {!reviewer && !readOnly && item.status === "Pending" && <button type="button" disabled={busy} className="button small secondary"
                onClick={() => void act({ operation: "overtime_withdraw", request_id: item.id }, "Request withdrawn.")}>Withdraw</button>}
              {reviewer && !readOnly && item.status === "Pending" && item.independent_reviewer !== true &&
                <p>{item.independent_reviewer === false ? "Another reviewer must decide this request." : "Reviewer eligibility unavailable."}</p>}
              {reviewer && !readOnly && item.status === "Pending" && item.independent_reviewer === true && <form className="form-panel" onSubmit={(event) => {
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
