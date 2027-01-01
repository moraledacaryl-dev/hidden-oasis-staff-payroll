import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import test from "node:test";
import ts from "typescript";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const names = {
  ACCESS_TOKEN_COOKIE: "access", OWNER_ACCESS_TOKEN_COOKIE: "owner", PENDING_LOGOUT_TOKEN_COOKIE: "pending",
  PENDING_LOGOUT_OWNER_COOKIE: "pendingOwner", ROLE_COOKIE: "role", NAME_COOKIE: "name",
};
function token(value) { return Buffer.from(JSON.stringify({ sub: value, exp: 4102444800 })).toString("base64url") + ".fictional"; }
function referenceOf(value) { return createHash("sha256").update(Buffer.from(value.split(".")[0], "base64url")).digest("hex"); }

function harness(initial, responder = async () => Response.json({ ok: true, revoked: true })) {
  const jar = new Map(Object.entries(initial));
  const changes = [];
  const calls = [];
  const modules = {
    "next/headers": { cookies: async () => ({ get: name => jar.has(name) ? { value: jar.get(name) } : undefined }) },
    "next/server": { NextResponse: { json: (data, options) => ({
      data, status: options?.status || 200,
      cookies: {
        delete(name) { changes.push(["delete", name]); jar.delete(name); },
        set(name, value, options) { changes.push(["set", name, options]); jar.set(name, value); },
      },
    }) } },
    "@/lib/backend": { apiBaseUrl: () => "https://fictional.invalid", backendHeaders: async () => ({}) },
    "@/lib/session-client": names,
    "@/lib/session-reference": { referenceOf },
  };
  function route(filename) {
    const source = readFileSync(path.join(root, filename), "utf8");
    const output = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
    const exports = {};
    vm.runInNewContext(output, {
      exports, require: name => modules[name], process: { env: { NODE_ENV: "production" } },
      fetch: async (url, init) => { calls.push({ url, init }); return responder(url, init); },
    });
    return exports;
  }
  const logout = route("app/api/session/logout/route.ts");
  const login = route("app/api/session/login/route.ts");
  const request = (body) => ({ json: async () => body });
  return { jar, calls, changes, logout: body => logout.POST(request(body)), login: () => login.POST(request({})) };
}

test("confirmed sign-out revokes exact bearer before deleting cookies", async () => {
  const value = token(1);
  const app = harness({ access: value, role: "staff", name: "Fictional" });
  const result = await app.logout({ expected_session: referenceOf(value) });
  assert.equal(result.status, 200);
  assert.equal(result.data.revoked, true);
  assert.equal(app.calls[0].init.headers.Authorization, `Bearer ${value}`);
  assert.equal(JSON.parse(app.calls[0].init.body).expected_session, referenceOf(value));
  assert.equal(app.jar.size, 0);
});

test("stale rendered session leaves next employee cookie untouched", async () => {
  const next = token(2);
  const app = harness({ access: next, role: "staff" });
  const result = await app.logout({ expected_session: referenceOf(token(1)) });
  assert.equal(result.status, 409);
  assert.equal(app.jar.get("access"), next);
  assert.equal(app.calls.length, 0);
  assert.equal(app.changes.length, 0);
});

test("outage quarantines credentials, blocks login, retry confirms revocation", async () => {
  const value = token(1);
  let available = false;
  const app = harness({ access: value, owner: token(7), role: "staff", name: "Fictional" }, async () => {
    if (!available) throw new Error("Fictional network failure");
    return Response.json({ ok: true, revoked: true });
  });
  const result = await app.logout({ expected_session: referenceOf(value) });
  assert.equal(result.status, 503);
  assert.equal(result.data.pending, true);
  assert.equal(app.jar.has("access"), false);
  assert.equal(app.jar.get("pending"), value);
  assert.equal(app.jar.get("pendingOwner"), token(7));
  assert.equal(app.changes.find(change => change[0] === "set" && change[1] === "pending")[2].httpOnly, true);
  assert.equal((await app.login()).status, 409);
  assert.equal(app.calls.length, 1);
  available = true;
  assert.equal((await app.logout({ retry: true })).data.revoked, true);
  assert.equal(app.jar.size, 0);
  assert.equal(JSON.parse(app.calls[1].init.body).owner_token, token(7));
});

test("a backend success without revocation proof is still unresolved", async () => {
  const value = token(1);
  const app = harness({ access: value }, async () => Response.json({ ok: true }));
  const result = await app.logout({ expected_session: referenceOf(value) });
  assert.equal(result.data.pending, true);
  assert.equal(app.jar.has("pending"), true);
});

test("another active browser session cannot bypass logout on login", async () => {
  const app = harness({ access: token(2) });
  assert.equal((await app.login()).status, 409);
  assert.equal(app.calls.length, 0);
});
