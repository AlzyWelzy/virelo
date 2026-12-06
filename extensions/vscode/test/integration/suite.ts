// SPDX-License-Identifier: AGPL-3.0-or-later
// Inside VS Code: type in a Python file, let Virelo suggest, accept with the inline-suggestion commit command
// (what Tab does), and check what was inserted.
import assert from "node:assert/strict";
import { join } from "node:path";
import * as vscode from "vscode";

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

async function suggestAndAccept(editor: vscode.TextEditor, before: string): Promise<string> {
  for (let attempt = 0; attempt < 5; attempt++) {
    await vscode.commands.executeCommand("editor.action.inlineSuggest.trigger");
    await sleep(2500);
    await vscode.commands.executeCommand("editor.action.inlineSuggest.commit");
    await sleep(300);
    const now = editor.document.getText();
    if (now !== before) return now;
  }
  return editor.document.getText();
}

async function open(name: string, text: string): Promise<vscode.TextEditor> {
  const uri = vscode.Uri.file(join(process.env.VIRELO_TEST_WORKSPACE || "", name));
  await vscode.workspace.fs.writeFile(uri, new TextEncoder().encode(text));
  const doc = await vscode.workspace.openTextDocument(uri);
  const editor = await vscode.window.showTextDocument(doc);
  const end = doc.positionAt(text.indexOf("|") >= 0 ? text.indexOf("|") : text.length);
  if (text.includes("|")) {
    await editor.edit((e) => e.delete(new vscode.Range(end, end.translate(0, 1))));
  }
  editor.selection = new vscode.Selection(end, end);
  return editor;
}

export async function run(): Promise<void> {
  const ext = vscode.extensions.getExtension("virelo.virelo");
  assert.ok(ext, "extension not found");
  const api = (await ext.activate()) as { state: () => string };
  assert.equal(api.state(), "ready", "connected through VIRELO_BASE_URL / VIRELO_INFERENCE_KEY");
  await vscode.workspace.getConfiguration("virelo").update("autocomplete.debounceMs", 50, true);

  // 1. A function body on an empty line: a multi-line suggestion.
  const fib = "def fibonacci(n):\n    |\n\n\nprint(fibonacci(10))\n";
  let editor = await open("fib.py", fib);
  let before = editor.document.getText();
  let after = await suggestAndAccept(editor, before);
  assert.notEqual(after, before, "no suggestion was accepted");
  const body = after.slice("def fibonacci(n):\n".length, after.indexOf("print("));
  assert.match(body, /return|fibonacci|if /, `unexpected body: ${body}`);
  console.log(`[virelo] fibonacci body accepted:\n${body}`);

  // 2. A name defined only in another open file (context files): geometry.py is open in the workspace.
  await vscode.window.showTextDocument(
    await vscode.workspace.openTextDocument(join(process.env.VIRELO_TEST_WORKSPACE || "", "geometry.py")),
    { preview: false },
  );
  editor = await open("main.py", "from geometry import |\n");
  before = editor.document.getText();
  after = await suggestAndAccept(editor, before);
  assert.match(after, /from geometry import circle_area/, `got: ${after}`);
  console.log(`[virelo] import completed: ${after.trim()}`);
  assert.equal(api.state(), "ready");
}
