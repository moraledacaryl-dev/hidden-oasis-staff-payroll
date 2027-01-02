import { MobileSection } from "@/components/MobileSection";
import Link from "next/link";
import { CalendarDays, CalendarClock, ClipboardList, Sun, Clock3, ReceiptText, WalletCards, FileCheck2 } from "lucide-react";
import { redirect } from "next/navigation";
import { Shell } from "@/components/Shell";
import { StatusBadge } from "@/components/StatusBadge";
import { StaffSelfServicePanel } from "@/components/StaffSelfServicePanel";
import { currentSession } from "@/lib/session";
import { apiBaseUrl, backendHeaders, numberText, peso } from "@/lib/api";

type MyPayrollItem = {
  id: number;
  payroll_run_id: number;
  period_start: string;
  period_end: string;
  payout_date: string;
  run_label: string;
  status: string;
  revision_of_run_id?: number | null;
  revision_treatment?: string | null;
  superseded_by_run_id?: number | null;
  regular_hours?: number | null;
  approved_ot_hours?: number | null;
  night_diff_hours?: number | null;
  gross_pay: number;
  total_deductions: number;
  net_pay: number;
};

type MyPayrollResponse = {
  ok: boolean;
  employee: { id: number; name: string; department: string } | null;
  items: MyPayrollItem[];
  version_evidence_available?: boolean;
  message?: string;
};

function hasHours(value: number | null | undefined) {
  return Number(value || 0) > 0;
}

async function loadMyPayroll(): Promise<MyPayrollResponse> {
  const response = await fetch(`${apiBaseUrl()}/api/v1/me/payroll`, {
    headers: await backendHeaders(),
    cache: "no-store",
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) return { ok: false, employee: null, items: [], message: data.detail || "No linked employee record." };
  return data as MyPayrollResponse;
}

export default async function MyPortalPage() {
  const session = await currentSession();
  if (!session) redirect("/login");
  if (!session.is_impersonating && session.password_change_required) redirect("/settings/password");
  if (session.role_key !== "staff") {
    return <Shell allowedRoles={["staff"]}><div /></Shell>;
  }
  const payroll = await loadMyPayroll();
  const latest = payroll.version_evidence_available ? payroll.items.find((item) => !item.superseded_by_run_id) : undefined;

  return (
    <Shell allowedRoles={["staff"]}>
      <div className="page staff-portal">
        <header className="staff-hero">
          <div>
            <span className="eyebrow">My workspace</span>
            <h1>Hi, {session.display_name}.</h1>
            <p className="muted">Your shifts, requests, and pay.</p>
          </div>
          <div className="staff-actions">
            <Link className="button ghost" href="/settings/security">Account</Link>
            <StatusBadge label={payroll.ok ? "employee linked" : "link required"} tone={payroll.ok ? "ok" : "warning"} />
          </div>
        </header>

        <nav className="staff-quick-grid" aria-label="Staff portal sections">
          <a className="staff-quick-link" href="#my-schedule"><CalendarDays size={22} strokeWidth={1.7} aria-hidden="true" /><strong>My schedule</strong><span>Published shifts</span></a>
          <a className="staff-quick-link" href="#my-requests"><ClipboardList size={22} strokeWidth={1.7} aria-hidden="true" /><strong>Shift requests</strong><span>Request a change or swap</span></a>
          <a className="staff-quick-link" href="#overtime-requests"><CalendarClock size={22} strokeWidth={1.7} aria-hidden="true" /><strong>Overtime</strong><span>Request and track approval</span></a>
          <a className="staff-quick-link" href="#my-leave"><Sun size={22} strokeWidth={1.7} aria-hidden="true" /><strong>Leave</strong><span>Balances, requests, and history</span></a>
          <a className="staff-quick-link" href="#my-attendance"><Clock3 size={22} strokeWidth={1.7} aria-hidden="true" /><strong>Approved hours</strong><span>Regular and overtime hours</span></a>
          <a className="staff-quick-link" href="#my-payslips"><ReceiptText size={22} strokeWidth={1.7} aria-hidden="true" /><strong>Payslips</strong><span>Approved and paid payroll</span></a>
          <a className="staff-quick-link" href="#my-cash-advances"><WalletCards size={22} strokeWidth={1.7} aria-hidden="true" /><strong>Cash advances</strong><span>Balances and repayment plans</span></a>
          <a className="staff-quick-link" href="#my-hr-records"><FileCheck2 size={22} strokeWidth={1.7} aria-hidden="true" /><strong>HR records</strong><span>Records shared with you</span></a>
        </nav>

        <MobileSection title="Pay summary" description={latest ? `Latest payroll net ${peso(latest.net_pay)}` : payroll.items.length ? "Current version unavailable" : "No approved payroll yet"}><section className="staff-summary">
          <div className="staff-summary-card"><span>Employee</span><strong>{payroll.employee?.name || "Not linked"}</strong><small>{payroll.employee?.department || payroll.message || "Contact an administrator"}</small></div>
          <div className="staff-summary-card"><span>Visible payslips</span><strong>{payroll.items.length}</strong><small>Approved, paid and locked history</small></div>
          <div className="staff-summary-card"><span>Latest payroll net</span><strong>{latest ? peso(latest.net_pay) : "—"}</strong><small>{latest ? `${latest.period_start} to ${latest.period_end}${latest.revision_treatment === "adjust_paid" ? " · revised total, not a second payment" : ""}` : payroll.items.length ? "Current version unavailable" : "No payroll yet"}</small></div>
          <div className="staff-summary-card"><span>Latest approved hours</span><strong>{latest ? `${numberText(latest.regular_hours)}h` : "—"}</strong><small>{latest && hasHours(latest.approved_ot_hours) ? `${numberText(latest.approved_ot_hours)} OT hours` : "Regular hours"}</small></div>
        </section></MobileSection>

        <StaffSelfServicePanel actorId={session.id} readOnly={Boolean(session.is_impersonating)} />

        <MobileSection title="My payslips" description={`${payroll.items.length} available · Approved employee copies`}><section className="staff-payslip-panel" id="my-payslips">
          <header><div><h2>My payslips</h2><p>Approved, paid and locked payroll history. Superseded versions are historical; a paid adjustment is a revised total, not another full payment.</p></div><StatusBadge label={`${payroll.items.length} visible`} tone="ok" /></header>
          <div className="table-wrap">
            <table className="responsive-records staff-payslip-table">
              <thead><tr><th>Period</th><th>Payout</th><th>Status</th><th>Hours</th><th>Gross</th><th>Deductions</th><th>Net</th><th>Action</th></tr></thead>
              <tbody>
                {payroll.items.map((item) => (
                  <tr key={item.id}>
                    <td data-label="Period"><strong>{item.period_start} to {item.period_end}</strong><br /><span className="muted">{item.run_label || "Regular payroll"}</span></td>
                    <td data-label="Payout">{item.payout_date}</td>
                    <td data-label="Status"><StatusBadge label={item.superseded_by_run_id ? "Superseded · history" : item.status} tone={item.superseded_by_run_id ? "warning" : "ok"} />{item.revision_treatment === "adjust_paid" ? <small className="muted"> Revised payroll total, not a second full payment.</small> : null}</td>
                    <td data-label="Hours"><strong>{numberText(item.regular_hours)} regular hrs</strong>{hasHours(item.approved_ot_hours) ? <><br /><span className="muted">{numberText(item.approved_ot_hours)} OT hrs</span></> : null}{hasHours(item.night_diff_hours) ? <><br /><span className="muted">{numberText(item.night_diff_hours)} ND hrs</span></> : null}</td>
                    <td data-label="Gross">{peso(item.gross_pay)}</td>
                    <td data-label="Deductions">{peso(item.total_deductions)}</td>
                    <td data-label="Net"><strong>{peso(item.net_pay)}</strong></td>
                    <td data-label="Action"><Link className="button small" href={`/me/payslips/${item.id}`}>View payslip</Link></td>
                  </tr>
                ))}
                {!payroll.items.length ? <tr><td colSpan={8} className="staff-empty">{payroll.message || "No payslips yet."}</td></tr> : null}
              </tbody>
            </table>
          </div>
        </section></MobileSection>
      </div>
    </Shell>
  );
}
