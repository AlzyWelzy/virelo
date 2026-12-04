// SPDX-License-Identifier: AGPL-3.0-or-later
// The proxy's admin gate sends administrators without two-factor authentication here.
import type { Metadata } from "next";
import { Suspense } from "react";
import { LoadingState } from "@/components/ui";
import { SettingsPage } from "@/components/settings/SettingsPage";

export const metadata: Metadata = { title: "Security settings" };

export default function Page() {
  return (
    <Suspense fallback={<LoadingState label="Loading settings…" />}>
      <SettingsPage focus="security" />
    </Suspense>
  );
}
