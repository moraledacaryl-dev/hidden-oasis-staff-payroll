"use client";

import { useState } from "react";

export function CutoffDateSelector({
  periodStart,
  periodEnd,
  payoutDate,
  latestAllowedEnd,
}: {
  periodStart: string;
  periodEnd: string;
  payoutDate: string;
  latestAllowedEnd: string;
}) {
  const [selectedEnd, setSelectedEnd] = useState(periodEnd);

  return (
    <form className="cutoff-form" method="get">
      <span className="cutoff-toolbar-label">Cutoff</span>
      <div className="field cutoff-field">
        <label htmlFor="cutoff-start">From</label>
        <input
          data-cutoff-start="true"
          data-payroll-cutoff-start="true"
          id="cutoff-start"
          max={latestAllowedEnd}
          name="start"
          type="date"
          defaultValue={periodStart}
        />
      </div>
      <div className="field cutoff-field">
        <label htmlFor="cutoff-end">To</label>
        <input
          data-cutoff-end="true"
          data-payroll-cutoff-end="true"
          id="cutoff-end"
          max={latestAllowedEnd}
          name="end"
          type="date"
          value={selectedEnd}
          onChange={(event) => setSelectedEnd(event.currentTarget.value)}
        />
      </div>
      <div className="field cutoff-field">
        <label htmlFor="payout-date">Payment date</label>
        <input
          data-payroll-payout-date="true"
          id="payout-date"
          min={selectedEnd || undefined}
          aria-describedby="payout-date-help"
          name="payout"
          type="date"
          defaultValue={payoutDate}
        />
      </div>
      <button className="primary-button" type="submit">View</button>
      <span id="payout-date-help" className="muted">Already paid? Use the actual payment date.</span>
    </form>
  );
}
