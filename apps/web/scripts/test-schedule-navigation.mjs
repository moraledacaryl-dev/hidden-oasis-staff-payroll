import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import test from "node:test";
import React from "react";
import { jsx, jsxs, Fragment } from "react/jsx-runtime";
import { act, create } from "react-test-renderer";
import ts from "typescript";

globalThis.IS_REACT_ACT_ENVIRONMENT = true;
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const days = Array.from({ length: 7 }, (_, i) => new Date(Date.UTC(2026, 11, 28 + i)).toISOString().slice(0, 10));
const employee = { id: 1, full_name: "Test Worker", employee_code: "TEST-001", position: "Cook" };

// Mount the real board and filters. Only router/browser transport and the
// separate editor are isolated; date selection, effects, and handlers run in React.
function harness({ day, mobile = true, search = "", request } = {}) {
  let url = new URL(`/schedule?week_start=${days[0]}${search}${day ? `&day=${day}` : ""}`, "https://staff.test");
  const subscribers = new Set();
  const events = new Map();
  const pushed = [];
  const notify = () => subscribers.forEach((callback) => callback());
  const useSearchParams = () => new URLSearchParams(React.useSyncExternalStore(
    (callback) => { subscribers.add(callback); return () => subscribers.delete(callback); },
    () => url.search,
    () => url.search,
  ));
  const router = { push: (href) => pushed.push(href), refresh() {} };
  const window = {
    get location() { return url; },
    history: { replaceState: (_state, _title, href) => { url = new URL(href, url); notify(); } },
    matchMedia: () => ({ matches: mobile }),
    addEventListener(name, callback) { if (!events.has(name)) events.set(name, new Set()); events.get(name).add(callback); },
    removeEventListener(name, callback) { events.get(name)?.delete(callback); },
  };
  function Editor() { return null; }
  const empty = () => null;
  const modules = {
    react: React,
    "react/jsx-runtime": { jsx, jsxs, Fragment },
    "next/navigation": { useSearchParams, useRouter: () => router },
    "next/link": { default: ({ children, ...props }) => React.createElement("a", props, children) },
    "lucide-react": new Proxy({}, { get: () => empty }),
    "@/app/schedule/actions": {},
    "@/components/ConfirmActionModal": { ConfirmActionModal: empty },
    "@/components/AppSurface": { AppModal: empty },
    "@/components/ScheduleDayEditorModal": { ScheduleDayEditorModal: Editor },
  };
  function load(filename) {
    if (modules[filename]) return modules[filename];
    const fullPath = path.join(root, filename);
    const output = ts.transpileModule(readFileSync(fullPath, "utf8"), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020 },
    }).outputText;
    const compiledModule = { exports: {} };
    const require = (name) => {
      if (modules[name]) return modules[name];
      if (name.endsWith(".css")) return { default: {} };
      if (name.startsWith("@/lib/")) return load(`${name.slice(2)}.ts`);
      if (name.startsWith(".")) return load(path.join(path.dirname(filename), `${name}.ts`));
      throw new Error(`Unexpected dependency: ${name}`);
    };
    vm.runInNewContext(`(function(require,module,exports){${output}\n})`, {
      window, document: { addEventListener() {}, removeEventListener() {} },
      fetch: request ?? (async () => ({ json: async () => ({ ok: true, items: [] }) })),
      URLSearchParams, console,
    }, { filename: fullPath })(require, compiledModule, compiledModule.exports);
    modules[filename] = compiledModule.exports;
    return compiledModule.exports;
  }
  const { ScheduleBoardClient } = load("components/ScheduleBoardClient.tsx");
  const { ScheduleFilters, ScheduleDayLink } = load("components/ScheduleFilters.tsx");
  let renderer;
  let props = { days, shifts: [], employees: [employee], canEdit: true };
  const tree = () => React.createElement(React.Fragment, null,
    React.createElement(ScheduleBoardClient, props),
    React.createElement(ScheduleFilters, { days: props.days, initialDay: props.initialDay, departments: [], positions: [], employees: [employee], department: "Kitchen", position: "all", employeeId: "1" }),
    React.createElement(ScheduleDayLink, { className: "primary-link", href: `/schedule?week_start=${props.days[0]}&department=Kitchen` }, "Clear employee"),
  );
  return {
    pushed,
    get url() { return url; },
    get root() { return renderer.root; },
    get editor() { return renderer.root.findByType(Editor).props; },
    get selectedDay() { return renderer.root.findByProps({ id: "schedule-phone-date" }).props.value; },
    async mountRequests(requests) {
      modules["@/components/MobileSection"] = { MobileSection: empty };
      modules["@/app/me/shift-request-types"] = load("app/me/shift-request-types.ts");
      const { StaffShiftRequests } = load("components/StaffShiftRequests.tsx");
      await act(async () => { renderer = create(React.createElement(StaffShiftRequests, {
        employeeId: employee.id, requests, schedule: [], coworkerShifts: [], publications: [], onChanged: async () => {},
      })); });
    },
    async mountStaff(clientRequest) {
      modules["@/lib/client-request"] = { clientRequest };
      for (const name of ["OvertimeRequestPanel", "MobileSection", "StatusBadge", "StaffShiftRequests"]) {
        modules[`@/components/${name}`] = { [name]: empty };
      }
      const { StaffSelfServicePanel } = load("components/StaffSelfServicePanel.tsx");
      await act(async () => { renderer = create(React.createElement(StaffSelfServicePanel, { actorId: 1, readOnly: false })); });
    },
    async mount(changes = {}) { props = { ...props, ...changes }; await act(async () => { renderer = create(tree()); }); },
    async update(changes = {}) { props = { ...props, ...changes }; await act(async () => renderer.update(tree())); },
    async choose(value) { await act(async () => renderer.root.findByProps({ id: "schedule-phone-date" }).props.onChange({ target: { value } })); },
    async add() { await act(async () => events.get("schedule:add-shift").forEach((callback) => callback())); },
    async navigate(href) { await act(async () => { url = new URL(href, url); notify(); }); },
    async close() { await act(async () => renderer.unmount()); },
  };
}

test("chosen mobile day survives refreshed server props, including a stale initial day", async () => {
  for (const initialDay of [undefined, "2026-12-29"]) {
    const app = harness({ day: initialDay, search: "&department=Kitchen&position=Cook&employee_id=1" });
    await app.mount({ initialDay });
    await app.choose("2026-12-31");
    assert.equal(app.url.searchParams.get("day"), "2026-12-31");
    await app.update({ days: [...days], shifts: [] });
    assert.equal(app.selectedDay, "2026-12-31");
    assert.equal(app.url.searchParams.get("employee_id"), "1");
    assert.equal(app.url.searchParams.get("department"), "Kitchen");
    assert.equal(app.url.searchParams.get("position"), "Cook");
    assert.equal(app.pushed.length, 0, "same-week selection must not request another server week");
    await app.close();
  }
});

test("reload/remount restores the most recently selected day across month and year boundaries", async () => {
  const app = harness({ day: "2026-12-31" });
  await app.mount();
  await app.choose("2027-01-01");
  const href = app.url.href;
  await app.close();
  const reloaded = harness();
  await reloaded.navigate(href);
  await reloaded.mount();
  assert.equal(reloaded.selectedDay, "2027-01-01");
  await reloaded.close();
});

test("main Add shift uses the selected phone day while desktop retains the week default", async () => {
  for (const mobile of [true, false]) {
    const app = harness({ mobile });
    await app.mount();
    await app.choose("2026-12-31");
    await app.add();
    assert.equal(app.editor.day, mobile ? "2026-12-31" : days[0]);
    await app.close();
  }
});

test("saving and reopening an employee day keeps the selected date after refreshed rows arrive", async () => {
  const app = harness();
  await app.mount();
  await app.choose("2027-01-01");
  const manage = app.root.findAllByType("button").find((button) => button.children.includes("Manage day"));
  await act(async () => manage.props.onClick());
  assert.equal(app.editor.day, "2027-01-01");
  assert.equal(app.editor.initialEmployeeId, 1);
  const saved = { id: 12, employee_id: 1, shift_date: "2027-01-01", start_time: "08:00", end_time: "17:00", position: "Cook", break_minutes: 60, planned_paid_hours: 8, is_overnight: false };
  await act(async () => { app.editor.onSaved({ ok: true, shift: saved }); app.editor.onClose(); });
  await app.update({ days: [...days], shifts: [saved], initialDay: "2027-01-01" });
  assert.equal(app.selectedDay, saved.shift_date);
  await app.add();
  assert.equal(app.editor.day, saved.shift_date);
  await app.close();
});

test("applying/clearing filters and clearing an employee preserve the current day", async () => {
  const app = harness({ day: "2026-12-29" });
  await app.mount();
  await app.choose("2026-12-31");
  const input = app.root.findAllByType("input").find((item) => item.props.name === "day");
  assert.equal(input.props.value, "2026-12-31");
  const anchors = app.root.findAllByType("a");
  for (const label of ["Clear", "Clear employee"]) {
    const anchor = anchors.find((item) => item.children.includes(label));
    assert.equal(new URL(anchor.props.href, app.url).searchParams.get("day"), "2026-12-31");
  }
  await app.close();
});

test("cross-week navigation loads the correct week and preserves filters", async () => {
  const app = harness({ day: "2027-01-03", search: "&department=Kitchen&employee_id=1" });
  await app.mount();
  await app.choose("2027-01-04");
  const next = new URL(app.pushed[0], app.url);
  assert.equal(next.searchParams.get("week_start"), "2027-01-04");
  assert.equal(next.searchParams.get("day"), "2027-01-04");
  assert.equal(next.searchParams.get("department"), "Kitchen");
  assert.equal(next.searchParams.get("employee_id"), "1");
  await app.navigate(next.href);
  const nextDays = days.map((day) => new Date(Date.parse(day) + 7 * 86400000).toISOString().slice(0, 10));
  await app.update({ days: nextDays, initialDay: "2027-01-04" });
  assert.equal(app.selectedDay, "2027-01-04");
  await app.close();
});

test("browser navigation updates the displayed day without stale local state", async () => {
  const app = harness({ day: "2026-12-31" });
  await app.mount();
  await app.navigate(`/schedule?week_start=${days[0]}&day=2027-01-02`);
  assert.equal(app.selectedDay, "2027-01-02");
  await app.navigate(`/schedule?week_start=${days[0]}&day=2026-12-31`);
  assert.equal(app.selectedDay, "2026-12-31");
  await app.close();
});

test("overtime route checks the current account and employee before forwarding a review", async () => {
  const source = readFileSync(path.join(root, "app/api/schedule/shifts/route.ts"), "utf8");
  const { outputText } = ts.transpileModule(source, { compilerOptions: {
    target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS,
  } });
  let session = { id: 19, employee_id: 8, role_key: "supervisor" };
  const calls = [];
  const modules = {
    "@/lib/backend": { apiBaseUrl: () => "https://fictional.invalid", backendHeaders: async () => ({}) },
    "@/lib/session": { currentSession: async () => session },
    "next/server": { NextResponse: Response },
  };
  const route = {};
  vm.runInNewContext(outputText, {
    exports: route, require: name => modules[name],
    fetch: async (url, init) => {
      calls.push({ url, method: init.method, body: init.body });
      return Response.json({ ok: true, items: [] });
    },
  });
  const post = (operation) => route.POST({
    headers: new Headers(), json: async () => ({
      operation, expected_actor_id: 19, expected_employee_id: 8, request_id: 42,
      decision: "Rejected", reason: "Published shift changed",
    }),
  });
  for (const [change, status] of [
    [{ id: 20 }, 409], [{ employee_id: 9 }, 409], [{ role_key: "payroll" }, 403],
    [{ role_key: "staff" }, 403], [{ is_impersonating: 1 }, 403],
  ]) {
    const original = session;
    session = { ...original, ...change };
    assert.equal((await post("overtime_decide")).status, status);
    session = original;
  }
  assert.equal(calls.length, 0);
  assert.equal((await post("overtime_review_list")).status, 200);
  assert.equal((await post("overtime_decide")).status, 200);
  assert.deepEqual(calls, [
    { url: "https://fictional.invalid/api/v1/schedule/overtime-requests", method: "GET", body: undefined },
    { url: "https://fictional.invalid/api/v1/schedule/overtime-requests/42/decision", method: "POST",
      body: JSON.stringify({ decision: "Rejected", reason: "Published shift changed" }) },
  ]);
});

test("My schedule targets the current panel during loading, outage and retry", async () => {
  for (const linked of [true, false]) {
    const app = harness();
    let respond;
    const target = () => {
      const matches = app.root.findAllByProps({ id: "my-schedule" });
      assert.equal(matches.length, 1);
      return matches[0];
    };
    await app.mountStaff(() => new Promise(resolve => { respond = resolve; }));
    assert.match(target().findByType("p").children.join(""), /Loading/);
    await act(async () => respond({ ok: false, json: async () => ({ detail: "Unavailable" }) }));
    const retry = target().findByType("button");
    assert.equal(retry.children[0], "Retry");
    await act(async () => retry.props.onClick());
    assert.match(target().findByType("p").children.join(""), /Loading/);
    await act(async () => respond({ ok: true, json: async () => ({
      employee: linked ? employee : null, schedule: [], leave_balances: [], leave_requests: [], cash_advances: [], hr_records: [],
    }) }));
    if (linked) assert.equal(target().children[0].props.employeeId, employee.id);
    else assert.match(target().findByType("strong").children.join(""), /not linked/);
    await app.close();
  }
});

test("a failed action is visible on just its own request with the mobile form closed", async () => {
  const app = harness({ request: async () => ({ ok: false, json: async () => ({ detail: "Practice failure" }) }) });
  await app.mountRequests([1, 2].map(id => ({
    id, request_no: `TEST-${id}`, employee_id: employee.id, status: "Pending", submitted_at: "2026-12-29T08:00:00Z",
  })));
  const cells = app.root.findAllByProps({ "data-label": "Action" });
  assert.equal(cells.length, 2);
  for (const cell of cells) {
    await act(async () => cell.findByType("button").props.onClick());
    const alert = app.root.findByProps({ role: "alert" });
    assert.equal(alert.parent, cell);
    assert.equal(alert.children[0], "Practice failure");
  }
  await app.close();
});

// The weekly page consumes this exact projection; verify source identity and
// newest-record semantics without browser/router stubs or fabricated punches.
test("weekly attendance projection preserves exact identity and newest actual", () => {
  const source = readFileSync(path.join(root, "lib/schedule-actuals.ts"), "utf8");
  const output = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const compiled = { exports: {} };
  vm.runInNewContext(`(function(module,exports){${output}\n})`)(compiled, compiled.exports);
  const { enrichScheduleActuals } = compiled.exports;
  assert.match(readFileSync(path.join(root, "app/schedule/page.tsx"), "utf8"),
    /enrichScheduleActuals\(dedupedWeekItems, actuals\)/);
  const makeShift = (id, employee_id = 1, shift_date = "2030-08-20", source = "planned") => ({
    id, employee_id, shift_date, source, start_time: "06:00", end_time: "10:00",
  });
  const row = (id, scheduled_shift_id, employee_id = 1, work_date = "2030-08-20", extra = {}) => ({
    id, scheduled_shift_id, employee_id, work_date, actual_in: "06:00",
    actual_out: "10:00", attendance_status: "Approved", ...extra,
  });
  const [newest, sibling, wrongEmployee, wrongDate, onlyImported, singleLegacy, ambiguousLegacy1, ambiguousLegacy2] =
    enrichScheduleActuals([
      makeShift(11), makeShift(12), makeShift(21, 2), makeShift(31, 3),
      makeShift(41, 4, "2030-08-20", "imported"), makeShift(51, 5),
      makeShift(61, 6), makeShift(62, 6),
    ], [
      row(105, 11, 1, "2030-08-20", { actual_in: "07:10" }),
      row(100, 11), row(106, 11, 9), row(107, 11, 1, "2030-08-21"),
      row(201, 21, 1), row(301, 31, 3, "2030-08-21"),
      row(401, 41, 4, "2030-08-20", { attendance_status: "Rejected" }),
      row(501, null, 5), row(601, null, 6),
    ]);
  assert.equal(newest.actual_in, "07:10");
  assert.equal(sibling.actual_in, undefined);
  assert.equal(wrongEmployee.actual_in, undefined);
  assert.equal(wrongDate.actual_in, undefined);
  assert.equal(onlyImported.actual_in, undefined);
  assert.equal(onlyImported.actual_status, undefined);
  assert.equal(singleLegacy.actual_in, "06:00");
  assert.equal(ambiguousLegacy1.actual_in, undefined);
  assert.equal(ambiguousLegacy2.actual_in, undefined);
});
