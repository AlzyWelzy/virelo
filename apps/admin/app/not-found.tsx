// SPDX-License-Identifier: AGPL-3.0-or-later
import Link from "next/link";
import { EmptyState } from "@/components/ui";

export default function NotFound() {
  return (
    <div className="card">
      <EmptyState
        title="Page not found"
        action={
          <Link href="/" className="btn btn-primary">
            Go to overview
          </Link>
        }
      >
        This admin page doesn&apos;t exist. Use the navigation to find what you&apos;re looking for.
      </EmptyState>
    </div>
  );
}
