import { ShieldCheck, ExternalLink, Hash } from "lucide-react";

export interface CitationItem {
  id?: string;
  url: string;
  title?: string;
  content_hash?: string;
}

interface ProvenanceCitationsProps {
  citations: CitationItem[];
  groundednessScore?: number;
}

export function ProvenanceCitations({ citations, groundednessScore }: ProvenanceCitationsProps) {
  if (!citations || citations.length === 0) return null;

  return (
    <section
      aria-label="Verified sources and excerpt provenance"
      className="mt-6 rounded-xl border border-white/10 bg-black/25 p-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/10 pb-3 mb-3">
        <div className="flex items-center gap-2">
          <ShieldCheck className="size-4 text-emerald-400" />
          <h3 className="text-sm font-semibold text-white">
            Verified Sources &amp; Excerpt Provenance ({citations.length})
          </h3>
        </div>
        {typeof groundednessScore === "number" && (
          <span className="rounded-full border border-emerald-400/30 bg-emerald-500/10 px-2.5 py-0.5 text-xs font-mono text-emerald-300">
            Groundedness: {Math.round(groundednessScore * 100)}%
          </span>
        )}
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
        {citations.map((c, idx) => (
          <a
            key={`${c.url}-${idx}`}
            href={c.url}
            target="_blank"
            rel="noopener noreferrer"
            className="group flex flex-col justify-between gap-1.5 rounded-lg border border-white/10 bg-white/[0.02] p-3 hover:border-indigo-400/40 hover:bg-white/[0.05] transition-colors"
          >
            <div className="flex items-start justify-between gap-2">
              <span className="text-xs font-medium text-slate-100 group-hover:text-white line-clamp-2">
                <span className="font-mono text-indigo-300 mr-1.5">[{idx + 1}]</span>
                {c.title || c.url}
              </span>
              <ExternalLink className="size-3.5 text-slate-400 group-hover:text-indigo-300 shrink-0 mt-0.5" />
            </div>
            <div className="flex items-center justify-between gap-2 text-[11px] text-slate-400 font-mono">
              <span className="truncate">{c.url}</span>
              {c.content_hash && (
                <span
                  className="inline-flex items-center gap-1 shrink-0 rounded bg-white/[0.06] px-1.5 py-0.5 text-[10px] text-slate-300"
                  title={`SHA-256 excerpt hash: ${c.content_hash}`}
                >
                  <Hash className="size-2.5 text-emerald-400" />
                  {c.content_hash.slice(0, 10)}
                </span>
              )}
            </div>
          </a>
        ))}
      </div>
    </section>
  );
}
