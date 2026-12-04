// SPDX-License-Identifier: AGPL-3.0-or-later
import { AuthLayout } from "@/components/AuthCard";

export default function Layout({ children }: { children: React.ReactNode }) {
  return <AuthLayout>{children}</AuthLayout>;
}
