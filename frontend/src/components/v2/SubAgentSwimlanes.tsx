import { Bot, DollarSign, ShieldAlert, CheckCircle2, Loader2 } from "lucide-react";

export interface LiveSubAgent {
  id: string;
  role: string;
  track_id: string;
  status: "running" | "completed";
}

interface SubAgentSwimlanesProps {
  agents: LiveSubAgent[];
  estimatedCostUsd: number;
  maxCostUsd: number;
  tokensUsed: number;
  gapReason?: string;
}

const ROLE_LABELS: Record<string, { label: string; accent: string }> = {
  general: { label: "General Researcher", accent: "text-sky-300 border-sky-400/25 bg-sky-500/10" },
  evidence_hunter: { label: "Evidence & Numbers", accent: "text-emerald-300 border-emerald-400/25 bg-emerald-500/10" },
  skeptic: { label: "Skeptic / Falsifier", accent: "text-amber-300 border-amber-400/25 bg-amber-500/10" },
  mechanism: { label: "Mechanism Explainer", accent: "text-purple-300 border-purple-400/25 bg-purple-500/10" },
  domain_specialist: { label: "Domain Specialist", accent: "text-indigo-300 border-indigo-400/25 bg-indigo-500/10" },
};

export function SubAgentSwimlanes({
  agents,
  estimatedCostUsd,
  maxCostUsd,
  tokensUsed,
  gapReason,
}: SubAgentSwimlanesProps) {
  const costPct = maxCostUsd > 0 ? Math.min(100, Math.round((estimatedCostUsd / maxCostUsd) * 100)) : 0;

  return (
    <div className="rounded-xl border border-white/10 bg-black/25 p-3.5 my-4 space-y-3">
      {/* Budget & Quota Meter Header */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/10 pb-2.5">
        <div className="flex items-center gap-2 text-xs font-medium text-slate-200">
          <Bot className="size-4 text-indigo-400" />
          <span>Supervisor Fleet (Isolated Contexts)</span>
        </div>
        <div className="flex items-center gap-3 text-xs font-mono">
          <span className="inline-flex items-center gap-1 text-emerald-300">
            <DollarSign className="size-3.5" />
            ${estimatedCostUsd.toFixed(4)} / ${maxCostUsd.toFixed(2)} ({costPct}%)
          </span>
          <span className="text-slate-400">
            {tokensUsed > 0 ? `${(tokensUsed / 1000).toFixed(1)}k tok` : "Pacing active"}
          </span>
        </div>
      </div>

      {/* Sub-Agent Pills */}
      {agents.length > 0 ? (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2">
          {agents.map((a) => {
            const meta = ROLE_LABELS[a.role] || ROLE_LABELS.general;
            return (
              <div
                key={a.id}
                className={`flex items-center justify-between gap-2 rounded-lg border px-3 py-2 text-xs ${meta.accent}`}
              >
                <div className="min-w-0">
                  <div className="font-medium truncate">{meta.label}</div>
                  <div className="text-[10px] opacity-75 font-mono truncate">
                    {a.track_id} • {a.id}
                  </div>
                </div>
                {a.status === "completed" ? (
                  <CheckCircle2 className="size-4 text-emerald-400 shrink-0" />
                ) : (
                  <Loader2 className="size-4 animate-spin shrink-0" />
                )}
              </div>
            );
          })}
        </div>
      ) : (
        <div className="text-xs text-slate-400 flex items-center gap-2">
          <Loader2 className="size-3.5 animate-spin text-indigo-400" />
          <span>Supervisor decomposing tracks & enforcing AIMD rate-limit caps...</span>
        </div>
      )}

      {gapReason && (
        <div className="flex items-center gap-2 text-[11px] text-slate-300 bg-white/[0.03] rounded-lg px-3 py-1.5 border border-white/5">
          <ShieldAlert className="size-3.5 text-amber-300 shrink-0" />
          <span>Gap Analyzer: {gapReason}</span>
        </div>
      )}
    </div>
  );
}
