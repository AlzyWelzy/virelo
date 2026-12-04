// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { Suspense } from "react";
import { AuthLoading } from "@/components/AuthCard";
import { SignupForm } from "./SignupForm";

export const metadata: Metadata = { title: "Create an account" };

export default function Page() {
  return (
    <Suspense fallback={<AuthLoading />}>
      <SignupForm />
    </Suspense>
  );
}
