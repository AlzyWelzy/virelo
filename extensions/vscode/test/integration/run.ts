// SPDX-License-Identifier: AGPL-3.0-or-later
// Runs test/integration/suite.ts inside a real VS Code (downloaded by @vscode/test-electron) against a real
// Virelo server: VIRELO_BASE_URL and VIRELO_INFERENCE_KEY must be set. On Linux without a display: xvfb-run.
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { runTests } from "@vscode/test-electron";

async function main(): Promise<void> {
  if (!process.env.VIRELO_BASE_URL || !process.env.VIRELO_INFERENCE_KEY) {
    throw new Error("Set VIRELO_BASE_URL and VIRELO_INFERENCE_KEY");
  }
  const workspace = mkdtempSync(join(tmpdir(), "virelo-vscode-"));
  writeFileSync(join(workspace, "geometry.py"), "import math\n\n\ndef circle_area(radius):\n    return math.pi * radius ** 2\n");
  await runTests({
    version: process.env.VSCODE_VERSION || "stable",
    extensionDevelopmentPath: resolve(__dirname, "../.."),
    extensionTestsPath: resolve(__dirname, "suite.js"),
    launchArgs: [workspace, "--disable-extensions", "--disable-workspace-trust", "--skip-welcome"],
    extensionTestsEnv: { VIRELO_TEST_WORKSPACE: workspace },
  });
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
