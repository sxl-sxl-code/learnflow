import { cpSync, mkdirSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";

const root = dirname(createRequire(import.meta.url).resolve("pdfjs-dist/package.json"));
const dest = "public/pdfjs";
mkdirSync(dest, { recursive: true });
for (const file of ["build/pdf.worker.min.mjs", "cmaps", "standard_fonts", "wasm", "LICENSE"]) {
  cpSync(join(root, file), join(dest, file), { recursive: true });
}
