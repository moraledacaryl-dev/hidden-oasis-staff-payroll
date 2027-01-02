import type { ScheduleActual, ScheduleShift } from "./schedule-types";

function employeeDay(employeeId: number | null | undefined, date: string) {
  return `${employeeId || "unassigned"}:${date.slice(0, 10)}`;
}

/** Project only observed attendance onto its exact planned shift. No punch is inferred from the plan. */
export function enrichScheduleActuals(items: ScheduleShift[], actuals: ScheduleActual[]): ScheduleShift[] {
  const linkedByShift = new Map<number, ScheduleActual[]>();
  const legacyByDay = new Map<string, ScheduleActual[]>();
  const countByDay = new Map<string, number>();
  for (const item of items) {
    const key = employeeDay(item.employee_id, item.shift_date);
    countByDay.set(key, (countByDay.get(key) || 0) + 1);
  }
  for (const actual of actuals) {
    if (actual.attendance_status?.trim().toLowerCase() === "rejected") continue;
    if (actual.scheduled_shift_id) {
      const list = linkedByShift.get(actual.scheduled_shift_id) || [];
      list.push(actual);
      linkedByShift.set(actual.scheduled_shift_id, list);
    } else {
      const key = employeeDay(actual.employee_id, actual.work_date);
      const list = legacyByDay.get(key) || [];
      list.push(actual);
      legacyByDay.set(key, list);
    }
  }
  return items.map((item) => {
    if (!item.employee_id) return item;
    const key = employeeDay(item.employee_id, item.shift_date);
    const candidates = item.id > 0 ? linkedByShift.get(item.id) || [] : [];
    // API rows are newest first; explicitly compare identities and IDs
    // instead of letting a later iteration overwrite the newest valid row.
    const exact = candidates
      .filter((actual) => employeeDay(actual.employee_id, actual.work_date) === key)
      .reduce<ScheduleActual | undefined>((latest, row) => !latest || row.id > latest.id ? row : latest, undefined);
    const legacy = legacyByDay.get(key) || [];
    const actual = exact || (
      !candidates.length && countByDay.get(key) === 1 && legacy.length === 1 ? legacy[0] : undefined
    );
    if (!actual) return item;
    return {
      ...item,
      actual_in: actual.actual_in || null,
      actual_out: actual.actual_out || null,
      actual_status: actual.attendance_status || null,
      actual_source: actual.source || null,
      actual_notes: actual.notes || null,
      is_absent: actual.is_absent || 0,
      absence_type: actual.absence_type || null,
      approved_ot_hours: actual.approved_ot_hours || 0,
    };
  });
}
