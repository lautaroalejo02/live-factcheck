export function Voice({ label, index }: { label: string; index: number | undefined }) {
  return <span className={`voice voice-${index ?? 0}`}>{label}</span>;
}
