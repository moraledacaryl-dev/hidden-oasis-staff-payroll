import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdtemp, rm, mkdir, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

const fixture = JSON.parse(process.env.BROWSER_SMOKE_FIXTURE_JSON || "{}");
const base = (process.env.BROWSER_SMOKE_BASE_URL || "http://127.0.0.1:3001").replace(/\/$/, "");
const api = (process.env.STAFF_PAYROLL_API_URL || "http://127.0.0.1:8001").replace(/\/$/, "");
const output = process.env.BROWSER_SMOKE_OUTPUT || path.join(os.tmpdir(), "staff-payroll-browser-smoke");
const browserBin = [process.env.BROWSER_BIN, "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
  "/usr/bin/chromium", "/usr/bin/chromium-browser", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"].find(p => p && existsSync(p));
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const port = Number(process.env.BROWSER_DEBUG_PORT || 9223) + 1;

async function until(fn, label, attempts = 80) {
  for (let i = 0; i < attempts; i++) {
    try { const result = await fn(); if (result) return result; } catch { /* bounded startup or navigation polling */ }
    await delay(150);
  }
  throw new Error(label);
}
function connect(wsUrl) {
  const ws = new WebSocket(wsUrl);
  const pending = new Map();
  let id = 0;
  ws.addEventListener("message", event => {
    const response = JSON.parse(String(event.data));
    if (!response.id || !pending.has(response.id)) return;
    const { resolve, reject } = pending.get(response.id);
    pending.delete(response.id);
    if (response.error) reject(new Error(response.error.message));
    else resolve(response.result || {});
  });
  const ready = new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve, { once: true });
    ws.addEventListener("error", reject, { once: true });
  });
  return { ready, close: () => ws.close(), send(method, params = {}) {
    const key = ++id;
    return new Promise((resolve, reject) => {
      pending.set(key, { resolve, reject });
      ws.send(JSON.stringify({ id: key, method, params }));
    });
  }};
}
async function me(token) {
  return fetch(`${api}/api/v1/auth/me`, { headers: {
    Authorization: `Bearer ${token}`, "X-API-Key": process.env.STAFF_PAYROLL_API_KEY || "",
  } });
}

assert.ok(browserBin && fixture.logout_tokens?.desktop && fixture.logout_tokens?.mobile && fixture.tokens?.staff,
  "Logout browser smoke requires its disposable fixture.");
// Never run against a remote or production service.
assert.ok(["127.0.0.1", "localhost"].includes(new URL(base).hostname) &&
  ["127.0.0.1", "localhost"].includes(new URL(api).hostname), "Logout smoke requires local disposable services.");
const profile = await mkdtemp(path.join(os.tmpdir(), "staff-logout-browser-"));
const browser = spawn(browserBin, ["--headless=new", `--remote-debugging-port=${port}`,
  `--user-data-dir=${profile}`, "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "about:blank"],
{ stdio: "ignore" });
try {
  await until(async () => (await fetch(`http://127.0.0.1:${port}/json/version`)).ok, "Chrome failed to start.");
  await mkdir(output, { recursive: true });
  for (const [name, width, height] of [["desktop", 1440, 900], ["mobile", 390, 844]]) {
    const token = fixture.logout_tokens[name];
    assert.equal((await me(token)).status, 200);
    const target = await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: "PUT" }).then(r => r.json());
    const session = connect(target.webSocketDebuggerUrl);
    await session.ready;
    try {
      await session.send("Page.enable");
      await session.send("Runtime.enable");
      await session.send("Network.enable");
      await session.send("Emulation.setDeviceMetricsOverride", { width, height, mobile: name === "mobile", deviceScaleFactor: 1, scale: 1 });
      for (const [cookie, value] of Object.entries({ ho_staff_payroll_access_token: token, ho_staff_payroll_role: "staff", ho_staff_payroll_name: "Fictional Staff" })) {
        const result = await session.send("Network.setCookie", { name: cookie, value, url: base, httpOnly: true, sameSite: "Lax" });
        assert.equal(result.success, true);
      }
      await session.send("Page.navigate", { url: `${base}/me` });
      const evaluate = async expression => (await session.send("Runtime.evaluate", { expression, returnByValue: true })).result?.value;
      await until(() => evaluate(`document.readyState === "complete" && [...document.querySelectorAll("button")].some(b => b.textContent.trim() === "Log out" && !b.disabled)`), "Logout button is unavailable.");
      await delay(800);
      if (name === "mobile") await evaluate(`document.querySelector('button[aria-label="Open navigation"]')?.click()`);
      const clicked = await until(() => evaluate(`(() => {
        const button = [...document.querySelectorAll("button")].find(b => b.textContent.trim() === "Log out" && !b.disabled);
        if (!button) return false;
        button.scrollIntoView({ block: "center" });
        const r = button.getBoundingClientRect();
        if (r.left < 0 || r.right > innerWidth || r.top < 0 || r.bottom > innerHeight) return false;
        button.click();
        return true;
      })()`), "Logout control not visible at requested viewport.");
      assert.equal(clicked, true);
      await until(() => evaluate(`location.pathname === "/login" && !!document.querySelector('input[autocomplete="username"]')`), "Logout did not reach clean sign-in.");
      assert.equal((await me(token)).status, 401, "Old bearer remained usable after logout.");
      assert.equal((await me(fixture.tokens.staff)).status, 200, "Unrelated session was revoked.");
      const cookies = (await session.send("Network.getCookies", { urls: [base] })).cookies;
      assert.ok(!cookies.some(c => c.name === "ho_staff_payroll_access_token" || c.name === "ho_staff_payroll_pending_logout"), "Logout left an authenticated or pending cookie.");
      const image = await session.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
      await writeFile(path.join(output, `staff-${name}-logout.png`), Buffer.from(image.data, "base64"));
      console.log(`PASS ${name} browser logout: sign-in reached, old bearer denied, separate session retained.`);
    } finally {
      await session.send("Page.close").catch(() => {});
      session.close();
    }
  }
} finally {
  browser.kill("SIGTERM");
  await delay(500);
  if (browser.exitCode === null) browser.kill("SIGKILL");
  await rm(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
}
