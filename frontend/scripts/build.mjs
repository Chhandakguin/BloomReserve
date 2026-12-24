import { execSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const rootDir = path.resolve(__dirname, "..");
const srcDir = path.join(rootDir, "src");
const distDir = path.join(rootDir, "dist");

fs.rmSync(distDir, { recursive: true, force: true });
fs.mkdirSync(distDir, { recursive: true });

// Compile Tailwind CSS locally (zero runtime CDN).
const tailwindBin = path.join(
  rootDir,
  "node_modules",
  ".bin",
  process.platform === "win32" ? "tailwindcss.cmd" : "tailwindcss"
);
execSync(
  `"${tailwindBin}" -i "${path.join(srcDir, "input.css")}" -o "${path.join(distDir, "styles.css")}" --minify`,
  { stdio: "inherit", cwd: rootDir }
);

function copyDir(from, to) {
  fs.mkdirSync(to, { recursive: true });
  for (const entry of fs.readdirSync(from, { withFileTypes: true })) {
    const srcPath = path.join(from, entry.name);
    const dstPath = path.join(to, entry.name);
    if (entry.isDirectory()) {
      copyDir(srcPath, dstPath);
    } else {
      fs.copyFileSync(srcPath, dstPath);
    }
  }
}

fs.copyFileSync(path.join(srcDir, "index.html"), path.join(distDir, "index.html"));
copyDir(path.join(srcDir, "js"), path.join(distDir, "js"));
copyDir(path.join(srcDir, "assets"), path.join(distDir, "assets"));

console.log("Frontend build complete -> frontend/dist/");
