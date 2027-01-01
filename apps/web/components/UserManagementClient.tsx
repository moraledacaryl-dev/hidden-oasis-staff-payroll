"use client";
import { formatBusinessDateTime } from "@/lib/period";

import { clientRequest } from "@/lib/client-request";

import { useRouter } from "next/navigation";
import { useState } from "react";
import type { AppUser } from "@/lib/api";
import { defaultPathForRole, STAFF_SESSION_CHANGE_KEY } from "@/lib/session-client";
import type { Employee } from "@/lib/types";
import type { RoleKey } from "@/lib/types";

export function UserManagementClient({ users, employees }: { users: AppUser[]; employees: Employee[] }) {
  const router = useRouter();
  const [message, setMessage] = useState("");
  const [resetUserId, setResetUserId] = useState<number | null>(null);
  const [resetInitial, setResetInitial] = useState("");
  const [temporaryPassword, setTemporaryPassword] = useState("");
  const [busy, setBusy] = useState<number | null>(null);
  const [creating, setCreating] = useState(false);
  const [displayName, setDisplayName] = useState("");
  const [initialPassword, setInitialPassword] = useState("");
  const [role, setRole] = useState("Staff");
  const [editingUser, setEditingUser] = useState<number | null>(null);
  const [loginName, setLoginName] = useState("");
  const [employeeId, setEmployeeId] = useState("");

  async function createUser() {
    if (!displayName.trim()) { setMessage("Enter a login name."); return; }
    if (initialPassword && (initialPassword.length < 12 || initialPassword.length > 128)) { setMessage("Use an initial password of 12 to 128 characters."); return; }
    setCreating(true); setMessage(""); setTemporaryPassword("");
    const createResponse = await clientRequest("/api/settings/users", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ display_name: displayName.trim(), role, employee_id: employeeId ? Number(employeeId) : null, initial_password: initialPassword || null }) });
    const created = await createResponse.json().catch(() => ({}));
    setCreating(false);
    if (!createResponse.ok || !created.ok) {
      setMessage(typeof created.detail === "string" ? created.detail : created.message || "User creation failed.");
      return;
    }
    setTemporaryPassword(created.temporary_password || "");
    setMessage("User created.");
    setDisplayName("");
    setInitialPassword("");
    setEmployeeId("");
    setRole("Staff");
    router.refresh();
  }

  async function saveLoginName(userId: number) {
    if (loginName.trim().length < 2) { setMessage("Enter a login name with at least two characters."); return; }
    setBusy(userId); setMessage("");
    const response = await clientRequest(`/api/settings/users/${userId}/login-name`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ display_name: loginName.trim() }),
    });
    const data = await response.json().catch(() => ({}));
    setBusy(null);
    if (!response.ok || !data.ok) { setMessage(typeof data.detail === "string" ? data.detail : "Could not change login name."); return; }
    setEditingUser(null); setMessage("Login name changed. The password stays the same."); router.refresh();
  }

  async function resetPassword(userId: number) {
    if (resetInitial && (resetInitial.length < 12 || resetInitial.length > 128)) { setMessage("Use 12 to 128 characters."); return; }
    setBusy(userId);
    setMessage("");
    setTemporaryPassword("");
    const response = await clientRequest(`/api/settings/users/${userId}/reset-password`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ initial_password: resetInitial || null }) });
    const data = await response.json().catch(() => ({}));
    setBusy(null);
    if (!response.ok || !data.ok) {
      setMessage(typeof data.detail === "string" ? data.detail : data.message || "Password reset failed.");
      return;
    }
    setTemporaryPassword(data.temporary_password || "");
    setMessage("Temporary password set. Show it once. Staff must change it on next sign-in.");
    setResetUserId(null); setResetInitial("");
    router.refresh();
  }

  async function setActive(userId: number, active: boolean) {
    setBusy(userId);
    setMessage("");
    const response = await clientRequest(`/api/settings/users/${userId}/active`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ active }),
    });
    const data = await response.json().catch(() => ({}));
    setBusy(null);
    if (!response.ok || !data.ok) {
      setMessage(typeof data.detail === "string" ? data.detail : data.message || "User update failed.");
      return;
    }
    setMessage("User updated.");
    router.refresh();
  }

  async function setEmployee(userId: number, employeeId: string) {
    setBusy(userId);
    setMessage("");
    const response = await clientRequest(`/api/settings/users/${userId}/employee`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ employee_id: employeeId ? Number(employeeId) : null }),
    });
    const data = await response.json().catch(() => ({}));
    setBusy(null);
    if (!response.ok || !data.ok) {
      setMessage(typeof data.detail === "string" ? data.detail : data.message || "Employee link failed.");
      return;
    }
    setMessage("Employee link saved.");
    router.refresh();
  }

  async function setRoleForUser(userId: number, nextRole: string) {
    setBusy(userId);
    setMessage("");
    const response = await clientRequest(`/api/settings/users/${userId}/role`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ role: nextRole }),
    });
    const data = await response.json().catch(() => ({}));
    setBusy(null);
    if (!response.ok || !data.ok) {
      setMessage(typeof data.detail === "string" ? data.detail : data.message || "Role update failed.");
      return;
    }
    setMessage("Role updated.");
    router.refresh();
  }

  async function viewAs(user: AppUser) {
    setBusy(user.id);
    setMessage("");
    const response = await clientRequest("/api/session/impersonate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target_user_id: user.id }),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) {
      setMessage(typeof data.detail === "string" ? data.detail : data.message || "Could not open this account view.");
      setBusy(null);
      return;
    }
    try { localStorage.setItem(STAFF_SESSION_CHANGE_KEY, crypto.randomUUID()); } catch { /* storage may be disabled */ }
    window.location.assign(defaultPathForRole(data.user.role_key as RoleKey));
  }

  return (
    <div className="grid">
      <section className="card">
        <div className="panel-title"><div><span className="eyebrow">Owner only</span><h2>Create user</h2></div></div>
        <div className="form-grid">
          <label><span>Login name</span><input value={displayName} onChange={(event) => setDisplayName(event.target.value)} placeholder="Employee login name" /></label>
          <label><span>Role</span><select value={role} onChange={(event) => setRole(event.target.value)}><option value="Staff">Staff</option><option value="General Manager">General Manager</option><option value="Payroll">Payroll Admin</option><option value="Owner">Owner</option></select></label>
          <label><span>Initial password (optional)</span><input type="password" minLength={12} maxLength={128} autoComplete="new-password" value={initialPassword} onChange={e => setInitialPassword(e.target.value)} placeholder="Leave blank to generate" /></label>
          <label><span>Employee</span><select value={employeeId} onChange={(event) => setEmployeeId(event.target.value)}><option value="">Not linked</option>{employees.map((employee) => <option key={employee.id} value={employee.id}>{employee.full_name}</option>)}</select></label>
        </div>
        <div className="action-row"><button className="button" type="button" disabled={creating} onClick={createUser}>{creating ? "Creating…" : "Create user"}</button></div>
      </section>
      {temporaryPassword ? (
        <section className="card soft">
          <span className="eyebrow">Show once</span>
          <h2>Temporary password</h2>
          <p className="copy-box">{temporaryPassword}</p>
        </section>
      ) : null}
      {message ? <p className="form-feedback" role="status">{message}</p> : null}
      <div className="table-wrap user-table">
        <table className="responsive-records">
          <thead><tr><th>User</th><th>Role</th><th>Employee</th><th>Active</th><th>Password</th><th>MFA</th><th>Last login</th><th>Actions</th></tr></thead>
          <tbody>
            {users.map((user) => (
              <tr key={user.id}>
                <td data-label="User">{editingUser === user.id ? <div><label>Login name<input aria-label={`New login name for ${user.display_name}`} value={loginName} maxLength={120} onChange={(event) => setLoginName(event.target.value)} /></label><button type="button" disabled={busy === user.id} onClick={() => saveLoginName(user.id)}>Save</button><button type="button" disabled={busy === user.id} onClick={() => setEditingUser(null)}>Cancel</button></div> : <strong>{user.display_name}</strong>}</td>
                <td data-label="Role">
                  <select aria-label={`Role for ${user.display_name}`} defaultValue={user.role_key} disabled={busy === user.id} onChange={(event) => setRoleForUser(user.id, event.target.value)}>
                    <option value="staff">Staff</option>
                    <option value="supervisor">General Manager</option>
                    <option value="payroll">Payroll Admin</option>
                    <option value="owner">Owner</option>
                  </select>
                </td>
                <td data-label="Employee">
                  <select aria-label={`Employee linked to ${user.display_name}`} defaultValue={user.employee_id || ""} disabled={busy === user.id} onChange={(event) => setEmployee(user.id, event.target.value)}>
                    <option value="">Not linked</option>
                    {employees.map((employee) => <option key={employee.id} value={employee.id}>{employee.full_name}</option>)}
                  </select>
                </td>
                <td data-label="Active">{user.active ? "Yes" : "No"}</td>
                <td data-label="Password">{user.must_change_password ? "Change required" : "Set"}</td>
                <td data-label="MFA">{user.mfa_enabled ? "On" : "Off"}</td>
                <td data-label="Last login">{formatBusinessDateTime(user.last_login_at)}</td>
                <td data-label="Actions">
                  <div className="action-row">
                    <button className="button small ghost" type="button" disabled={busy === user.id || editingUser !== null} onClick={() => { setLoginName(user.display_name); setEditingUser(user.id); }}>Change login name</button>
                    <button className="button small ghost" type="button" disabled={busy === user.id} onClick={() => {setResetUserId(user.id);setResetInitial("");}}>Reset password</button>
                    {resetUserId === user.id && <div className="form-panel"><label>New temporary password (optional)<input type="password" value={resetInitial} autoComplete="new-password" maxLength={128} onChange={event => setResetInitial(event.target.value)} placeholder="Leave blank to generate" /></label><button type="button" disabled={busy === user.id} onClick={() => void resetPassword(user.id)}>Confirm reset</button><button type="button" disabled={busy === user.id} onClick={() => {setResetUserId(null);setResetInitial("");}}>Cancel</button></div>}
                    <button className="button small ghost" type="button" disabled={busy === user.id} onClick={() => setActive(user.id, !user.active)}>{user.active ? "Deactivate" : "Activate"}</button>
                    {user.active && (user.role_key === "supervisor" || (user.role_key === "staff" && user.employee_id)) ? (
                      <button
                        className="button small"
                        data-view-as-role={user.role_key}
                        type="button"
                        disabled={busy === user.id}
                        onClick={() => viewAs(user)}
                      >
                        {busy === user.id ? "Opening..." : "View as"}
                      </button>
                    ) : null}
                  </div>
                </td>
              </tr>
            ))}
            {!users.length ? <tr><td colSpan={8}>No users found.</td></tr> : null}
          </tbody>
        </table>
      </div>
    </div>
  );
}
