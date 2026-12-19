// Decorative inline SVG. Every icon sits next to text, so assistive tech skips it.
const HIDDEN = { "aria-hidden": true, focusable: false } as const;

export function MarkIcon() {
  return (
    <svg {...HIDDEN} viewBox="0 0 32 32">
      <path strokeWidth="3.5" d="M3 14v5m6-12v18m6-22v11m0 7 5 5 10-17" />
    </svg>
  );
}

export function WaveIcon() {
  return (
    <svg {...HIDDEN} viewBox="0 0 24 24">
      <path d="M2 10v4m5-9v14m5-17v20m5-15v10m5-7v4" />
    </svg>
  );
}

export function CheckIcon() {
  return (
    <svg {...HIDDEN} viewBox="0 0 24 24">
      <circle cx="12" cy="12" r="10" />
      <path d="m7 12 3 3 7-7" />
    </svg>
  );
}

export function CrossIcon() {
  return (
    <svg {...HIDDEN} viewBox="0 0 24 24">
      <path d="M8 2h8l6 6v8l-6 6H8l-6-6V8zM9 9l6 6m0-6-6 6" />
    </svg>
  );
}

export function HalfIcon() {
  return (
    <svg {...HIDDEN} viewBox="0 0 24 24">
      <circle cx="12" cy="12" r="10" />
      <path fill="currentColor" d="M12 2a10 10 0 0 0 0 20Z" />
    </svg>
  );
}

export function QuestionIcon() {
  return (
    <svg {...HIDDEN} viewBox="0 0 24 24">
      <path d="M12 1 23 12 12 23 1 12zM9.5 9a2.5 2.5 0 1 1 4 2L12 12.5v1m0 3h.01" />
    </svg>
  );
}

export function OutIcon() {
  return (
    <svg {...HIDDEN} viewBox="0 0 24 24">
      <path d="M6 18 19 5M7 5h12v12" />
    </svg>
  );
}

export function LockIcon() {
  return (
    <svg {...HIDDEN} viewBox="0 0 24 24">
      <rect x="4" y="10" width="16" height="12" rx="3" />
      <path d="M7 10V7a5 5 0 0 1 10 0v3m-5 5v2" />
    </svg>
  );
}

export function LinesIcon() {
  return (
    <svg {...HIDDEN} viewBox="0 0 24 24">
      <path d="M3 5h18M3 12h13M3 19h8" />
    </svg>
  );
}

export function ChevronIcon() {
  return (
    <svg {...HIDDEN} viewBox="0 0 24 24">
      <path d="m6 9 6 6 6-6" />
    </svg>
  );
}

export function StopIcon() {
  return (
    <svg {...HIDDEN} viewBox="0 0 10 10">
      <rect x="1" y="1" width="8" height="8" rx="1" />
    </svg>
  );
}
