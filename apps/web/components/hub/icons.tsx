// SPDX-License-Identifier: AGPL-3.0-or-later
// Icons used by the Community Hub pages (kept here so components/icons.tsx stays untouched).
import type { SVGProps } from "react";

type P = SVGProps<SVGSVGElement> & { size?: number };

function Svg({ size = 16, children, ...rest }: P & { children: React.ReactNode }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      {...rest}
    >
      {children}
    </svg>
  );
}

export const IconPackage = (p: P) => (
  <Svg {...p}>
    <path d="m21 7.5-9-5-9 5v9l9 5 9-5v-9Z" />
    <path d="m3 7.5 9 5 9-5M12 12.5V21.5" />
    <path d="m7.5 5 9 5" />
  </Svg>
);

export const IconSignature = (p: P) => (
  <Svg {...p}>
    <path d="M12 3 4 6v6c0 4.5 3.4 8.3 8 9 4.6-.7 8-4.5 8-9V6l-8-3Z" />
    <path d="m9 12 2 2 4-4" />
  </Svg>
);
