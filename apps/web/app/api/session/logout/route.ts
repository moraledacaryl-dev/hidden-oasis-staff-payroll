import { referenceOf } from "@/lib/session-reference";
import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { apiBaseUrl, backendHeaders } from "@/lib/backend";
import { ACCESS_TOKEN_COOKIE, NAME_COOKIE, OWNER_ACCESS_TOKEN_COOKIE, PENDING_LOGOUT_TOKEN_COOKIE, PENDING_LOGOUT_OWNER_COOKIE, ROLE_COOKIE } from "@/lib/session-client";

function clearActive(result: NextResponse) {
  for (const name of [ACCESS_TOKEN_COOKIE, OWNER_ACCESS_TOKEN_COOKIE, ROLE_COOKIE, NAME_COOKIE]) result.cookies.delete(name);
}

export async function POST(request: Request) {
  const body = await request.json().catch(() => ({}));
  const store = await cookies();
  const pendingPrimary = store.get(PENDING_LOGOUT_TOKEN_COOKIE)?.value;
  const pendingOwner = store.get(PENDING_LOGOUT_OWNER_COOKIE)?.value;
  const activePrimary = store.get(ACCESS_TOKEN_COOKIE)?.value;
  const activeOwner = store.get(OWNER_ACCESS_TOKEN_COOKIE)?.value;
  const pendingToken = pendingPrimary || pendingOwner;
  const activeToken = activePrimary || activeOwner;
  // A stale tab must never replace or revoke another employee's browser session.
  if (pendingToken && activeToken) return NextResponse.json({ ok: false, message: "Session state changed. Ask the administrator to resolve the pending sign-out." }, { status: 409 });
  if (body.retry === true && !pendingToken) return NextResponse.json({ ok: false, message: "No pending sign-out. Reload this page." }, { status: 409 });
  const token = pendingToken || activeToken;
  const ownerToken = pendingPrimary ? pendingOwner : (!pendingToken && activePrimary ? activeOwner : undefined);
  if (!token) return NextResponse.json({ ok: false, message: "The signed-in browser changed. Reload this page." }, { status: 409 });
  const reference = referenceOf(token);
  if (body.retry !== true && body.expected_session !== reference) {
    return NextResponse.json({ ok: false, message: "The signed-in account changed. Reload this page." }, { status: 409 });
  }

  let response: Response | null = null;
  let data: { ok?: boolean; revoked?: boolean; detail?: string } = {};
  try {
    response = await fetch(`${apiBaseUrl()}/api/v1/auth/logout`, {
      method: "POST",
      headers: { ...(await backendHeaders(true, false)), Authorization: `Bearer ${token}` },
      body: JSON.stringify({ expected_session: reference, owner_token: ownerToken || null }),
      cache: "no-store",
    });
    data = await response.json().catch(() => ({}));
  } catch {
    // The browser must stop using the authenticated cookie, but preserve the
    // exact credential solely for an explicit retry. Never claim revocation.
  }
  if (response?.status === 409) {
    return NextResponse.json({ ok: false, pending: Boolean(pendingToken), message: data.detail || "Session changed. Sign-out was not confirmed." }, { status: 409 });
  }
  if (!response?.ok || data.ok !== true || data.revoked !== true) {
    const result = NextResponse.json({ ok: false, pending: true, message: "Server sign-out is not confirmed. This browser is locked until you retry." }, { status: 503 });
    clearActive(result);
    const options = { path: "/", httpOnly: true, secure: process.env.NODE_ENV === "production", sameSite: "strict" as const };
    result.cookies.set(PENDING_LOGOUT_TOKEN_COOKIE, token, options);
    if (ownerToken) result.cookies.set(PENDING_LOGOUT_OWNER_COOKIE, ownerToken, options);
    return result;
  }

  const result = NextResponse.json({ ok: true, revoked: true });
  clearActive(result);
  result.cookies.delete(PENDING_LOGOUT_TOKEN_COOKIE);
  result.cookies.delete(PENDING_LOGOUT_OWNER_COOKIE);
  return result;
}
