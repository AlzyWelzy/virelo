// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { NotificationsPage } from "@/components/collab/NotificationsPage";

export const metadata: Metadata = { title: "Notifications" };

export default function Page() {
  return <NotificationsPage />;
}
