// Decorative inline SVG for the floating monitor. Every button carries its own label.
const HIDDEN = { "aria-hidden": true, focusable: false } as const;

export function MinimizeIcon() {
  return (
    <svg {...HIDDEN} viewBox="0 0 24 24">
      <path d="M4 14h16" />
    </svg>
  );
}

export function CloseIcon() {
  return (
    <svg {...HIDDEN} viewBox="0 0 24 24">
      <path d="m5 5 14 14M19 5 5 19" />
    </svg>
  );
}

/** Points up; the transcript drawer flips it when open. */
export function ChevronUpIcon() {
  return (
    <svg {...HIDDEN} viewBox="0 0 24 24">
      <path d="m6 15 6-6 6 6" />
    </svg>
  );
}

export function ArrowUpIcon() {
  return (
    <svg {...HIDDEN} viewBox="0 0 24 24">
      <path d="M12 20V5m-6 6 6-6 6 6" />
    </svg>
  );
}
