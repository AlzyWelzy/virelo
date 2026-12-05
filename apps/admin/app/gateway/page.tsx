// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { GatewayPage } from "./GatewayPage";

export const metadata: Metadata = { title: "Model gateway" };

export default function Page() {
  return <GatewayPage />;
}
