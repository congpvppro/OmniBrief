import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const DANGEROUS_HTML_TOKEN = "dangerouslySetInnerHTML";
const UNSAFE_API_CAST_PATTERN = /\bas\s+(?!const\b|Record<string,\s*unknown>)[A-Za-z_]/;
const EXPLICIT_ANY_PATTERN = /(?:\bas\s+any\b|:\s*any\b)/;
const TS_SUPPRESSION_PATTERN = /@ts-ignore\b|@ts-nocheck\b/;

function toPosixPath(filePath) {
  return filePath.split(path.sep).join("/");
}

function walkSourceFiles(dirPath) {
  if (!fs.existsSync(dirPath)) {
    return [];
  }
  const results = [];
  const entries = fs.readdirSync(dirPath, { withFileTypes: true });
  for (const entry of entries) {
    if (entry.name === "__tests__" || entry.name === "node_modules") {
      continue;
    }
    const fullPath = path.join(dirPath, entry.name);
    if (entry.isDirectory()) {
      results.push(...walkSourceFiles(fullPath));
    } else if (
      (entry.name.endsWith(".ts") || entry.name.endsWith(".tsx")) &&
      !entry.name.endsWith(".test.ts") &&
      !entry.name.endsWith(".test.tsx")
    ) {
      results.push(fullPath);
    }
  }
  return results;
}

function isCommentOrImportLine(trimmedLine) {
  return (
    trimmedLine.startsWith("import ") ||
    trimmedLine.startsWith("//") ||
    trimmedLine.startsWith("/*") ||
    trimmedLine.startsWith("*")
  );
}

export function scanFrontendGuardrails(srcRoot) {
  const violations = [];
  const files = walkSourceFiles(srcRoot).sort();

  for (const filePath of files) {
    const relPath = toPosixPath(path.relative(srcRoot, filePath));
    const isFeatureApiFile = /^features\/[^/]+\/api\.ts$/.test(relPath);
    const lines = fs.readFileSync(filePath, "utf8").split(/\r?\n/);

    for (let idx = 0; idx < lines.length; idx += 1) {
      const line = lines[idx];
      const lineNo = idx + 1;

      const trimmed = line.trim();
      const isCommentOrImport = isCommentOrImportLine(trimmed);

      if (line.includes(DANGEROUS_HTML_TOKEN)) {
        violations.push({
          rule: "ING-05/UI-02",
          file: relPath,
          line: lineNo,
          message: `Disallowed ${DANGEROUS_HTML_TOKEN} usage; render sanitized plain text instead.`,
        });
      }

      if (!isCommentOrImport && EXPLICIT_ANY_PATTERN.test(line)) {
        violations.push({
          rule: "STYLE-02",
          file: relPath,
          line: lineNo,
          message: "Disallowed explicit `any` type; use concrete domain types or `unknown`.",
        });
      }

      if (TS_SUPPRESSION_PATTERN.test(line)) {
        violations.push({
          rule: "STYLE-04",
          file: relPath,
          line: lineNo,
          message: "Disallowed TypeScript suppression (`@ts-ignore` / `@ts-nocheck`).",
        });
      }

      if (isFeatureApiFile && !isCommentOrImport && UNSAFE_API_CAST_PATTERN.test(line)) {
        violations.push({
          rule: "UI-01/STYLE-02",
          file: relPath,
          line: lineNo,
          message: "Unvalidated `as` type assertion in API parser; use runtime type guards.",
        });
      }
    }
  }

  return violations;
}

function parseRootArg(argv) {
  const rootFlagIndex = argv.indexOf("--root");
  if (rootFlagIndex !== -1 && argv[rootFlagIndex + 1]) {
    return path.resolve(argv[rootFlagIndex + 1]);
  }
  const scriptDir = path.dirname(fileURLToPath(import.meta.url));
  return path.resolve(scriptDir, "..", "src");
}

function main() {
  const srcRoot = parseRootArg(process.argv.slice(2));
  const violations = scanFrontendGuardrails(srcRoot);
  if (violations.length > 0) {
    console.error("Frontend guardrail check failed:");
    for (const v of violations) {
      console.error(`  [${v.rule}] ${v.file}:${v.line}: ${v.message}`);
    }
    process.exit(1);
  }
  console.log(`Frontend guardrails passed (${toPosixPath(srcRoot)}).`);
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main();
}
