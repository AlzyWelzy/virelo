// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { UsersPage } from "./UsersPage";

export const metadata: Metadata = { title: "Users" };

export default function Page() {
  return <UsersPage />;
}
