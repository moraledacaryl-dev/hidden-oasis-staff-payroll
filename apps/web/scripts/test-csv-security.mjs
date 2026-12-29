import assert from "node:assert/strict";
import test from "node:test";
import { csvCell, csvDocument } from "../lib/csv-security.mjs";

test("formula characters are neutralized as text, not spreadsheet commands", () => {
  for (const attack of [
    "=1+2",
    "+SUM(1,2)",
    "-4+5",
    "@SUM(1,2)",
    "  =HYPERLINK(\"https://example.test\",\"click\")",
    "\t=1+2",
    "\r=1+2",
    "\n=1+2",
    "\uFEFF=1+2",
    "\u200b@cmd",
  ]) {
    const encoded = csvCell(attack);
    assert.ok(encoded.replace(/^"/, "").startsWith("'"), attack);
    assert.ok(!encoded.startsWith("="), attack);
  }
});

test("ordinary text and numeric payroll values are preserved", () => {
  assert.equal(csvCell("Ana Santos"), "Ana Santos");
  assert.equal(csvCell(""), "");
  assert.equal(csvCell(null), "");
  assert.equal(csvCell(1250.25), "1250.25");
  assert.equal(csvCell(-200), "-200");
  assert.equal(csvCell("00123"), "00123");
});

test("quotes, commas, newlines, and CR are escaped", () => {
  assert.equal(csvCell('Ana, "Joy"'), '"Ana, ""Joy"""');
  assert.equal(csvCell("a\nb"), '"a\nb"');
  assert.equal(csvCell("a\rb"), '"a\rb"');
  assert.equal(csvCell('=HYPERLINK("x","y")'), '"\'=HYPERLINK(""x"",""y"")"');
});

test("complete exported rows guard untrusted notes and retain the header", () => {
  assert.equal(
    csvDocument(["employee", "net_pay", "notes"], [["Ana", 900, "=1+1"]]),
    "employee,net_pay,notes\r\nAna,900,'=1+1\r\n",
  );
});

// Load the exact TypeScript client helper used for authenticated navigation.
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
const compiled = ts.transpileModule(readFileSync(new URL("../lib/session-client.ts", import.meta.url), "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText;
const sessionExports = {};
vm.runInNewContext(compiled, { exports: sessionExports, URL });
const { safePostLoginPath, postLoginDestination } = sessionExports;

test("post-login rejects external and ambiguous normalized paths", () => {
  for (const value of [null, "", "https://other.invalid/", "//other.invalid/", "/\\other.invalid", "/\t/other.invalid", "/foo/..//other.invalid", "/%2f%2fother.invalid", "/%5cother.invalid", "/%255cother.invalid", "/%0a/other.invalid", "/%7f/"]) {
    assert.equal(safePostLoginPath(value), null, String(value));
    assert.equal(postLoginDestination("staff", value, false, false), "/me");
  }
});

test("post-login preserves valid internal paths, role defaults and setup precedence", () => {
  assert.equal(safePostLoginPath("/me#overtime-requests"), "/me#overtime-requests");
  assert.equal(safePostLoginPath("/schedule?department=Front%20Desk#today"), "/schedule?department=Front%20Desk#today");
  assert.equal(postLoginDestination("payroll", null, false, false), "/payroll");
  assert.equal(postLoginDestination("owner", "/payroll/runs", true, true), "/settings/password");
  assert.equal(postLoginDestination("owner", "/payroll/runs", false, true), "/settings/security");
});
