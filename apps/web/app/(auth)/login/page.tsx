// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { Suspense } from "react";
import { AuthLoading } from "@/components/AuthCard";
import { LoginForm } from "./LoginForm";

export const metadata: Metadata = { title: "Sign in" };

export default function Page() {
  return (
    <Suspense fallback={<AuthLoading />}>
      <LoginForm />
    </Suspense>
  );
}
