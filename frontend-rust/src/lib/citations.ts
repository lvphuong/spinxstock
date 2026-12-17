// Citation markers in report markdown: the agent writes `[^c12]` after each sourced number.

export const CITE_RE = /\[\^(c\d+)\]/g;
export const CITE_HREF_PREFIX = "#cite-";

/** Turn `[^c12]` markers into links `[c12](#cite-c12)` the markdown renderer maps to chips. */
export function linkCitations(markdown: string): string {
  return markdown.replace(CITE_RE, (_, id: string) => `[${id}](${CITE_HREF_PREFIX}${id})`);
}

/** Citation ids in order of first appearance. */
export function citedIds(markdown: string): string[] {
  const seen: string[] = [];
  for (const match of markdown.matchAll(CITE_RE)) {
    if (!seen.includes(match[1])) seen.push(match[1]);
  }
  return seen;
}

export function citationIdFromHref(href: string | undefined): string | null {
  return href?.startsWith(CITE_HREF_PREFIX) ? href.slice(CITE_HREF_PREFIX.length) : null;
}
