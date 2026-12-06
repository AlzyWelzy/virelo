// SPDX-License-Identifier: AGPL-3.0-or-later
// Starts the pinned VS Code with Roo Code installed and runs suite.js in it (under xvfb-run).
const { readFileSync } = require("node:fs");
const { runTests } = require("/usr/local/lib/node_modules/@vscode/test-electron");

runTests({
  vscodeExecutablePath: readFileSync("/opt/vscode-path", "utf8").trim(),
  extensionDevelopmentPath: `${__dirname}/dev-ext`,
  extensionTestsPath: `${__dirname}/suite.js`,
  launchArgs: [
    "/work",
    "--extensions-dir=/opt/vscode-ext",
    `--user-data-dir=${process.env.HOME}/vscode-user`,
    "--disable-workspace-trust",
    "--skip-welcome",
    "--no-sandbox",
  ],
  extensionTestsEnv: {
    VIRELO_BASE_URL: process.env.VIRELO_BASE_URL,
    VIRELO_API_KEY: process.env.VIRELO_API_KEY,
    TASK: process.env.TASK,
  },
}).catch((e) => {
  console.error(e);
  process.exit(1);
});
