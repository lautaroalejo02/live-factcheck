// Decorative inline SVG for the floating shell. Buttons carry their own labels.
const HIDDEN = { "aria-hidden": true, focusable: false } as const;

export function GripIcon() {
  return (
    <svg {...HIDDEN} viewBox="0 0 24 24">
      <path d="M9 6h.01M15 6h.01M9 12h.01M15 12h.01M9 18h.01M15 18h.01" strokeWidth="3" />
    </svg>
  );
}

export function MinimizeIcon() {
  return (
    <svg {...HIDDEN} viewBox="0 0 24 24">
      <path d="M5 12h14" />
    </svg>
  );
}

export function CloseIcon() {
  return (
    <svg {...HIDDEN} viewBox="0 0 24 24">
      <path d="m6 6 12 12M18 6 6 18" />
    </svg>
  );
}
