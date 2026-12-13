// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

// Monaco, loaded from this server (/monaco/vs, copied from node_modules by scripts/copy-monaco.mjs): no CDN.
import MonacoEditor, { DiffEditor, loader, type OnMount } from "@monaco-editor/react";
import { useEffect, useRef, useState } from "react";
import { Spinner } from "../ui";

loader.config({ paths: { vs: "/monaco/vs" } });

function useDarkMode(): boolean {
  const [dark, setDark] = useState(false);
  useEffect(() => {
    const m = window.matchMedia("(prefers-color-scheme: dark)");
    setDark(m.matches);
    const on = (e: MediaQueryListEvent) => setDark(e.matches);
    m.addEventListener("change", on);
    return () => m.removeEventListener("change", on);
  }, []);
  return dark;
}

const OPTIONS = {
  fontSize: 13,
  minimap: { enabled: false },
  scrollBeyondLastLine: false,
  automaticLayout: true,
  tabSize: 4,
  renderWhitespace: "selection" as const,
  wordWrap: "off" as const,
};

const loading = (
  <div className="flex h-full items-center justify-center">
    <Spinner label="Loading editor" />
  </div>
);

export function CodeEditor({ path, value, language, readOnly, line, onChange, onSave }: {
  path: string;
  value: string;
  language: string;
  readOnly: boolean;
  /** Reveal this line when it changes (search results). */
  line?: number;
  onChange: (v: string) => void;
  /** Ctrl+S / ⌘S, with the editor's current text (React state may not have caught up with the last keystrokes). */
  onSave: (content: string) => void;
}) {
  const dark = useDarkMode();
  const save = useRef(onSave);
  save.current = onSave;
  const editorRef = useRef<Parameters<OnMount>[0] | null>(null);

  const onMount: OnMount = (editor, monaco) => {
    editorRef.current = editor;
    editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS, () => save.current(editor.getValue()));
  };

  useEffect(() => {
    const e = editorRef.current;
    if (e && line && line > 0) {
      e.revealLineInCenter(line);
      e.setPosition({ lineNumber: line, column: 1 });
      e.focus();
    }
  }, [line, path]);

  return (
    <MonacoEditor
      path={path}
      value={value}
      language={language}
      theme={dark ? "vs-dark" : "light"}
      loading={loading}
      onMount={onMount}
      onChange={(v) => onChange(v ?? "")}
      options={{ ...OPTIONS, readOnly, domReadOnly: readOnly }}
    />
  );
}

export function CodeDiff({ path, original, modified, language }: { path: string; original: string; modified: string; language: string }) {
  const dark = useDarkMode();
  return (
    <DiffEditor
      original={original}
      modified={modified}
      originalModelPath={`diff-original://${path}`}
      modifiedModelPath={`diff-modified://${path}`}
      language={language}
      theme={dark ? "vs-dark" : "light"}
      loading={loading}
      options={{ ...OPTIONS, readOnly: true, renderSideBySide: true, originalEditable: false }}
    />
  );
}
