"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { MobileSection } from "@/components/MobileSection";
import { StatusBadge } from "@/components/StatusBadge";
import { clientRequest } from "@/lib/client-request";

export type HoursItem = {
  id: number; work_date: string; kind: "Overtime" | "Hours correction";
  requested_minutes?: number | null; reason: string; status: string;
  decision_note?: string | null; verification_status: string; verified_ot_hours?: number | null;
  cutoff_locked: boolean; may_review?: boolean; employee_name?: string; employee_code?: string; department?: string;
};

export function hoursTone(status: string): "ok" | "warning" | "danger" | "neutral" {
  return status === "Approved" || status === "Verified" ? "ok" : status === "Pending" || status === "Needs recheck" ? "warning" : status === "Declined" ? "danger" : "neutral";
}

export async function requestHours(url = "/api/staff-hours-requests", body?: Record<string, unknown>) {
  const response = await clientRequest(url, body ? { method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify(body) } : { cache:"no-store" });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Unable to complete the request.");
  return data;
}

export function StaffHoursRequests() {
  const [items,setItems] = useState<HoursItem[]>([]);
  const [kind,setKind] = useState<HoursItem["kind"]>("Overtime");
  const [message,setMessage] = useState("");
  const [failed,setFailed] = useState(false);
  const [busy,setBusy] = useState(false);
  const load = useCallback(async () => { try { const data = await requestHours(); setItems(data.items ?? []); } catch (error) { setFailed(true); setMessage(String((error as Error).message)); } }, []);
  useEffect(() => { void load(); }, [load]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget, values = new FormData(form);
    const duration = String(values.get("minutes") || "");
    setBusy(true); setMessage(""); setFailed(false);
    try {
      await requestHours(undefined,{ operation:"submit", kind, work_date:String(values.get("date") || ""), requested_minutes:duration ? Number(duration) : null, reason:String(values.get("reason") || "") });
      form.reset(); setKind("Overtime"); setMessage("Request submitted."); await load();
    } catch(error) { setFailed(true); setMessage(String((error as Error).message)); }
    finally { setBusy(false); }
  }
  async function withdraw(id:number) {
    setBusy(true); setMessage(""); setFailed(false);
    try { await requestHours(undefined,{operation:"withdraw",id}); setMessage("Request withdrawn."); await load(); }
    catch(error){setFailed(true);setMessage(String((error as Error).message));}
    finally{setBusy(false);}
  }
  return <MobileSection title="Overtime & hours corrections" description="Send a request and check its review status.">
    <section className="staff-two-col" id="my-hours-requests">
      <article className="staff-section">
        <header><div><h2>Request overtime or correction</h2><p>Before or after work. Approval does not confirm payment.</p></div></header>
        <div className="staff-section-body">
          <form className="staff-form" onSubmit={submit}>
            <label>Request type<select value={kind} onChange={e=>setKind(e.target.value as HoursItem["kind"])}><option>Overtime</option><option>Hours correction</option></select></label>
            <label>Work date<input name="date" type="date" required /></label>
            <label>Requested duration (minutes)<input name="minutes" type="number" min="1" max="1440" step="1" required={kind==="Overtime"} /></label>
            <label>Reason<textarea name="reason" rows={3} minLength={3} maxLength={1000} required /></label>
            <button className="button" disabled={busy}>Submit request</button>
          </form>
          {message ? <p className={`form-feedback ${failed ? "is-error" : "is-success"}`} role={failed?"alert":"status"}>{message}</p>:null}
        </div>
      </article>
      <article className="staff-section">
        <header><h2>My requests</h2><StatusBadge label={`${items.filter(i=>i.status==="Pending").length} pending`} tone="warning" /></header>
        <div className="staff-section-body staff-status-list">
          {items.map(item=><div key={item.id} className="staff-status-row" style={{flexWrap:"wrap"}}>
            <div style={{minWidth:0,overflowWrap:"anywhere"}}><strong>{item.work_date} · {item.kind}</strong>
            <small>{item.requested_minutes ? `${item.requested_minutes} min requested` : "Hours correction"}</small>
            <span>{item.reason}</span>{item.decision_note?<small>{item.decision_note}</small>:null}
            {item.cutoff_locked?<small>Cutoff locked · payroll correction required</small>:null}
            <small>Actual verification: {item.verification_status}{item.verified_ot_hours!=null ? ` · ${item.verified_ot_hours.toLocaleString("en-PH")} h approved outside-shift OT`:""}</small>
            </div><div><StatusBadge label={item.status} tone={hoursTone(item.status)} />{item.status==="Pending"?<button type="button" className="button small secondary" disabled={busy} onClick={()=>void withdraw(item.id)}>Withdraw</button>:null}</div>
          </div>)}{!items.length?<p className="staff-empty">No hours requests.</p>:null}
        </div>
      </article>
    </section>
  </MobileSection>;
}
