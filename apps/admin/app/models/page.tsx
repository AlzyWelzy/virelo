// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { ModelsPage } from "./ModelsPage";

export const metadata: Metadata = { title: "Models" };

export default function Page() {
  return <ModelsPage />;
}
