import { cookies } from "next/headers";
import { ACCESS_TOKEN_COOKIE, PENDING_LOGOUT_TOKEN_COOKIE, PENDING_LOGOUT_OWNER_COOKIE } from "./session-client";

export function apiBaseUrl(): string {
  return (
    process.env.STAFF_PAYROLL_API_URL ||
    process.env.NEXT_PUBLIC_STAFF_PAYROLL_API_URL ||
    "http://127.0.0.1:8001"
  ).replace(/\/$/, "");
}

export async function backendHeaders(
  json = false,
  includeAuth = true,
): Promise<Record<string, string>> {
  const store = includeAuth ? await cookies() : null;
  if (store?.get(PENDING_LOGOUT_TOKEN_COOKIE)?.value || store?.get(PENDING_LOGOUT_OWNER_COOKIE)?.value) {
    // Fail closed even if a stale browser form attempts an API-key-backed
    // proxy operation while this device's server sign-out is unresolved.
    throw new Error("Server sign-out is pending. Retry secure sign-out.");
  }
  const token = store?.get(ACCESS_TOKEN_COOKIE)?.value;
  return {
    Accept: "application/json",
    ...(json ? { "Content-Type": "application/json" } : {}),
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(process.env.STAFF_PAYROLL_API_KEY
      ? { "X-API-Key": process.env.STAFF_PAYROLL_API_KEY }
      : {}),
  };
}
