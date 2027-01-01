import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

const baseUrl = (process.env.BROWSER_SMOKE_BASE_URL || "http://127.0.0.1:3001").replace(/\/$/, "");
const browserPath = [
  process.env.BROWSER_BIN,
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  "/usr/bin/google-chrome",
  "/usr/bin/google-chrome-stable",
  "/usr/bin/chromium",
  "/usr/bin/chromium-browser",
].find((candidate) => candidate && existsSync(candidate));
const port = Number(process.env.BROWSER_DEBUG_PORT || 9223);
const outputDir = process.env.BROWSER_SMOKE_OUTPUT || path.join(os.tmpdir(), "staff-payroll-browser-smoke");
const smokeFixture = JSON.parse(process.env.BROWSER_SMOKE_FIXTURE_JSON || "{}");
const tokens = smokeFixture.tokens || JSON.parse(process.env.BROWSER_SMOKE_TOKENS_JSON || "{}");
const payrollRunId = Number(smokeFixture.payroll_run_id || 0);
const pages = JSON.parse(
  process.env.BROWSER_SMOKE_PAGES_JSON ||
    JSON.stringify({
      owner: ["/", "/cutoff", "/schedule", "/hr", "/backup", "/settings/users", "/performance-reviews", "/payroll", "/payroll/runs", "/payroll/benefits", "/payslips", "/reports", "/launch", "/controls", "/controls/production-health", "/staff", "/staff/manage"],
      supervisor: ["/", "/attendance", "/schedule/requests", "/cash-advances", "/cash-advances?review=accounting", "/performance-reviews", "/staff"],
      staff: ["/me", "/settings/security"],
    }),
);
if (payrollRunId > 0 && Array.isArray(pages.owner)) {
  pages.owner.push(
    `/payroll/runs/${payrollRunId}`,
    `/payroll/runs/${payrollRunId}/audit`,
    `/payroll/runs/${payrollRunId}/corrections`,
    `/payroll/runs/${payrollRunId}/schedule-changes`,
    `/payroll/runs/${payrollRunId}/reports`,
  );
}
const viewports = [
  { name: "compact-mobile", width: 320, height: 720, mobile: true, scale: 2 },
  { name: "narrow-mobile", width: 360, height: 800, mobile: true, scale: 2 },
  { name: "mobile", width: 390, height: 844, mobile: true, scale: 2 },
  { name: "tablet", width: 820, height: 1180, mobile: true, scale: 2 },
  { name: "desktop", width: 1440, height: 900, mobile: false, scale: 1 },
];
const visibleFailurePatterns = [
  /could not be loaded/i,
  /backup failed/i,
  /verification failed/i,
  /not saved/i,
  /application error/i,
  /internal server error/i,
  /failed to fetch/i,
  /something went wrong/i,
];

function delay(ms) { return new Promise((resolve) => setTimeout(resolve, ms)); }

async function waitForChrome(chrome) {
  const endpoint = `http://127.0.0.1:${port}/json/version`;
  for (let attempt = 0; attempt < 200; attempt += 1) {
    if (chrome.exitCode !== null || chrome.signalCode !== null) {
      throw new Error(`Chrome exited before DevTools became ready (exit=${chrome.exitCode}, signal=${chrome.signalCode}).`);
    }
    try {
      const response = await fetch(endpoint);
      if (response.ok) return;
    } catch {
      // Chrome is still starting.
    }
    await delay(150);
  }
  throw new Error(`Chrome DevTools did not start on port ${port}.`);
}

class CdpSession {
  constructor(url) {
    this.socket = new WebSocket(url);
    this.nextId = 1;
    this.pending = new Map();
    this.events = new Map();
  }
  async open() {
    await new Promise((resolve, reject) => {
      this.socket.addEventListener("open", resolve, { once: true });
      this.socket.addEventListener("error", reject, { once: true });
    });
    this.socket.addEventListener("message", (event) => {
      const message = JSON.parse(String(event.data));
      if (message.id) {
        const pending = this.pending.get(message.id);
        if (!pending) return;
        this.pending.delete(message.id);
        if (message.error) pending.reject(new Error(message.error.message));
        else pending.resolve(message.result || {});
        return;
      }
      const waiters = this.events.get(message.method) || [];
      this.events.delete(message.method);
      for (const resolve of waiters) resolve(message.params || {});
    });
  }
  send(method, params = {}) {
    const id = this.nextId;
    this.nextId += 1;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.socket.send(JSON.stringify({ id, method, params }));
    });
  }
  waitFor(method, timeoutMs = 10000) {
    return new Promise((resolve, reject) => {
      const timeout = setTimeout(() => reject(new Error(`Timed out waiting for ${method}`)), timeoutMs);
      const wrapped = (value) => { clearTimeout(timeout); resolve(value); };
      this.events.set(method, [...(this.events.get(method) || []), wrapped]);
    });
  }
  async close() {
    try { await this.send("Page.close"); }
    finally { this.socket.close(); }
  }
}

async function newPage() {
  const response = await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent("about:blank")}`, { method: "PUT" });
  if (!response.ok) throw new Error(`Could not create Chrome target (${response.status}).`);
  const target = await response.json();
  const session = new CdpSession(target.webSocketDebuggerUrl);
  await session.open();
  await Promise.all([session.send("Page.enable"), session.send("Network.enable"), session.send("Runtime.enable"), session.send("Log.enable")]);
  return session;
}

async function setSessionCookies(session, role, token) {
  const cookieValues = {
    ho_staff_payroll_access_token: token,
    ho_staff_payroll_role: role,
    ho_staff_payroll_name: role === "supervisor" ? "General Manager" : role,
  };
  for (const [name, value] of Object.entries(cookieValues)) {
    const result = await session.send("Network.setCookie", { name, value, url: baseUrl, httpOnly: true, sameSite: "Lax" });
    if (!result.success) throw new Error(`Could not set ${name}.`);
  }
}

async function inspectPage(session, role, route, viewport) {
  await session.send("Emulation.setDeviceMetricsOverride", { width: viewport.width, height: viewport.height, deviceScaleFactor: viewport.scale, mobile: viewport.mobile, scale: viewport.scale });
  await setSessionCookies(session, role, tokens[role]);
  const loaded = session.waitFor("Page.loadEventFired");
  await session.send("Page.navigate", { url: `${baseUrl}${route}` });
  await loaded;
  await delay(1200);
  const evaluation = await session.send("Runtime.evaluate", {
    returnByValue: true,
    expression: `(() => {
      const root = document.documentElement;
      const text = document.body?.innerText || "";
      const pageOverflow = root.scrollWidth > window.innerWidth + 1;
      const isIntentionalScrollRegion = (element) => {
        for (let node = element; node && node !== document.body; node = node.parentElement) {
          const classes = String(node.className || "");
          if (classes.includes("boardScroll") || classes.includes("matrixGrid") || node.classList?.contains("table-wrap")) return true;
          // Horizontal scrolling is intentional only for explicitly known
          // dense workspaces. Do not exempt every overflow:auto container:
          // that would let accidental desktop tables survive on phones.
          if (node.hasAttribute?.("data-intentional-horizontal-scroll")) return true;
        }
        return false;
      };
      const isHiddenOffCanvas = (element) => {
        for (let node = element; node && node !== document.body; node = node.parentElement) {
          const style = getComputedStyle(node);
          if (style.display === "none" || style.visibility === "hidden") return true;
          // Responsive tables retain clipped headers for screen readers. Their
          // descendants have layout boxes but are not visible overflow.
          if (style.clipPath === "inset(50%)" && node.clientWidth <= 1 && node.clientHeight <= 1) return true;
          if (style.position === "fixed") {
            const rect = node.getBoundingClientRect();
            if (rect.right <= 0 || rect.left >= window.innerWidth) return true;
          }
        }
        return false;
      };
      const visibleProblems = [...document.querySelectorAll("body *")].filter((element) => {
        const style = getComputedStyle(element);
        if (style.position === "fixed" || style.position === "absolute") return false;
        if (isHiddenOffCanvas(element)) return false;
        if (isIntentionalScrollRegion(element)) return false;
        const rect = element.getBoundingClientRect();
        return rect.width > 0 && (rect.right > window.innerWidth + 2 || rect.left < -2);
      }).slice(0, 10).map((element) => ({ tag: element.tagName, className: String(element.className || "").slice(0, 100), text: String(element.textContent || "").trim().slice(0, 80) }));
      const criticalClippingProblems = [...document.querySelectorAll(".roleSwitch, [class*='roleSwitch'], .employee-payroll-person strong, .request-person strong, .review-preview span")].filter((element) => {
        if (isHiddenOffCanvas(element)) return false;
        const style = getComputedStyle(element);
        const rect = element.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) return false;
        const clipped = element.scrollWidth > element.clientWidth + 1 || element.scrollHeight > element.clientHeight + 1;
        const intentionalClamp = Number.parseInt(style.webkitLineClamp || "0", 10) > 0;
        return clipped && !intentionalClamp;
      }).slice(0, 10).map((element) => ({ className: String(element.className || "").slice(0, 100), text: String(element.textContent || "").trim().slice(0, 100), clientWidth: element.clientWidth, scrollWidth: element.scrollWidth, clientHeight: element.clientHeight, scrollHeight: element.scrollHeight }));
      const scheduleClippingProblems = [...document.querySelectorAll("[data-schedule-cell-text]")].filter((element) => (
        element.scrollWidth > element.clientWidth + 1 || element.scrollHeight > element.clientHeight + 1
      )).slice(0, 10).map((element) => ({
        className: String(element.className || "").slice(0, 100),
        text: String(element.textContent || "").trim().slice(0, 80),
        clientWidth: element.clientWidth,
        scrollWidth: element.scrollWidth,
        clientHeight: element.clientHeight,
        scrollHeight: element.scrollHeight,
      }));
      return { href: location.href, title: document.title, text, pageOverflow, scrollWidth: root.scrollWidth, clientWidth: root.clientWidth, visibleProblems, criticalClippingProblems, scheduleClippingProblems, hasNextError: Boolean(document.querySelector("nextjs-portal")) };
    })()`,
  });
  const result = evaluation.result?.value || {};
  // This informational badge describes an unsaved preview, not a failed save.
  const failureText = (result.text || "").replace(/Preview · not saved/g, "Preview");
  const matchedFailureText = visibleFailurePatterns.find((pattern) => pattern.test(failureText))?.toString() || null;
  const screenshot = await session.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
  const slug = route === "/" ? "dashboard" : route.replace(/^\/|\/$/g, "").replaceAll("/", "-").replace(/[^a-zA-Z0-9_-]/g, "-");
  const file = path.join(outputDir, `${role}-${viewport.name}-${slug}.png`);
  await writeFile(file, Buffer.from(screenshot.data, "base64"));
  // The screenshot fixture includes a fully paid advance with a synthetic
  // missing Staff outbox. Verify the filtered review page retains its
  // exception and its distinction between "paid" and "cash posted".
  const accountingQueueCheck = route === "/cash-advances?review=accounting"
    ? Boolean(
        result.text?.includes("Accounting handoff review") &&
        result.text?.includes("1 manual repayment") &&
        result.text?.includes("₱1,200.00") &&
        result.text?.includes("Manual repayment requires Staff Accounting handoff review") &&
        result.text?.includes("Show all advances")
      )
    : true;
  let staffQuickNavigation = null;
  if (role === "staff" && route === "/me") {
    const targets = ["my-schedule", "my-requests", "overtime-requests", "my-leave", "my-attendance", "my-payslips", "my-cash-advances", "my-hr-records"];
    staffQuickNavigation = [];
    for (const target of targets) {
      const clicked = await session.send("Runtime.evaluate", {
        returnByValue: true,
        expression: `(() => {
          const link = document.querySelector('.staff-quick-grid a[href="#${target}"]');
          if (!link || !document.getElementById("${target}")) return false;
          link.click();
          return true;
        })()`,
      });
      await delay(200);
      const check = await session.send("Runtime.evaluate", {
        returnByValue: true,
        expression: `(() => {
          const target = document.getElementById("${target}");
          const rect = target?.getBoundingClientRect();
          return {
            target: "${target}",
            clicked: ${Boolean(clicked.result?.value)},
            hashMatches: location.hash === "#${target}",
            visible: Boolean(rect && rect.width > 0 && rect.height > 0),
            noPageOverflow: document.documentElement.scrollWidth <= innerWidth + 1,
          };
        })()`,
      });
      staffQuickNavigation.push(check.result?.value || {});
    }
    await session.send("Runtime.evaluate", { expression: "history.replaceState(null, '', location.pathname); window.scrollTo(0, 0);" });
  }
  let scheduleDropPrompt = null;
  if (role === "owner" && route === "/schedule") {
    const dragStartEvaluation = await session.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const source = document.querySelector('[draggable="true"]');
        if (!source) return { started: false };
        source.dispatchEvent(new DragEvent("dragstart", { bubbles: true, cancelable: true, dataTransfer: new DataTransfer() }));
        return { started: true };
      })()`,
    });
    await delay(100);
    const dragEvaluation = await session.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const source = document.querySelector('[draggable="true"]');
        const sourceCell = source?.closest("[data-schedule-cell]");
        const target = [...document.querySelectorAll('[data-schedule-cell]')].find((cell) => (
          cell !== sourceCell &&
          !cell.querySelector('[draggable="true"]')
        ));
        if (!${Boolean(dragStartEvaluation.result?.value?.started)} || !source || !target) return { dispatched: false };
        const transfer = new DataTransfer();
        target.dispatchEvent(new DragEvent("dragover", { bubbles: true, cancelable: true, dataTransfer: transfer }));
        target.dispatchEvent(new DragEvent("drop", { bubbles: true, cancelable: true, dataTransfer: transfer }));
        source.dispatchEvent(new DragEvent("dragend", { bubbles: true, cancelable: true, dataTransfer: transfer }));
        return { dispatched: true };
      })()`,
    });
    await delay(200);
    const promptEvaluation = await session.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const dialog = [...document.querySelectorAll('[role="dialog"]')].find((candidate) => {
          const titleId = candidate.getAttribute("aria-labelledby");
          const title = titleId ? document.getElementById(titleId) : null;
          return title?.textContent?.trim() === "Move or copy shift?";
        });
        const buttons = dialog ? [...dialog.querySelectorAll("button")].map((button) => button.textContent?.trim() || button.getAttribute("aria-label")) : [];
        const rect = dialog?.getBoundingClientRect();
        return {
          dispatched: ${Boolean(dragEvaluation.result?.value?.dispatched)},
          visible: Boolean(dialog && rect && rect.width > 0 && rect.height > 0),
          buttons,
          fitsViewport: Boolean(rect && rect.left >= 0 && rect.top >= 0 && rect.right <= window.innerWidth && rect.bottom <= window.innerHeight),
        };
      })()`,
    });
    scheduleDropPrompt = promptEvaluation.result?.value || {};
    const promptScreenshot = await session.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
    await writeFile(
      path.join(outputDir, `${role}-${viewport.name}-${slug}-move-copy.png`),
      Buffer.from(promptScreenshot.data, "base64"),
    );
    await session.send("Runtime.evaluate", {
      expression: `document.querySelector('[role="dialog"] button:last-of-type')?.click()`,
    });
  }
  let absenceDrawer = null;
  if (role === "owner" && route === "/schedule") {
    // Open the same canonical shift drawer staff use, including phone date
    // navigation. Do not submit an attendance mutation during browser smoke.
    const prepare = await session.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const canonical = document.querySelector('[draggable="true"]');
        if (!canonical) return null;
        const cell = canonical.closest("[data-schedule-cell]");
        const day = cell?.getAttribute("data-schedule-cell")?.split(":").at(-1);
        if (window.innerWidth <= 720 && day) {
          const url = new URL(location.href);
          url.searchParams.set("day", day);
          history.replaceState(null, "", url.pathname + url.search);
        }
        return day;
      })()`,
    });
    await delay(250);
    const opened = await session.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const card = window.innerWidth <= 720
          ? [...document.querySelectorAll(".schedule-phone-shift")].find(el => el.getBoundingClientRect().width > 0)
          : document.querySelector('[draggable="true"]');
        if (!card) return false;
        card.click();
        return true;
      })()`,
    });
    let absenceOpened = false;
    for (let attempt = 0; attempt < 20 && !absenceOpened; attempt++) {
      await delay(150);
      const clicked = await session.send("Runtime.evaluate", {
        returnByValue: true,
        expression: `(() => {
          const trigger = [...document.querySelectorAll('[role="dialog"] button')].find(el => el.textContent?.trim() === "Confirm absent");
          if (!trigger || trigger.disabled) return false;
          trigger.click(); return true;
        })()`,
      });
      absenceOpened = Boolean(clicked.result?.value);
    }
    await delay(150);
    const checked = await session.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const dialog = document.querySelector('[role="dialog"]');
        const form = dialog?.querySelector('form:has([name="absence_reason"])');
        const bounds = dialog?.getBoundingClientRect();
        return {
          visible: Boolean(form && bounds && bounds.width > 0 && bounds.height > 0),
          fitsWidth: Boolean(bounds && bounds.left >= 0 && bounds.right <= innerWidth + 1),
          requiredEvidence: Boolean(form?.querySelector('[name="absence_reason"][required]') && form?.querySelector('[name="absence_evidence"][required]') && form?.querySelector('[name="absence_confirmation"][required]')),
          emptyInvalid: Boolean(form && !form.checkValidity()),
          hasExplicitAction: Boolean([...dialog?.querySelectorAll("button") || []].some(el => el.textContent?.trim() === "Confirm absence")),
        };
      })()`,
    });
    absenceDrawer = {
      prepared: Boolean(prepare.result?.value),
      opened: Boolean(opened.result?.value),
      absenceOpened,
      ...checked.result?.value,
    };
    const evidence = await session.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
    await writeFile(path.join(outputDir, `${role}-${viewport.name}-${slug}-absence.png`), Buffer.from(evidence.data, "base64"));
    await session.send("Runtime.evaluate", {
      expression: `[...document.querySelectorAll('[role="dialog"] button')].find(el => el.textContent?.trim() === "Cancel")?.click()`,
    });
  }
  let benefitsDetails = null;
  if (route === "/payroll/benefits") {
    const details = await session.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const trigger = [...document.querySelectorAll("details > summary")].find(node => node.textContent.includes("Employee due"));
        if (!trigger) return null;
        trigger.click();
        trigger.scrollIntoView({ block: "start", behavior: "instant" });
        const panel = trigger.parentElement;
        const rect = panel.getBoundingClientRect();
        return { open: panel.open, fitsWidth: rect.left >= 0 && rect.right <= innerWidth && panel.scrollWidth <= panel.clientWidth + 2, hasContributions: ["SSS", "PhilHealth", "Pag-IBIG", "Source payroll runs"].every(text => panel.textContent.includes(text)), canRecord: [...panel.querySelectorAll("button")].some(button => button.textContent.includes("Record paid separately")) };
      })()`,
    });
    benefitsDetails = details.result?.value || null;
    if (benefitsDetails) {
      const screenshot = await session.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
      await writeFile(path.join(outputDir, `${role}-${viewport.name}-${slug}-employee.png`), Buffer.from(screenshot.data, "base64"));
    }
  }
  if (route === "/") {
    await session.send("Runtime.evaluate", { expression: `[...document.querySelectorAll("h2")].find(node => node.textContent === "Scheduled today")?.scrollIntoView({block:"start",behavior:"instant"})` });
    const screenshot = await session.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
    await writeFile(path.join(outputDir, `${role}-${viewport.name}-${slug}-roster.png`), Buffer.from(screenshot.data, "base64"));
  }
  let interactiveSurface = null;
  const interactiveConfig = (
    (route === "/attendance/review" && ["owner", "supervisor"].includes(role))
      ? { triggerText: "Review", expectedActions: ["Cancel", "Save decision"], name: "attendance-decision" }
      : (route === "/schedule/requests" && role === "supervisor")
        ? { selector: ".request-row", expectedActions: ["Close"], name: "shift-request-review" }
        : (route === "/cash-advances" && role === "owner")
          ? { triggerText: "Edit details", expectedActions: ["Close", "Save details"], name: "cash-advance-edit" }
          : (route === "/payroll/benefits" && benefitsDetails?.canRecord)
            ? { triggerText: "Record paid separately", expectedActions: ["Cancel", "Record payment"], name: "benefit-payment" }
            : null
  );
  if (interactiveConfig) {
    const opened = await session.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const config = ${JSON.stringify(interactiveConfig)};
        const trigger = config.selector
          ? document.querySelector(config.selector)
          : [...document.querySelectorAll("button, a")].find((node) => node.textContent?.trim() === config.triggerText);
        if (!trigger) return false;
        trigger.click();
        return true;
      })()`,
    });
    if (opened.result?.value) {
      await delay(250);
      const surfaceEvaluation = await session.send("Runtime.evaluate", {
        returnByValue: true,
        expression: `(() => {
          const dialog = document.querySelector('[role="dialog"]');
          const rect = dialog?.getBoundingClientRect();
          const buttons = dialog ? [...dialog.querySelectorAll("button")].map((button) => button.textContent?.trim() || button.getAttribute("aria-label")) : [];
          return {
            opened: true,
            visible: Boolean(dialog && rect && rect.width > 0 && rect.height > 0),
            fitsViewport: Boolean(rect && rect.left >= 0 && rect.top >= 0 && rect.right <= window.innerWidth && rect.bottom <= window.innerHeight),
            buttons,
          };
        })()`,
      });
      interactiveSurface = { name: interactiveConfig.name, expectedActions: interactiveConfig.expectedActions, ...(surfaceEvaluation.result?.value || {}) };
      const surfaceScreenshot = await session.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
      await writeFile(path.join(outputDir, `${role}-${viewport.name}-${slug}-${interactiveConfig.name}.png`), Buffer.from(surfaceScreenshot.data, "base64"));
      await session.send("Runtime.evaluate", { expression: `document.querySelector('[role="dialog"] button[aria-label*="Close"], [role="dialog"] button:last-of-type')?.click()` });
    } else {
      // An empty attendance exception queue has no decision trigger to open.
      // This is expected for clean fixture periods, not a broken dialog.
      if (interactiveConfig.name !== "attendance-decision") {
        interactiveSurface = { name: interactiveConfig.name, expectedActions: interactiveConfig.expectedActions, opened: false, visible: false, fitsViewport: false, buttons: [] };
      }
    }
  }

  let cutoffWorkflow = null;
  if (role === "owner" && route === "/cutoff") {
    const cutoffEvaluation = await session.send("Runtime.evaluate", {
      returnByValue: true,
      expression: `(() => {
        const selector = document.querySelector("[data-cutoff-selector]");
        const start = document.querySelector('[data-cutoff-start="true"]');
        const end = document.querySelector('[data-cutoff-end="true"]');
        const payout = document.querySelector('[data-payroll-payout-date="true"]');
        const periodStart = selector?.getAttribute("data-period-start");
        const periodEnd = selector?.getAttribute("data-period-end");
        const endDate = periodEnd ? new Date(periodEnd + "T00:00:00Z") : null;
        const monthEnd = endDate ? new Date(Date.UTC(endDate.getUTCFullYear(), endDate.getUTCMonth() + 1, 0)).getUTCDate() : 0;
        const isFirstHalf = periodEnd?.endsWith("-14") && periodStart?.endsWith(String(new Date(Date.UTC(endDate.getUTCFullYear(), endDate.getUTCMonth(), 0)).getUTCDate()).padStart(2, "0"));
        const isSecondHalf = periodStart?.endsWith("-15") && Number(periodEnd?.slice(-2)) === monthEnd - 1;
        const expectedPayout = isFirstHalf ? periodEnd.slice(0, 8) + "15" : isSecondHalf ? periodEnd.slice(0, 8) + String(monthEnd).padStart(2, "0") : null;
        return {
          payoutMatchesCanonical: expectedPayout ? payout?.value === expectedPayout : true,
          selector: Boolean(selector),
          start: Boolean(start?.value),
          end: Boolean(end?.value),
          payout: Boolean(payout?.value),
          completedDefault: selector?.getAttribute("data-period-complete") === "true",
          createDraft: [...document.querySelectorAll("button")].some((button) => button.textContent?.includes("Create payroll draft") && !button.disabled),
        };
      })()`,
    });
    cutoffWorkflow = cutoffEvaluation.result?.value || {};
  }
  let impersonationWorkflow = null;
  if (role === "owner" && route === "/settings/users") {
    const accountResults = [];
    for (const targetRole of ["supervisor", "staff"]) {
      const loadedAsTarget = session.waitFor("Page.loadEventFired");
      const started = await session.send("Runtime.evaluate", {
        returnByValue: true,
        expression: `(() => {
          const button = document.querySelector('[data-view-as-role="${targetRole}"]');
          if (!button) return false;
          button.click();
          return true;
        })()`,
      });
      if (started.result?.value) {
        await Promise.race([loadedAsTarget, delay(5000)]);
        await delay(1400);
        await session.send("Runtime.evaluate", { expression: "window.scrollTo(0, 0)" });
        await delay(200);
      }
      const targetEvaluation = await session.send("Runtime.evaluate", {
        returnByValue: true,
        expression: `(() => ({
          started: ${Boolean(started.result?.value)},
          role: "${targetRole}",
          href: location.pathname,
          banner: Boolean(document.querySelector("[data-impersonation-banner]")),
          returnButton: [...document.querySelectorAll("button")].some((button) => button.textContent?.includes("Return to Owner")),
          targetName: document.querySelector("[data-impersonation-banner] strong")?.textContent || "",
        }))()`,
      });
      const targetResult = targetEvaluation.result?.value || {};
      const targetScreenshot = await session.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
      await writeFile(
        path.join(outputDir, `owner-${viewport.name}-view-as-${targetRole}.png`),
        Buffer.from(targetScreenshot.data, "base64"),
      );
      await session.send("Runtime.evaluate", {
        expression: `[...document.querySelectorAll("button")].find((button) => button.textContent?.includes("Return to Owner"))?.click()`,
      });
      for (let attempt = 0; attempt < 30; attempt += 1) {
        await delay(150);
        const locationResult = await session.send("Runtime.evaluate", {
          returnByValue: true,
          expression: `location.pathname`,
        });
        if (locationResult.result?.value === "/settings/users") break;
      }
      const restoredEvaluation = await session.send("Runtime.evaluate", {
        returnByValue: true,
        expression: `(() => ({
          href: location.pathname,
          bannerGone: !document.querySelector("[data-impersonation-banner]"),
          ownerPage: Boolean(document.querySelector('[data-view-as-role="${targetRole}"]')),
        }))()`,
      });
      accountResults.push({ ...targetResult, restored: restoredEvaluation.result?.value || {} });
    }
    impersonationWorkflow = {
      supervisor: accountResults[0]?.started &&
        accountResults[0]?.href === "/" &&
        accountResults[0]?.banner &&
        accountResults[0]?.returnButton &&
        accountResults[0]?.restored?.href === "/settings/users" &&
        accountResults[0]?.restored?.bannerGone &&
        accountResults[0]?.restored?.ownerPage,
      staff: accountResults[1]?.started &&
        accountResults[1]?.href === "/me" &&
        accountResults[1]?.banner &&
        accountResults[1]?.returnButton &&
        accountResults[1]?.restored?.href === "/settings/users" &&
        accountResults[1]?.restored?.bannerGone &&
        accountResults[1]?.restored?.ownerPage,
      accounts: accountResults,
    };
  }
  return {
    role,
    route,
    viewport: viewport.name,
    screenshot: file,
    ...result,
    matchedFailureText,
    accountingQueueCheck,
    scheduleDropPrompt,
    absenceDrawer,
    staffQuickNavigation,
    cutoffWorkflow,
    impersonationWorkflow,
    interactiveSurface,
    benefitsDetails,
    ok: result.href?.startsWith(`${baseUrl}${route}`) &&
      !result.pageOverflow &&
      !result.hasNextError &&
      (result.visibleProblems || []).length === 0 &&
      (result.criticalClippingProblems || []).length === 0 &&
      (result.scheduleClippingProblems || []).length === 0 &&
      !matchedFailureText &&
      accountingQueueCheck &&
      (!staffQuickNavigation || staffQuickNavigation.every(item => item.clicked && item.hashMatches && item.visible && item.noPageOverflow)) &&
      (!benefitsDetails || (benefitsDetails.open && benefitsDetails.fitsWidth && benefitsDetails.hasContributions && benefitsDetails.canRecord === (role !== "supervisor"))) &&
      (!scheduleDropPrompt || (
        scheduleDropPrompt.dispatched &&
        scheduleDropPrompt.visible &&
        scheduleDropPrompt.fitsViewport &&
        ["Move", "Copy", "Cancel"].every((label) => scheduleDropPrompt.buttons.includes(label))
      )) &&
      (!absenceDrawer || Object.values(absenceDrawer).every(Boolean)) &&
      (!interactiveSurface || (
        interactiveSurface.opened &&
        interactiveSurface.visible &&
        interactiveSurface.fitsViewport &&
        interactiveSurface.expectedActions.every((label) => interactiveSurface.buttons.includes(label))
      )) &&
      (!cutoffWorkflow || Object.values(cutoffWorkflow).every(Boolean)) &&
      (!impersonationWorkflow || (impersonationWorkflow.supervisor && impersonationWorkflow.staff)),
  };
}

if (!tokens.owner || !tokens.supervisor || !tokens.staff) throw new Error("BROWSER_SMOKE_TOKENS_JSON must include owner, supervisor, and staff tokens.");
if (!browserPath) throw new Error("Chrome or Chromium was not found. Set BROWSER_BIN to the browser executable.");

await mkdir(outputDir, { recursive: true });
const results = [];
let profileDir = null;
let browser = null;
let browserExit = Promise.resolve();
try {
  const startFailures = [];
  // Chrome occasionally fails to initialize on overloaded hosted runners.
  // Always run the *full* browser matrix once Chrome is ready; retries only
  // cover process startup, never a failed page or visual assertion.
  for (let attempt = 1; attempt <= 3; attempt += 1) {
    profileDir = await mkdtemp(path.join(os.tmpdir(), "staff-payroll-chrome-"));
    let browserStderr = "";
    let spawnError = "";
    browser = spawn(browserPath, ["--headless=new", `--remote-debugging-port=${port}`, `--user-data-dir=${profileDir}`, "--no-first-run", "--disable-background-networking", "--disable-component-update", "--disable-default-apps", "--disable-gpu", "--disable-dev-shm-usage", "--no-sandbox", "about:blank"], { stdio: ["ignore", "ignore", "pipe"] });
    browser.stderr.on("data", (chunk) => {
      // Bound diagnostics to avoid flooding CI logs or artifacts.
      browserStderr = (browserStderr + String(chunk)).slice(-3000);
    });
    browser.on("error", (error) => { spawnError = String(error); });
    browserExit = new Promise((resolve) => {
      browser.once("exit", resolve);
      browser.once("error", resolve);
    });
    try {
      await waitForChrome(browser);
      break;
    } catch (error) {
      startFailures.push(`attempt ${attempt}/3: ${error.message}; spawn=${spawnError || "none"}; stderr=${browserStderr || "(empty)"}`);
      browser.kill("SIGTERM");
      await Promise.race([browserExit, delay(2000)]);
      if (browser.exitCode === null && browser.signalCode === null) browser.kill("SIGKILL");
      await rm(profileDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
      profileDir = null;
      if (attempt === 3) {
        throw new Error(`Chrome startup failed; full browser smoke was not run.\n${startFailures.join("\n")}`);
      }
      await delay(1000 * attempt);
    }
  }
  for (const viewport of viewports) {
    for (const [role, routes] of Object.entries(pages)) {
      for (const route of routes) {
        const session = await newPage();
        try { results.push(await inspectPage(session, role, route, viewport)); }
        finally { await session.close(); }
      }
    }
  }
} finally {
  if (browser) {
    browser.kill("SIGTERM");
    await Promise.race([browserExit, delay(5000)]);
    if (browser.exitCode === null && browser.signalCode === null) {
      browser.kill("SIGKILL");
      await Promise.race([browserExit, delay(2000)]);
    }
  }
  if (profileDir) await rm(profileDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
}

console.log(JSON.stringify(results, null, 2));
const failures = results.filter((result) => !result.ok);
if (failures.length) {
  for (const failure of failures) {
    if ((failure.visibleProblems || []).length) console.error(`Visible layout problems on ${failure.role} ${failure.viewport} ${failure.route}: ${JSON.stringify(failure.visibleProblems)}`);
    if ((failure.criticalClippingProblems || []).length) console.error(`Critical text clipping on ${failure.role} ${failure.viewport} ${failure.route}: ${JSON.stringify(failure.criticalClippingProblems)}`);
    if ((failure.scheduleClippingProblems || []).length) console.error(`Clipped schedule text on ${failure.role} ${failure.viewport} ${failure.route}: ${JSON.stringify(failure.scheduleClippingProblems)}`);
    if (failure.matchedFailureText) console.error(`Visible failure text on ${failure.role} ${failure.viewport} ${failure.route}: ${failure.matchedFailureText}`);
    if (failure.staffQuickNavigation?.some(item => !item.clicked || !item.hashMatches || !item.visible || !item.noPageOverflow)) console.error(`Staff shortcut problem on ${failure.viewport}: ${JSON.stringify(failure.staffQuickNavigation)}`);
    if (failure.absenceDrawer) console.error(`Confirm absence drawer problem on ${failure.role} ${failure.viewport} ${failure.route}: ${JSON.stringify(failure.absenceDrawer)}`);
    if (failure.scheduleDropPrompt) console.error(`Move/copy prompt problem on ${failure.role} ${failure.viewport} ${failure.route}: ${JSON.stringify(failure.scheduleDropPrompt)}`);
    if (failure.interactiveSurface) console.error(`Interactive surface problem on ${failure.role} ${failure.viewport} ${failure.route}: ${JSON.stringify(failure.interactiveSurface)}`);
    if (failure.cutoffWorkflow) console.error(`Payroll cutoff problem on ${failure.role} ${failure.viewport} ${failure.route}: ${JSON.stringify(failure.cutoffWorkflow)}`);
    if (failure.impersonationWorkflow) console.error(`Owner view-as problem on ${failure.role} ${failure.viewport} ${failure.route}: ${JSON.stringify(failure.impersonationWorkflow)}`);
  }
  console.error(`Browser smoke failed on ${failures.length} page(s).`);
  process.exitCode = 1;
}
