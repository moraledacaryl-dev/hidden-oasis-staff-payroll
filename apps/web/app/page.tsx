import { MobileSection } from "@/components/MobileSection";
import { payrollCheckHref } from "@/lib/payroll-links";
import Link from "next/link";
import { Users, Wallet, Banknote, ClipboardCheck, Clock3, CalendarPlus, Upload, UserPlus, HandCoins, AlertCircle, type LucideIcon } from "lucide-react";
import { redirect } from "next/navigation";
import { Shell } from "@/components/Shell";
import { StatusBadge } from "@/components/StatusBadge";
import { EmptyState, PageHeading, SectionBody, SectionCard, SectionHeader } from "@/components/UiPrimitives";
import { getAttendanceExceptions, getAttendanceReviews, getEmployees, getMeta, getPayrollPreview, getScheduleWeek, peso } from "@/lib/api";
import { currentCutoff, todayInManilaIso, mondayOfWeek, formatIsoDay } from "@/lib/period";
import { scheduledToday } from "@/lib/dashboard-schedule";
import { currentSession } from "@/lib/session";
import type { AttendanceException, AttendanceReview } from "@/lib/api";
import type { PayrollPreview } from "@/lib/types";
import styles from "./dashboard.module.css";

const dashboardIcons: Record<string, LucideIcon> = { ST: Users, GR: Banknote, NT: Wallet, RV: ClipboardCheck, ON: AlertCircle, ML: Clock3, OT: Clock3, "+": CalendarPlus, UP: Upload, CA: HandCoins };

function Kpi({ code, label, value, foot, trend, warning = false }: { code: string; label: string; value: string | number; foot: string; trend?: string; warning?: boolean }) {
  const Icon = dashboardIcons[code] || Users;
  return <section className={styles.kpiCard}><div className={styles.kpiTop}><span className={styles.kpiIcon}><Icon size={21} strokeWidth={1.7} aria-hidden="true" /></span>{trend ? <StatusBadge label={trend} tone={warning ? "warning" : "ok"} /> : null}</div><div className={styles.kpiLabel}>{label}</div><div className={styles.kpiValue}>{value}</div><div className={styles.kpiFoot}>{foot}</div></section>;
}

function Quick({ href, code, label, detail }: { href: string; code: string; label: string; detail: string }) {
  const Icon = code === "ST" ? UserPlus : dashboardIcons[code] || Users;
  return <Link className={styles.quick} href={href}><span className={styles.qicon}><Icon size={20} strokeWidth={1.7} aria-hidden="true" /></span><span><strong>{label}</strong><span>{detail}</span></span></Link>;
}

export default async function DashboardPage() {
  const session = await currentSession();
  if (!session) redirect("/login");
  if (!["owner", "payroll", "supervisor"].includes(session.role_key)) return <Shell allowedRoles={["owner", "payroll", "supervisor"]}><div /></Shell>;

  const { periodStart, periodEnd } = currentCutoff();
  const canSeePayroll = session.role_key === "owner" || session.role_key === "payroll";
  const today = todayInManilaIso();
  const weekStart = mondayOfWeek(today);
  const [meta, employees, schedule] = await Promise.all([getMeta(), getEmployees(), getScheduleWeek(weekStart).catch(() => null)]);
  const roster = scheduledToday(schedule?.items || [], today);
  let preview: PayrollPreview | null = null;
  let exceptions: AttendanceException[] = [];
  let reviews: AttendanceReview[] = [];

  if (canSeePayroll) preview = await getPayrollPreview(periodStart, periodEnd);
  if (session.role_key !== "payroll") [exceptions, reviews] = await Promise.all([getAttendanceExceptions(periodStart, periodEnd), getAttendanceReviews(periodStart, periodEnd)]);

  const activeEmployees = employees.filter((employee) => !["Inactive", "Terminated", "Separated"].includes(employee.status)).length;
  const blockers = preview?.checks.filter((check) => check.severity === "Blocker").length || 0;
  const warnings = preview?.checks.filter((check) => check.severity === "Warning").length || 0;
  const missing = exceptions.filter((item) => !item.actual_in || !item.actual_out).length;
  const absent = exceptions.filter((item) => item.is_absent).length;
  const otPending = exceptions.filter((item) => item.ot_status === "Pending").length;
  const openCount = preview ? preview.checks.length : exceptions.length;
  const periodQuery = `start=${periodStart}&end=${periodEnd}`;
  const reviewHref = canSeePayroll ? `/payroll?${periodQuery}` : `/attendance/review?${periodQuery}`;
  const reviewStatus = blockers ? "Blocked" : openCount ? "Needs review" : "Checks clear";
  const checkHref = (category: string) => payrollCheckHref(category, session.role_key, periodStart, periodEnd);

  return (
    <Shell allowedRoles={["owner", "payroll", "supervisor"]}>
      <div className={`page ${styles.dashboardPage}`}>
        <PageHeading
          eyebrow="People & payroll"
          title={`Welcome, ${session.display_name.split(" ")[0]}.`}
          description={`${periodStart} — ${periodEnd}`}
          actions={<><Link className="button secondary" href={reviewHref}>Current cutoff</Link><Link className="button" href={canSeePayroll ? "/cutoff" : reviewHref}>{canSeePayroll ? "Latest completed cutoff" : "Review attendance"}</Link></>}
        />

        <section className={styles.heroCard}>
          <div className={styles.heroCopy}><span className="eyebrow">{canSeePayroll ? "Payroll readiness" : "Attendance review"}</span><h2>{openCount ? `${openCount} item${openCount === 1 ? "" : "s"} to review` : "Review queue is clear"}</h2><p>{canSeePayroll ? "Review attendance and payroll checks before finalizing." : "Review missing logs, overtime, and attendance exceptions."}</p><div className={styles.heroActions}><Link className="button" href={reviewHref}>Review now →</Link><Link className="button secondary" href="/schedule">View schedule</Link></div></div>
          <div className={styles.readiness}><ClipboardCheck size={28} strokeWidth={1.5} aria-hidden="true" /><strong>{reviewStatus}</strong><p>{blockers} blocker{blockers === 1 ? "" : "s"} · {openCount} open check{openCount === 1 ? "" : "s"}</p></div>
        </section>

        <MobileSection title="Dashboard totals" description="Staff count and current period figures"><section className={styles.metrics}>
          <Kpi code="ST" label="Active staff" value={activeEmployees} foot={`${meta.employee_count} employee records`} />
          {preview ? <Kpi code="GR" label="Projected gross" value={peso(preview.totals.gross_pay)} foot={`${periodStart} to ${periodEnd}`} /> : <Kpi code="ON" label="Open issues" value={exceptions.length} foot="Attendance exceptions" trend={exceptions.length ? "Needs review" : "Clear"} warning={exceptions.length > 0} />}
          {preview ? <Kpi code="NT" label="Projected net" value={peso(preview.totals.net_pay)} foot="After current deductions" trend="Preview" warning /> : <Kpi code="ML" label="Missing logs" value={missing} foot="Incomplete time records" trend={missing ? "Review" : "Clear"} warning={missing > 0} />}
          {preview ? <Kpi code="RV" label="Items to review" value={openCount} foot={`${blockers} blocker${blockers === 1 ? "" : "s"} · ${warnings} warning${warnings === 1 ? "" : "s"}`} trend={openCount ? "Needs action" : "Clear"} warning={openCount > 0} /> : <Kpi code="OT" label="Pending overtime" value={otPending} foot={`${absent} absent`} trend={otPending ? "Review" : "Clear"} warning={otPending > 0} />}
        </section></MobileSection>

        <SectionCard>
          <SectionHeader title="Scheduled today" description={`${formatIsoDay(today)} · Shifts starting today · Manila time`} actions={<Link href={`/schedule?week_start=${weekStart}`}>View schedule →</Link>} />
          <SectionBody>
            {!schedule ? <p role="status">Today’s schedule is unavailable. <Link href="/schedule">Try the schedule page →</Link></p> : <>
              <div className={styles.rosterSummary}><span><Users size={17} aria-hidden="true" /><strong>{roster.people.length}</strong> employee{roster.people.length === 1 ? "" : "s"} scheduled</span>{roster.unassigned > 0 ? <StatusBadge label={`${roster.unassigned} unassigned shift${roster.unassigned === 1 ? "" : "s"}`} tone="warning" /> : null}</div>
              {roster.people.length ? <ul className={styles.roster}>{roster.people.map((person) => <li key={person.employeeId}>
                <span className={styles.rosterAvatar} aria-hidden="true">{person.name.split(/\s+/).filter(Boolean).slice(0, 2).map((part) => part[0]).join("")}</span>
                <div className={styles.rosterPerson}><strong>{person.name}</strong><span>{person.department || person.shifts[0].position}</span></div>
                <div className={styles.rosterTimes}>{person.shifts.map((shift) => <span key={shift.id}><Clock3 size={13} aria-hidden="true" />{shift.start_time.slice(0, 5)}–{shift.end_time.slice(0, 5)}{shift.is_overnight ? <small>+1 day</small> : null}</span>)}</div>
              </li>)}</ul> : <EmptyState title="No employees scheduled today" description="Assigned shifts will appear here." />}
            </>}
          </SectionBody>
        </SectionCard>

        <section className={styles.twoCol}>
          <SectionCard>
            <SectionHeader title={canSeePayroll ? "Priority review queue" : "Today’s action queue"} actions={<Link href={reviewHref}>View all →</Link>} />
            <SectionBody>
              <div className={styles.queue}>
                {preview ? (
                  preview.checks.length ? preview.checks.slice(0, 4).map((check, index) => (
                    <Link href={checkHref(check.category)} className={styles.queueItem} key={`${check.category}-${index}`}>
                      <span className={`${styles.queueIcon} ${check.severity === "Blocker" ? styles.danger : ""}`}>{check.severity === "Blocker" ? "!" : "?"}</span>
                      <div><strong>{check.category}</strong><p>{check.issue}</p></div>
                      <StatusBadge label={check.severity} tone={check.severity === "Blocker" ? "danger" : "warning"} />
                    </Link>
                  )) : <EmptyState title="No open items" description="The review queue is clear." />
                ) : (
                  exceptions.length ? exceptions.slice(0, 4).map((exception) => (
                    <Link href={reviewHref} className={styles.queueItem} key={exception.id}>
                      <span className={`${styles.queueIcon} ${exception.is_absent ? styles.danger : ""}`}>{exception.is_absent ? "!" : "?"}</span>
                      <div><strong>{exception.full_name}</strong><p>{exception.work_date} · {exception.attendance_status}</p></div>
                      <StatusBadge label={exception.is_absent ? "Absent" : "Review"} tone={exception.is_absent ? "danger" : "warning"} />
                    </Link>
                  )) : <EmptyState title="No open items" description="The review queue is clear." />
                )}
              </div>
            </SectionBody>
          </SectionCard>

          <SectionCard>
            <SectionHeader title="Quick actions" />
            <SectionBody><div className={styles.quickGrid}>{(session.role_key === "owner" || session.role_key === "supervisor") &&
              <Quick href="/schedule#overtime-requests" code="OT" label="Review overtime" detail="Staff requests" />}
              <Quick href="/schedule" code="+" label="Add shift" detail="Schedule staff" /><Quick href="/schedule/import" code="UP" label="Upload logs" detail="Import attendance" /><Quick href="/staff/manage?add=1" code="ST" label="Add employee" detail="Create record" /><Quick href="/cash-advances" code="CA" label="Cash advance" detail="Review request" /></div></SectionBody>
          </SectionCard>
        </section>

        <MobileSection title="Workforce & cutoff details" description="Employee status and current review figures"><section className={styles.lowerGrid}>
          <SectionCard>
            <SectionHeader title="Workforce snapshot" actions={<Link href="/staff">Open staff →</Link>} />
            <SectionBody><div className={styles.summaryList}><div className={styles.summaryRow}><span>Active employees</span><strong>{activeEmployees}</strong></div><div className={styles.summaryRow}><span>Inactive or terminated</span><strong>{Math.max(meta.employee_count - activeEmployees, 0)}</strong></div>{session.role_key !== "payroll" ? <><div className={styles.summaryRow}><span>Reviewed attendance items</span><strong>{reviews.length}</strong></div><div className={styles.summaryRow}><span>Open attendance exceptions</span><strong>{exceptions.length}</strong></div></> : <p>Attendance decisions: General Manager or Owner.</p>}</div></SectionBody>
          </SectionCard>

          <SectionCard>
            <SectionHeader title={canSeePayroll ? "Current cutoff position" : "Attendance position"} />
            <SectionBody><div className={styles.readinessSummary}><div><span>Review status</span><strong>{reviewStatus}</strong></div><div><span>{canSeePayroll ? "Blocking checks" : "Missing logs"}</span><strong>{canSeePayroll ? blockers : missing}</strong></div><div><span>{canSeePayroll ? "Warnings" : "Pending overtime"}</span><strong>{canSeePayroll ? warnings : otPending}</strong></div><div><span>{canSeePayroll ? "Open checks" : "Absences"}</span><strong>{canSeePayroll ? openCount : absent}</strong></div></div></SectionBody>
          </SectionCard>
        </section></MobileSection>
      </div>
    </Shell>
  );
}
