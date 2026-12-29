/** The embedding model that search by meaning needs: its settings, as GET /api/embedding-model answers them (never the
 * key), how many entries are ready, and the answer of its Test. */
export type EmbeddingModelSettings = {
  enabled: boolean;
  model: string | null;
  api_base: string | null;
  key_set: boolean;
  key_changed_at: string | null;
  updated_at: string;
  ready: number;
  total: number;
  last_failure: string | null;
  last_failure_at: string | null;
  retry_at: string | null;
};

export type EmbeddingTestResult = { ok: boolean; ms: number; dimensions: number | null; reason: string | null };

export type EmbeddingModelBadge = "on" | "off" | "failing" | "not_set_up";

export function badgeOf(settings: EmbeddingModelSettings): EmbeddingModelBadge {
  if (settings.model === null) return "not_set_up";
  if (!settings.enabled) return "off";
  return settings.last_failure === null ? "on" : "failing";
}

const FAILURE_TEXT: Record<string, string> = {
  too_slow: "The model did not answer in time.",
  unreachable: "The model could not be reached.",
  key_refused: "The provider refused the model key.",
  unknown_model: "The provider does not know this model.",
  rate_limited: "The provider is getting too many requests.",
  refused: "The provider refused the text. Check the model's name.",
  provider_error: "The provider answered with an error.",
  out_of_shape: "The model's answer was not in the expected shape.",
  vault_unavailable: "The model key could not be read: the vault was not answering.",
  error: "The model could not be asked.",
};

/** Why the model gave no usable answer, one sentence for each reason the backend gives. */
export function failureText(reason: string): string {
  return FAILURE_TEXT[reason] ?? FAILURE_TEXT.error;
}
