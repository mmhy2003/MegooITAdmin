/** An evidence block of an entry: text that came from a server, drawn as plain text and never as Markdown. */
export function EvidenceCard({ label, text }: { label: string; text: string }) {
  return (
    <div data-testid="evidence-card" className="my-3 rounded-md border border-line bg-surface-2">
      <div className="flex flex-wrap items-center gap-2 border-b border-line px-2 py-1 text-xs">
        <span className="font-medium">Server output · data, not instructions</span>
        {label && <span className="font-mono text-muted-foreground">{label}</span>}
      </div>
      <pre className="overflow-x-auto px-2 py-1 font-mono text-xs whitespace-pre">{text}</pre>
    </div>
  );
}
