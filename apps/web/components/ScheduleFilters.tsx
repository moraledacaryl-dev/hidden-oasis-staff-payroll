"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import type { ReactNode } from "react";
import { preserveScheduleDay, scheduleDayForWeek } from "@/lib/schedule-navigation";
import type { ScheduleEmployee } from "@/lib/schedule-types";
import styles from "@/app/schedule/page.module.css";

export function ScheduleDayLink({ href, children, className }: { href: string; children: ReactNode; className: string }) {
  const searchParams = useSearchParams();
  return <Link className={className} href={preserveScheduleDay(href, searchParams.toString())}>{children}</Link>;
}

export function ScheduleFilters({ days, initialDay, departments, positions, employees, department, position, employeeId }: {
  days: string[];
  initialDay?: string;
  departments: string[];
  positions: string[];
  employees: ScheduleEmployee[];
  department: string;
  position: string;
  employeeId: string;
}) {
  const searchParams = useSearchParams();
  const day = scheduleDayForWeek(days, searchParams.get("day"), initialDay);
  const filtered = department !== "all" || position !== "all" || employeeId !== "all";

  return <details className={styles.filterDisclosure} open={filtered}>
    <summary>Filter schedule</summary>
    <form key={`${department}:${position}:${employeeId}`} className={styles.dropdownFilters} method="get" action="/schedule">
      <input name="week_start" type="hidden" value={days[0]} />
      <input name="day" type="hidden" value={day} />
      <label>Department<select name="department" defaultValue={department}><option value="all">All departments</option>{departments.map((item) => <option key={item} value={item}>{item}</option>)}</select></label>
      <label>Position<select name="position" defaultValue={position}><option value="all">All positions</option>{positions.map((item) => <option key={item} value={item}>{item}</option>)}</select></label>
      <label>Employee<select name="employee_id" defaultValue={employeeId}><option value="all">All employees</option>{employees.map((employee) => <option key={employee.id} value={String(employee.id)}>{employee.full_name}</option>)}</select></label>
      <button className="button" type="submit">Apply</button>
      {filtered ? <Link className="button ghost" href={`/schedule?week_start=${days[0]}&day=${day}`}>Clear</Link> : null}
    </form>
  </details>;
}
