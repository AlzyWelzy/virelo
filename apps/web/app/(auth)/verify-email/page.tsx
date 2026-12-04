// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { Suspense } from "react";
import { AuthLoading } from "@/components/AuthCard";
import { VerifyEmail } from "./VerifyEmail";

export const metadata: Metadata = { title: "Confirm email" };

export default function Page() {
  return (
    <Suspense fallback={<AuthLoading />}>
      <VerifyEmail />
    </Suspense>
  );
}
