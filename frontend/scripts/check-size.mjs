import fs from "node:fs";
import path from "node:path";
import zlib from "node:zlib";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const distDir = path.resolve(__dirname, "..", "dist");
const BUDGET_BYTES = 300 * 1024;

function walk(dir, files = []) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, entry.name);
    if (entry.isDirectory()) walk(p, files);
    else files.push(p);
  }
  return files;
}

const files = walk(distDir).sort();
let totalRaw = 0;
let totalGzip = 0;
console.log("File".padEnd(36), "Raw".padStart(10), "Gzip".padStart(10));
console.log("-".repeat(58));
for (const file of files) {
  const buf = fs.readFileSync(file);
  const gz = zlib.gzipSync(buf, { level: 9 });
  const rel = path.relative(distDir, file).replace(/\\/g, "/");
  totalRaw += buf.length;
  totalGzip += gz.length;
  console.log(
    rel.padEnd(36),
    `${(buf.length / 1024).toFixed(1)} KB`.padStart(10),
    `${(gz.length / 1024).toFixed(1)} KB`.padStart(10)
  );
}
console.log("-".repeat(58));
console.log(
  "TOTAL".padEnd(36),
  `${(totalRaw / 1024).toFixed(1)} KB`.padStart(10),
  `${(totalGzip / 1024).toFixed(1)} KB`.padStart(10)
);

if (totalGzip > BUDGET_BYTES) {
  console.error(`FAIL: gzip transfer ${totalGzip} > ${BUDGET_BYTES} bytes`);
  process.exit(1);
}
console.log(`PASS: raw ${(totalRaw / 1024).toFixed(1)} KB, gzip ${(totalGzip / 1024).toFixed(1)} KB (budget 300 KB)`);
