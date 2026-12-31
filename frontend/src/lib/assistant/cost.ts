/** Microdollars as dollars, to the hundredth of a cent. */
export function formatCost(microusd: number): string {
  return `$${(microusd / 1_000_000).toFixed(4)}`;
}
