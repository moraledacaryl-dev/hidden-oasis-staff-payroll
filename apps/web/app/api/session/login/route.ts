import { cookies } from "next/headers";
import { apiBaseUrl, backendHeaders } from "@/lib/backend";
import { NextResponse } from "next/server";
import { ACCESS_TOKEN_COOKIE, NAME_COOKIE, OWNER_ACCESS_TOKEN_COOKIE, PENDING_LOGOUT_TOKEN_COOKIE, PENDING_LOGOUT_OWNER_COOKIE, ROLE_COOKIE } from "@/lib/session-client";

export async function POST(request: Request) {
  const store = await cookies();
  if (store.get(PENDING_LOGOUT_TOKEN_COOKIE)?.value || store.get(PENDING_LOGOUT_OWNER_COOKIE)?.value || store.get(ACCESS_TOKEN_COOKIE)?.value || store.get(OWNER_ACCESS_TOKEN_COOKIE)?.value) {
    return NextResponse.json({ ok: false, message: "Finish signing out the previous browser session before signing in." }, { status: 409 });
  }
  const body = await request.json();
  const apiResponse = await fetch(`${apiBaseUrl()}/api/v1/auth/login`, {
    method: "POST",
    headers: await backendHeaders(true, false),
    body: JSON.stringify({
      display_name: body.display_name,
      password: body.password,
      otp: body.otp,
      recovery_code: body.recovery_code,
    }),
    cache: "no-store",
  });

  if (!apiResponse.ok) {
    const failed = await apiResponse.json().catch(() => ({}));
    return NextResponse.json(
      { ok: false, message: failed.detail || "Sign in failed." },
      { status: apiResponse.status },
    );
  }

  const data = await apiResponse.json();
  const result = NextResponse.json({ ok: true, user: data.user });
  const cookieOptions = {
    path: "/",
    httpOnly: true,
    sameSite: "lax" as const,
    secure: process.env.NODE_ENV === "production",
    maxAge: Number(data.expires_in || 43200),
  };
  result.cookies.delete(OWNER_ACCESS_TOKEN_COOKIE);
  result.cookies.set(ACCESS_TOKEN_COOKIE, data.access_token, cookieOptions);
  result.cookies.set(ROLE_COOKIE, data.user.role_key, cookieOptions);
  result.cookies.set(NAME_COOKIE, data.user.display_name, cookieOptions);
  return result;
}
