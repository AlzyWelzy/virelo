// SPDX-License-Identifier: AGPL-3.0-or-later
// Inside VS Code: give Roo Code the task through its extension API with an OpenAI-compatible provider pointed
// at Virelo, approve its actions automatically (a throwaway container), and wait until it reports completion.
const vscode = require("vscode");

exports.run = async function run() {
  const ext = vscode.extensions.getExtension("RooVeterinaryInc.roo-cline");
  if (!ext) throw new Error("Roo Code is not installed");
  const api = ext.isActive ? ext.exports : await ext.activate();
  console.log(`Roo Code ${ext.packageJSON.version} in VS Code ${vscode.version}`);
  let done;
  const finished = new Promise((resolve, reject) => {
    done = resolve;
    api.on("taskCompleted", (_id, usage) => resolve(usage));
    api.on("taskAborted", () => reject(new Error("Roo Code aborted the task")));
    setTimeout(() => reject(new Error("no completion within 14 minutes")), 14 * 60 * 1000);
  });
  api.on("message", ({ message }) => {
    if (message && message.partial) return;
    const kind = message.say || message.ask || message.type;
    console.log(`[${kind}] ${String(message.text || "").replace(/\s+/g, " ").slice(0, 300)}`);
    // Roo Code 3.54 asks the user for feedback on its result instead of firing taskCompleted when it runs
    // without a person (no webview open). That question means the task is finished.
    if (message.type === "ask" && message.ask === "completion_result") done({ via: "completion_result" });
  });
  await api.startNewTask({
    configuration: {
      apiProvider: "openai",
      openAiBaseUrl: `${process.env.VIRELO_BASE_URL}/v1`,
      openAiApiKey: process.env.VIRELO_API_KEY,
      openAiModelId: "virelo-coder",
      autoApprovalEnabled: true,
      alwaysAllowReadOnly: true,
      alwaysAllowWrite: true,
      alwaysAllowExecute: true,
      allowedCommands: ["*"],
      alwaysAllowModeSwitch: true,
      alwaysAllowSubtasks: true,
      alwaysAllowFollowupQuestions: true,
      followupAutoApproveTimeoutMs: 1000,
    },
    text: process.env.TASK,
  });
  const usage = await finished;
  console.log(`completed: ${JSON.stringify(usage)}`);
};
