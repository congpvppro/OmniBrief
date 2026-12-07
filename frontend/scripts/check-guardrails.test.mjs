import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { scanFrontendGuardrails } from "./check-guardrails.mjs";

test("scanFrontendGuardrails catches dangerouslySetInnerHTML and unsafe API casts", () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "omnibrief-guardrails-"));
  try {
    const apiDir = path.join(root, "features", "jobs");
    const uiDir = path.join(root, "features", "email");
    fs.mkdirSync(apiDir, { recursive: true });
    fs.mkdirSync(uiDir, { recursive: true });

    const apiFile = path.join(apiDir, "api.ts");
    const uiFile = path.join(uiDir, "BadView.tsx");
    const suppressFile = path.join(uiDir, "Suppressed.tsx");

    fs.writeFileSync(
      apiFile,
      [
        "export function parseThing(payload: unknown): { id: string } {",
        "  const record = payload as Record<string, unknown>;",
        "  return { id: record.id as string };",
        "}",
      ].join("\n"),
      "utf8",
    );
    fs.writeFileSync(
      uiFile,
      'export function BadView(props: { data: any }) { return <div dangerouslySetInnerHTML={{ __html: props.data }} />; }\n',
      "utf8",
    );
    fs.writeFileSync(
      suppressFile,
      "// @ts-ignore legacy workaround\nexport const x = 1;\n",
      "utf8",
    );

    const redViolations = scanFrontendGuardrails(root);
    assert.deepEqual(
      redViolations.map((v) => v.rule),
      ["ING-05/UI-02", "STYLE-02", "STYLE-04", "UI-01/STYLE-02"],
    );

    fs.writeFileSync(
      apiFile,
      [
        "export function parseThing(payload: unknown): { id: string } {",
        '  if (typeof payload !== "object" || payload === null) throw new Error("bad");',
        "  const record = payload as Record<string, unknown>;",
        '  if (typeof record.id !== "string") throw new Error("bad id");',
        "  return { id: record.id };",
        "}",
      ].join("\n"),
      "utf8",
    );
    fs.writeFileSync(uiFile, "export function GoodView() { return <div>x</div>; }\n", "utf8");
    fs.writeFileSync(suppressFile, "export const x = 1;\n", "utf8");

    assert.deepEqual(scanFrontendGuardrails(root), []);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});
