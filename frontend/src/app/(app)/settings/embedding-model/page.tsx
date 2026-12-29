import type { Metadata } from "next";
import { EmbeddingModelPage } from "@/components/settings/embedding-model-page";

export const metadata: Metadata = { title: "Embedding model" };

export default function EmbeddingModelRoute() {
  return <EmbeddingModelPage />;
}
