import type { RoleKey } from "./types";

export const ROLE_COOKIE = "ho_staff_payroll_role";
export const NAME_COOKIE = "ho_staff_payroll_name";
export const ACCESS_TOKEN_COOKIE = "ho_staff_payroll_access_token";
export const OWNER_ACCESS_TOKEN_COOKIE = "ho_staff_payroll_owner_access_token";
export const PENDING_LOGOUT_TOKEN_COOKIE = "ho_staff_payroll_pending_logout";
export const PENDING_LOGOUT_OWNER_COOKIE = "ho_staff_payroll_pending_logout_owner";
export const STAFF_SESSION_CHANGE_KEY = "ho_staff_session_change";

export function defaultPathForRole(role: RoleKey): string {
  switch (role) {
    case "owner":
      return "/";
    case "payroll":
      return "/payroll";
    case "supervisor":
      return "/";
    case "staff":
      return "/me";
    default:
      return "/";
  }
}

/** Only canonical internal return paths are accepted after signing in. */
export function safePostLoginPath(value: string | null): string | null {
  if (!value || !value.startsWith("/") || value.startsWith("//") || /[\\\u0000-\u001f\u007f]/.test(value)) return null;
  const base = "https://staff-portal.invalid";
  try {
    const target = new URL(value, base);
    // URL normalization can turn dot segments into a leading double slash.
    // Reject encoded separators and controls in the path as well.
    if (target.origin !== base || !target.pathname.startsWith("/") || target.pathname.startsWith("//") ||
        /%(?:2f|5c|25|0[0-9a-f]|1[0-9a-f]|7f)/i.test(target.pathname)) return null;
    return target.pathname + target.search + target.hash;
  } catch {
    return null;
  }
}

export function postLoginDestination(role: RoleKey, next: string | null, passwordRequired: boolean, mfaRequired: boolean): string {
  if (passwordRequired) return "/settings/password";
  if (mfaRequired) return "/settings/security";
  return safePostLoginPath(next) || defaultPathForRole(role);
}
