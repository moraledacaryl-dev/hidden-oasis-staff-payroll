import { apiBaseUrl, backendHeaders } from "@/lib/backend";
import { ACCESS_TOKEN_COOKIE, NAME_COOKIE, ROLE_COOKIE } from "@/lib/session-client";
import { NextResponse } from "next/server";

export const dynamic = "force-dynamic";
const allowed = new Set(["catalogue", "profile", "logout", "start", "current", "draft", "check", "report", "trainer", "review", "reset-pin", "prelesson", "video"]);

async function proxy(request: Request, context: { params: Promise<{ action: string }> }) {
  const { action } = await context.params;
  if (process.env.STAFF_PAYROLL_TRAINING !== "1" || !allowed.has(action)) return NextResponse.json({ detail: "Not found" }, { status: 404 });
  const headers = await backendHeaders(true, false);
  if (action === "trainer") headers["X-Training-Key"] = request.headers.get("X-Training-Key") || "";
  const query = ["video","prelesson"].includes(action) && request.method === "GET" ? new URL(request.url).search : "";
  if (action === "video" && request.headers.has("Range")) headers["Range"] = request.headers.get("Range") || "";
  const response = await fetch(`${apiBaseUrl()}/api/v1/training/${action}${query}`, {
    method: request.method, headers, cache: "no-store",
    ...(request.method === "POST" ? { body: await request.text() } : {}),
  });
  if (action === "video") {
    const streamHeaders = new Headers({"Cache-Control":"no-store"});
    for (const name of ["Content-Type","Content-Length","Content-Range","Accept-Ranges"]) {
      const value=response.headers.get(name); if(value) streamHeaders.set(name,value);
    }
    return new NextResponse(response.body,{status:response.status,headers:streamHeaders});
  }
  const data = await response.json().catch(() => ({ detail: "Training is unavailable. Reopen the training app." }));
  // Local training is HTTP loopback. Production session cookie settings stay unchanged.
  const options = { path: "/", httpOnly: true, sameSite: "strict" as const, secure: false, maxAge: 60 * 60 * 24 * 365 };
  const resultData = { ...data };
  delete resultData.profile_token;
  delete resultData.access_token;
  const result = NextResponse.json(resultData, { status: response.status });
  if (response.ok && action === "profile") {
    result.cookies.set("ho_staff_training_profile", data.profile_token, options);
    for (const name of ["ho_staff_training_exercise", ACCESS_TOKEN_COOKIE, NAME_COOKIE, ROLE_COOKIE]) result.cookies.delete(name);
  }
  if (response.ok && action === "start") {
    result.cookies.set("ho_staff_training_exercise", data.exercise_id, options);
    result.cookies.set(ACCESS_TOKEN_COOKIE, data.access_token, { ...options, maxAge: 43200 });
    result.cookies.set(NAME_COOKIE, data.user.display_name, options);
    result.cookies.set(ROLE_COOKIE, data.user.role_key, options);
  }
  if (response.ok && action === "logout") {
    for (const name of ["ho_staff_training_profile", "ho_staff_training_exercise", ACCESS_TOKEN_COOKIE, NAME_COOKIE, ROLE_COOKIE]) result.cookies.delete(name);
  }
  return result;
}

export const GET = proxy;
export const POST = proxy;
