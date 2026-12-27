import { apiBaseUrl, backendHeaders } from "@/lib/backend";
import { NextResponse } from "next/server";

function normalizeDecision(value: unknown) {
  const decision = String(value || "").trim();
  if (decision === "Approve") return "Approved";
  if (decision === "Reject") return "Rejected";
  return decision;
}

export async function POST(request: Request) {
  const body = await request.json();
  const headers = {
    ...(await backendHeaders(true)),
    "Content-Type": "application/json",
  };
  const response = await fetch(`${apiBaseUrl()}/api/v1/attendance/time-logs/${body.time_log_id}/decision`, {
    method: "POST",
    headers,
    body: JSON.stringify({
      decision: normalizeDecision(body.decision),
      reason: body.reason || "Reviewed from the attendance queue.",
      approved_ot_hours: Number(body.approved_ot_hours || 0),
      ...(body.hours_request_id != null ? { hours_request_id: body.hours_request_id } : {}),
    }),
    cache: "no-store",
  });

  const data = await response.json().catch(() => ({}));
  return NextResponse.json(data, { status: response.status });
}
