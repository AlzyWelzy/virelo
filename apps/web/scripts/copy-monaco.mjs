// SPDX-License-Identifier: AGPL-3.0-or-later
// Copy the Monaco editor's AMD build into public/monaco so the IDE loads it from this server (no CDN).
// Runs before `next dev` and `next build` (package.json pre-scripts).
import { cpSync, existsSync, mkdirSync, rmSync } from "node:fs";

const pkg = new URL("../node_modules/monaco-editor/", import.meta.url);
const dest = new URL("../public/monaco/", import.meta.url);

if (!existsSync(new URL("min/vs/loader.js", pkg))) {
  console.error("monaco-editor is not installed; run npm ci");
  process.exit(1);
}
rmSync(dest, { recursive: true, force: true });
mkdirSync(dest, { recursive: true });
cpSync(new URL("min/vs/", pkg), new URL("vs/", dest), { recursive: true });
// Monaco is MIT-licensed and bundles third-party code; ship its notices with the files.
for (const f of ["LICENSE", "ThirdPartyNotices.txt"]) {
  if (existsSync(new URL(f, pkg))) cpSync(new URL(f, pkg), new URL(f, dest));
}
console.log("monaco: copied to public/monaco");
