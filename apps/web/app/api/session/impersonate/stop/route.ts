import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { referenceOf } from "@/lib/session-reference";
import { apiBaseUrl, backendHeaders } from "@/lib/backend";
import {
  ACCESS_TOKEN_COOKIE,
  NAME_COOKIE,
  OWNER_ACCESS_TOKEN_COOKIE,
  ROLE_COOKIE,
} from "@/lib/session-client";

export async function POST(request: Request) {
  const body = await request.json().catch(() => ({}));
  const store = await cookies();
  const ownerToken = store.get(OWNER_ACCESS_TOKEN_COOKIE)?.value;
  const viewedToken = store.get(ACCESS_TOKEN_COOKIE)?.value;
  if (!viewedToken || referenceOf(viewedToken) !== body.expected_session) return NextResponse.json({ ok: false, message: "The signed-in session changed. Reload before returning to Owner." }, { status: 409 });
  if (!ownerToken) {
    return NextResponse.json({ ok: false, message: "Owner session is unavailable." }, { status: 409 });
  }

  const baseHeaders = await backendHeaders(false, false);
  const ownerResponse = await fetch(`${apiBaseUrl()}/api/v1/auth/me`, {
    headers: { ...baseHeaders, Authorization: `Bearer ${ownerToken}` },
    cache: "no-store",
  });
  const ownerData = await ownerResponse.json().catch(() => ({}));
  if (!ownerResponse.ok || ownerData.user?.role_key !== "owner") {
    return NextResponse.json({ ok: false, message: "Owner session is unavailable. Log out securely before signing in again." }, { status: 401 });
  }

  let targetUserId: number | null = null;
  if (viewedToken) {
    const viewedResponse = await fetch(`${apiBaseUrl()}/api/v1/auth/me`, {
      headers: { ...baseHeaders, Authorization: `Bearer ${viewedToken}` },
      cache: "no-store",
    });
    const viewedData = await viewedResponse.json().catch(() => ({}));
    targetUserId = Number(viewedData.user?.id) || null;
  }
  try {
    const revoked = await fetch(`${apiBaseUrl()}/api/v1/auth/logout`, {
      method: "POST",
      headers: { ...(await backendHeaders(true, false)), Authorization: `Bearer ${viewedToken}` },
      body: JSON.stringify({ expected_session: body.expected_session }),
      cache: "no-store",
    });
    const proof = await revoked.json().catch(() => ({}));
    if (!revoked.ok || proof.revoked !== true) return NextResponse.json({ ok: false, message: "Owner view sign-out is not confirmed. Retry before switching accounts." }, { status: 503 });
  } catch {
    return NextResponse.json({ ok: false, message: "Owner view sign-out is not confirmed. Retry before switching accounts." }, { status: 503 });
  }
  await fetch(`${apiBaseUrl()}/api/v1/auth/impersonate/end`, {
    method: "POST",
    headers: { ...(await backendHeaders(true, false)), Authorization: `Bearer ${ownerToken}` },
    body: JSON.stringify({ target_user_id: targetUserId }),
    cache: "no-store",
  }).catch(() => null);

  const result = NextResponse.json({ ok: true, user: ownerData.user });
  const cookieOptions = {
    path: "/",
    httpOnly: true,
    sameSite: "lax" as const,
    secure: process.env.NODE_ENV === "production",
    maxAge: 43200,
  };
  result.cookies.set(ACCESS_TOKEN_COOKIE, ownerToken, cookieOptions);
  result.cookies.set(ROLE_COOKIE, ownerData.user.role_key, cookieOptions);
  result.cookies.set(NAME_COOKIE, ownerData.user.display_name, cookieOptions);
  result.cookies.delete(OWNER_ACCESS_TOKEN_COOKIE);
  return result;
}
