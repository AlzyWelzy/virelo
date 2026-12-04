// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Metadata } from "next";
import { SocialPlatformsPage } from "./SocialPlatformsPage";

export const metadata: Metadata = { title: "Social platforms" };

export default function Page() {
  return <SocialPlatformsPage />;
}
