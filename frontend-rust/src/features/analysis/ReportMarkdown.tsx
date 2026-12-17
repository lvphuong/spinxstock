// Markdown of an analysis report with clickable citation chips.
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

import type { Citation } from "../../ipc/generated/contracts";
import { citationIdFromHref, linkCitations } from "../../lib/citations";
import { sourceLabel } from "../../lib/format";
import { useCitation } from "../../state/nav";

export function ReportMarkdown({
  markdown,
  citations,
  context,
}: {
  markdown: string;
  /** Known citations; while streaming they are not known yet and chips are inert. */
  citations: Map<string, Citation>;
  context: string;
}) {
  const show = useCitation((s) => s.show);
  const components: Components = {
    a: ({ href, children }) => {
      const id = citationIdFromHref(href);
      if (id === null) {
        // reports never need outbound links; render as text so nothing opens a browser
        return <span className="md-link">{children}</span>;
      }
      const citation = citations.get(id);
      if (!citation) {
        return <sup className="cite cite--pending">[{id}]</sup>;
      }
      return (
        <sup>
          <button
            type="button"
            className="cite"
            title={sourceLabel(citation.source)}
            onClick={() => show({ title: `${context} · [${id}]`, sources: [citation.source] })}
          >
            {id}
          </button>
        </sup>
      );
    },
    table: ({ children }) => (
      <div className="table-wrap">
        <table className="table table--compact">{children}</table>
      </div>
    ),
  };
  return (
    <div className="markdown">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>
        {linkCitations(markdown)}
      </ReactMarkdown>
    </div>
  );
}
