/** The decision model the gateway may ask for a command's risk class: its settings, as GET /api/decision-model
 * answers them (never the key), and the answer of its Test. */
export type DecisionModelSettings = {
  enabled: boolean;
  model: string | null;
  api_base: string | null;
  key_set: boolean;
  key_changed_at: string | null;
  updated_at: string;
};

export type DecisionTestResult = {
  ok: boolean;
  ms: number;
  model: string | null;
  probabilities: { server_read: number; change: number; destructive: number } | null;
  steering: number | null;
  reason: string | null;
};

/** LiteLLM's name of the model a new setup starts with: the provider first. */
export const DEFAULT_MODEL = "openrouter/typesafe/jev-1.13";

export type DecisionModelBadge = "on" | "off" | "not_set_up";

export function badgeOf(settings: DecisionModelSettings): DecisionModelBadge {
  if (settings.model === null) return "not_set_up";
  return settings.enabled ? "on" : "off";
}

/** Why the model gave no usable answer, one sentence for each reason the backend gives. */
export const SILENT_REASON_TEXT: Record<string, string> = {
  too_slow: "The model did not answer in time.",
  unreachable: "The provider could not be reached.",
  key_refused: "The provider refused the model key.",
  unknown_model: "The provider does not know this model.",
  provider_error: "The provider answered with an error.",
  refused: "The model refused to answer.",
  out_of_shape: "The model's answer was not in the expected shape.",
  vault_unavailable: "The model key could not be read: the vault was not answering.",
  error: "The model could not be asked.",
};
