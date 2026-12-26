# Reception staffing projection (candidate)

GET /api/v1/integrations/reception/staffing; server-to-server direct loopback only. Explicit STAFF_RECEPTION_STATUS_ENABLED=true and a dedicated STAFF_RECEPTION_STATUS_KEY (32+ random chars) in protected config. Receiver sends X-Staff-Reception-Key. Do not expose to the browser, reuse a Staff owner token, or enable before protected review.

Response contains Manila business date and observed_at, publication status and published shifts overlapping today including previous-date overnight shifts, with canonical staff ID/code/name/department/position and scheduled_now. Only active employees and published snapshots, never unapproved schedule edits. A missing current publication is unavailable, not an empty roster, and a missing previous publication is partial.

Attendance is deliberately separate: current-business-date only, approved explicit records, no legacy schedule impersonating actuals, no future or ambiguous entries, no absence reasons or HR/payroll notes, no raw operational source identifiers beyond canonical employee identity. Records can be open or closed and are not proof of physical presence. Never label an open time log as live clock-in status or infer no attendance from a missing record. Overnight actual records remain unverified by this scoped projection. These APIs do not change schedules, attendance, identities, or employee credentials.

Source read uses SQLite mode=ro plus a single read transaction. Failed/absent sources must remain unavailable. No production switch, keys, or deployment changed in this draft.
