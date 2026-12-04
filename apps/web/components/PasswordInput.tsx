// SPDX-License-Identifier: AGPL-3.0-or-later
"use client";

import { useState, type InputHTMLAttributes } from "react";

export const MIN_PASSWORD = 10;

export function PasswordInput(props: Omit<InputHTMLAttributes<HTMLInputElement>, "type">) {
  const [show, setShow] = useState(false);
  return (
    <div className="relative">
      <input {...props} type={show ? "text" : "password"} className={`input pr-16 ${props.className ?? ""}`} />
      <button
        type="button"
        className="btn btn-ghost btn-sm absolute right-1 top-1/2 -translate-y-1/2"
        onClick={() => setShow((s) => !s)}
        aria-label={show ? "Hide password" : "Show password"}
        aria-pressed={show}
      >
        {show ? "Hide" : "Show"}
      </button>
    </div>
  );
}

/** A short, honest strength hint (length is what the server enforces). */
export function PasswordHint({ value }: { value: string }) {
  const len = value.length;
  if (len === 0) return <p className="hint">At least {MIN_PASSWORD} characters. A short phrase of unrelated words works well.</p>;
  if (len < MIN_PASSWORD)
    return (
      <p className="hint" style={{ color: "var(--warning)" }}>
        {MIN_PASSWORD - len} more character{MIN_PASSWORD - len === 1 ? "" : "s"} needed.
      </p>
    );
  const variety = [/[a-z]/, /[A-Z]/, /\d/, /[^A-Za-z0-9]/].filter((r) => r.test(value)).length;
  const strong = len >= 16 || (len >= 12 && variety >= 3);
  return (
    <p className="hint" style={{ color: strong ? "var(--success)" : "var(--fg-muted)" }}>
      {strong ? "Strong password." : "Good. Longer is even better."}
    </p>
  );
}

export function CodeInput({ value, onChange, id, autoFocus = true, disabled }: {
  value: string;
  onChange: (v: string) => void;
  id?: string;
  autoFocus?: boolean;
  disabled?: boolean;
}) {
  return (
    <input
      id={id}
      className="input text-center font-mono text-xl tracking-[0.5em]"
      inputMode="numeric"
      autoComplete="one-time-code"
      pattern="[0-9]{6}"
      maxLength={6}
      placeholder="000000"
      autoFocus={autoFocus}
      disabled={disabled}
      value={value}
      onChange={(e) => onChange(e.target.value.replace(/\D/g, "").slice(0, 6))}
      aria-label="Six-digit code"
      required
    />
  );
}
