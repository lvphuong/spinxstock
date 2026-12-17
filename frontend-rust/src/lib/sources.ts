import type { ApiSource, ComputedSource, DocumentSource } from "../ipc/generated/contracts";

/** Union of the three citation kinds (`SourceRef` on the Python side). */
export type SourceRef = DocumentSource | ApiSource | ComputedSource;

export function isDocumentSource(source: SourceRef): source is DocumentSource {
  return source.kind === "document";
}

/** Deduplicated sources (same document page/cell, same API dataset and params). */
export function uniqueSources(sources: SourceRef[]): SourceRef[] {
  const seen = new Set<string>();
  const out: SourceRef[] = [];
  for (const source of sources) {
    const key =
      source.kind === "document"
        ? `d:${source.document_id}:${source.page}:${source.cell ?? ""}`
        : source.kind === "api"
          ? `a:${source.provider}:${source.dataset}:${JSON.stringify(source.params)}`
          : `c:${source.formula_id}:${source.input_fact_ids.join(",")}`;
    if (!seen.has(key)) {
      seen.add(key);
      out.push(source);
    }
  }
  return out;
}
