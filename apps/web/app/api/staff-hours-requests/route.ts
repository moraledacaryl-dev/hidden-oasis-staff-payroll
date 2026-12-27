import { apiBaseUrl, backendHeaders } from "@/lib/backend";
import { NextResponse } from "next/server";

const validId = (id: unknown) => {
  const value = Number(id);
  return Number.isSafeInteger(value) && value > 0 ? value : null;
};
async function forward(path: string, method = "GET", payload?: unknown) {
  const headers = await backendHeaders(method !== "GET");
  const response = await fetch(`${apiBaseUrl()}/api/v1${path}`, {
    headers, method, cache: "no-store",
    ...(method === "GET" ? {} : { body: JSON.stringify(payload ?? {}) }),
  });
  return NextResponse.json(await response.json().catch(() => ({})), { status: response.status });
}
export async function GET(request: Request) {
  const params = new URL(request.url).searchParams;
  if (params.has("actual")) {
    const id = validId(params.get("actual"));
    return id ? forward(`/schedule/hours-requests/${id}/actual`) : NextResponse.json({ detail: "Invalid request." }, { status: 422 });
  }
  return forward(params.get("scope") === "review" ? "/schedule/hours-requests" : "/me/hours-requests");
}
export async function POST(request: Request) {
  const body = await request.json();
  if (body.operation === "submit") {
    return forward("/me/hours-requests", "POST", {
      work_date: body.work_date, kind: body.kind, requested_minutes: body.requested_minutes ?? null, reason: body.reason,
    });
  }
  const id = validId(body.id);
  if (id && body.operation === "withdraw") return forward(`/me/hours-requests/${id}/withdraw`, "POST");
  if (id && body.operation === "decision") {
    return forward(`/schedule/hours-requests/${id}/decision`, "POST", { decision: body.decision, reason: body.reason });
  }
  return NextResponse.json({ detail: "Invalid hours request operation." }, { status: 422 });
}
