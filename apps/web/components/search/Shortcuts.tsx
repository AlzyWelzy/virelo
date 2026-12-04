// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { useApp } from "@/lib/app-context";
import { canWrite } from "@/lib/types";
import { isTyping, OPEN_SHORTCUTS_EVENT, useModKey } from "@/lib/workspaceui";
import { Dialog } from "../ui";

function Keys({ keys }: { keys: string[] }) {
  return (
    <span className="flex shrink-0 items-center gap-1">
      {keys.map((k, i) => (
        <kbd key={i} className="kbd">
          {k}
        </kbd>
      ))}
    </span>
  );
}

/** Global keyboard shortcuts, and the dialog that lists them ("?"). */
export function Shortcuts() {
  const { workspace } = useApp();
  const router = useRouter();
  const mod = useModKey();
  const [open, setOpen] = useState(false);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const k = e.key.toLowerCase();
      if ((e.metaKey || e.ctrlKey) && e.shiftKey && !e.altKey && k === "o") {
        if (!canWrite(workspace?.role)) return;
        e.preventDefault();
        router.push("/");
        requestAnimationFrame(() => document.getElementById("composer")?.focus());
        return;
      }
      if (e.key === "?" && !e.metaKey && !e.ctrlKey && !e.altKey && !isTyping(e.target) && !document.querySelector("dialog[open]")) {
        e.preventDefault();
        setOpen(true);
      }
    };
    const onOpen = () => setOpen(true);
    document.addEventListener("keydown", onKey);
    window.addEventListener(OPEN_SHORTCUTS_EVENT, onOpen);
    return () => {
      document.removeEventListener("keydown", onKey);
      window.removeEventListener(OPEN_SHORTCUTS_EVENT, onOpen);
    };
  }, [router, workspace?.role]);

  const rows: { keys: string[]; what: string }[] = [
    { keys: [mod, "K"], what: "Search the workspace and jump to a page" },
    { keys: [mod, "Shift", "O"], what: "New chat" },
    { keys: ["/"], what: "Focus the message box" },
    { keys: ["Enter"], what: "Send the message" },
    { keys: ["Shift", "Enter"], what: "New line in the message" },
    { keys: ["Esc"], what: "Stop the answer (in the message box), close a dialog" },
    { keys: ["↑"], what: "Edit your last message (in an empty message box)" },
    { keys: ["?"], what: "Show these shortcuts" },
  ];

  return (
    <Dialog open={open} onClose={() => setOpen(false)} title="Keyboard shortcuts" description="Single-key shortcuts work when you are not typing in a field.">
      <ul className="divide-y divide-border pb-1">
        {rows.map((r) => (
          <li key={r.what} className="flex items-center justify-between gap-4 py-2.5 text-sm">
            <span>{r.what}</span>
            <Keys keys={r.keys} />
          </li>
        ))}
      </ul>
    </Dialog>
  );
}
