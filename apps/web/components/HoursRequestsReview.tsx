"use client";

import { useCallback, useEffect, useState } from "react";
import { AttendanceDecisionPanel } from "@/components/AttendanceDecisionPanel";
import { StatusBadge } from "@/components/StatusBadge";
import { hoursTone, HoursItem, requestHours } from "@/components/StaffHoursRequests";
import type { AttendanceException } from "@/lib/api";

type Actual = AttendanceException & { eligible_ot_hours: number | null; verification_blocker?: string | null };

export function HoursRequestsReview() {
  const [items,setItems]=useState<HoursItem[]>([]);
  const [active,setActive]=useState<HoursItem|null>(null);
  const [reason,setReason]=useState("");
  const [actuals,setActuals]=useState<Actual[]|null>(null);
  const [error,setError]=useState("");
  const [busy,setBusy]=useState(false);
  const load=useCallback(async()=>{try{const data=await requestHours("/api/staff-hours-requests?scope=review");setItems(data.items??[]);return data.items as HoursItem[];}catch(e){setError((e as Error).message);return [];}},[]);
  useEffect(()=>{void load();},[load]);
  async function decide(decision:"Approved"|"Declined"){
    if(!active||reason.trim().length<3){setError("Enter a reply for the employee.");return;}
    setBusy(true);setError("");
    try{await requestHours(undefined,{operation:"decision",id:active.id,decision,reason});const rows=await load();setActive(rows.find(row=>row.id===active.id)||null);setReason("");}
    catch(e){setError((e as Error).message);}finally{setBusy(false);}
  }
  async function showActual(id:number){
    setBusy(true);setError("");
    try{const data=await requestHours(`/api/staff-hours-requests?actual=${id}`);setActuals(data.items??[]);}
    catch(e){setError((e as Error).message);}finally{setBusy(false);}
  }
  return <section className="card" id="hours-requests">
    <div className="panel-title"><div><h2>Overtime & hours correction requests</h2><p className="muted">Decide permission first. Review completed actual work separately.</p></div><StatusBadge label={`${items.filter(row=>row.status==="Pending").length} pending`} tone="warning" /></div>
    <div className="table-wrap"><table className="responsive-records"><thead><tr><th>Employee</th><th>Date</th><th>Request</th><th>Status</th><th>Actual review</th><th>Action</th></tr></thead><tbody>
      {items.map(row=><tr key={row.id}><td data-label="Employee" style={{overflowWrap:"anywhere"}}><strong>{row.employee_name}</strong><br/><small>{row.employee_code} · {row.department}</small></td><td data-label="Date">{row.work_date}</td><td data-label="Request">{row.kind}{row.requested_minutes?<><br/>{row.requested_minutes} min</>:null}</td><td data-label="Status"><StatusBadge label={row.status} tone={hoursTone(row.status)}/></td><td data-label="Actual review"><StatusBadge label={row.verification_status} tone={hoursTone(row.verification_status)}/>{row.cutoff_locked?<p className="muted">Cutoff locked</p>:null}</td><td data-label="Action"><button className="button small secondary" type="button" onClick={()=>{setActive(row);setReason("");setActuals(null);setError("");}}>Open</button></td></tr>)}
      {!items.length?<tr><td colSpan={6}>No hours requests.</td></tr>:null}</tbody></table></div>
    {active?<section className="card" style={{marginTop:16}}>
      <div className="panel-title"><div><h3>{active.employee_name} · {active.work_date}</h3><p>{active.kind}: {active.reason}</p></div><button className="button small secondary" onClick={()=>setActive(null)}>Close</button></div>
      {active.decision_note?<p>Decision: {active.decision_note}</p>:null}
      {active.status==="Pending"&&active.may_review?<div className="grid"><label>Reply to employee<textarea value={reason} onChange={e=>setReason(e.target.value)} maxLength={1000}/><small>This reply is visible to the employee. Keep internal attendance evidence in attendance review.</small></label><div className="badge-row"><button className="button" disabled={busy} onClick={()=>void decide("Approved")}>Approve request</button><button className="button secondary" disabled={busy} onClick={()=>void decide("Declined")}>Decline request</button></div></div>:null}
      {active.cutoff_locked?<p className="form-feedback">This cutoff is locked. Review as a payroll correction; no actual hours can be changed from this request.</p>:null}
      {active.may_review&&!active.cutoff_locked&&["Approved","Declined"].includes(active.status)?<div className="grid">
        <button type="button" className="button secondary" disabled={busy} onClick={()=>void showActual(active.id)}>Review completed actual attendance</button>
        {actuals!==null?<div className="grid">{actuals.map(log=><div className="card" key={log.id}>
          <strong>{log.actual_in||"Missing"} → {log.actual_out||"Missing"}</strong>
          {log.verification_blocker?<p className="muted">{log.verification_blocker}</p>:<AttendanceDecisionPanel item={log} triggerLabel="Verify actual hours" hoursRequestId={active.id} maxApprovedOt={log.eligible_ot_hours??0} onVerified={()=>{void load().then(rows=>setActive(rows.find(row=>row.id===active.id)||null));void showActual(active.id);}}/>}
          </div>)}{!actuals.length?<p className="muted">No actual attendance record. Correct the source first.</p>:null}
          <a className="button secondary" href={`/attendance/review?start=${active.work_date}&end=${active.work_date}`}>Open attendance review</a></div>:null}
      </div>:null}
    </section>:null}{error?<p className="form-feedback is-error" role="alert">{error}</p>:null}
  </section>;
}
