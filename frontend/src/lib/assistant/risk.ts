/** The theme's colours of a risk class: the label, and the classes of its text, its border and its background. */
export type RiskStyle = { label: string; text: string; border: string; bg: string };

export const RISK: Record<"platform_read" | "server_read" | "change" | "destructive" | "forbidden", RiskStyle> = {
  platform_read: { label: "Platform read", text: "text-muted-foreground", border: "border-line", bg: "bg-muted" },
  server_read: { label: "Server read", text: "text-cyan-ink", border: "border-cyan", bg: "bg-cyan/10" },
  change: { label: "Change", text: "text-amber-ink", border: "border-amber", bg: "bg-amber/10" },
  destructive: { label: "Destructive", text: "text-pink-ink", border: "border-pink", bg: "bg-pink/10" },
  forbidden: { label: "Forbidden", text: "text-pink-ink", border: "border-pink", bg: "bg-pink/10" },
};

/** The colours of a risk class; a class this page does not know is shown by its name, muted. */
export function riskOf(cls: string): RiskStyle {
  if (Object.hasOwn(RISK, cls)) return RISK[cls as keyof typeof RISK];
  return { label: cls, text: "text-muted-foreground", border: "border-line", bg: "bg-muted" };
}
