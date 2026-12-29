import {
  Compass,
  GitBranch,
  Cpu,
  RefreshCw,
  FileText,
  ShieldCheck,
  Search,
  BarChart3,
  Scale,
  Wrench,
  BookOpen,
  CheckCircle2,
  Loader2,
  PauseCircle,
} from "lucide-react";
import type { LiveSubAgent } from "./SubAgentSwimlanes";

interface AgentWorkflowCanvasProps {
  /** -1 = idle blueprint mode, 0..5 = active pipeline stage index */
  activeStageIndex: number;
  isPausedHitl: boolean;
  autoApprove: boolean;
  rounds: number;
  maxCostUsd: number;
  mode: string;
  liveSubAgents?: LiveSubAgent[];
}

const ORCHESTRATION_NODES = [
  {
    id: "clarify",
    step: "01",
    name: "Clarifier",
    sub: "Research Brief",
    icon: Compass,
  },
  {
    id: "plan",
    step: "02",
    name: "Planner",
    sub: "Tracks & Hypotheses",
    icon: GitBranch,
  },
  {
    id: "supervisor",
    step: "03",
    name: "Supervisor",
    sub: "Parallel Fan-Out",
    icon: Cpu,
  },
  {
    id: "gap",
    step: "04",
    name: "Gap Loop",
    sub: "Coverage Reflector",
    icon: RefreshCw,
  },
  {
    id: "synth",
    step: "05",
    name: "Synthesizer",
    sub: "Evidence Dossier",
    icon: FileText,
  },
  {
    id: "audit",
    step: "06",
    name: "Citation Auditor",
    sub: "SHA-256 Entailment",
    icon: ShieldCheck,
  },
];

const SPECIALIST_FLEET = [
  {
    role: "general",
    name: "General Researcher",
    desc: "Primary sources & landscape",
    icon: Search,
    color: "text-sky-300 border-sky-400/25 bg-sky-500/10",
  },
  {
    role: "evidence_hunter",
    name: "Evidence & Numbers",
    desc: "Benchmarks, filings & metrics",
    icon: BarChart3,
    color: "text-emerald-300 border-emerald-400/25 bg-emerald-500/10",
  },
  {
    role: "skeptic",
    name: "Skeptic / Falsifier",
    desc: "Counter-evidence & failure modes",
    icon: Scale,
    color: "text-amber-300 border-amber-400/25 bg-amber-500/10",
  },
  {
    role: "mechanism",
    name: "Mechanism Explainer",
    desc: "Architecture & causal paths",
    icon: Wrench,
    color: "text-purple-300 border-purple-400/25 bg-purple-500/10",
  },
  {
    role: "domain_specialist",
    name: "Domain Specialist",
    desc: "Papers, RFCs & standards",
    icon: BookOpen,
    color: "text-indigo-300 border-indigo-400/25 bg-indigo-500/10",
  },
];

export function AgentWorkflowCanvas({
  activeStageIndex,
  isPausedHitl,
  autoApprove,
  rounds,
  maxCostUsd,
  mode,
  liveSubAgents = [],
}: AgentWorkflowCanvasProps) {
  const isIdle = activeStageIndex < 0;
  const activeParallelCount = mode === "brief" ? 2 : mode === "deep" ? 4 : 3;

  return (
    <section
      aria-label="Multi-agent deep research workflow graph"
      className="w-full rounded-2xl border border-white/12 bg-slate-950/55 backdrop-blur-xl p-4 sm:p-5 shadow-[0_20px_50px_rgba(0,0,0,0.45),inset_0_1px_0_rgba(255,255,255,0.08)]"
    >
      {/* Top Status Strip */}
      <div className="flex flex-wrap items-center justify-between gap-2 pb-3.5 mb-4 border-b border-white/10">
        <div className="flex items-center gap-2">
          <span
            className={`size-2 rounded-full ${
              isIdle
                ? "bg-indigo-400 shadow-[0_0_8px_rgba(129,140,248,0.85)]"
                : isPausedHitl
                ? "bg-amber-400 animate-pulse shadow-[0_0_8px_rgba(251,191,36,0.9)]"
                : "bg-emerald-400 animate-pulse shadow-[0_0_8px_rgba(52,211,153,0.9)]"
            }`}
          />
          <span className="text-[11px] font-semibold uppercase tracking-[0.18em] text-slate-200">
            {isIdle
              ? "Agentic Workflow Blueprint"
              : isPausedHitl
              ? "Workflow Paused · Human-in-the-Loop Gate"
              : "Agentic Workflow Executing"}
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-[11px] font-mono text-slate-400">
          <span className="rounded-md border border-white/10 bg-white/[0.03] px-2 py-0.5 text-slate-300">
            Max {rounds} {rounds === 1 ? "Round" : "Rounds"}
          </span>
          <span className="rounded-md border border-emerald-400/20 bg-emerald-500/10 px-2 py-0.5 text-emerald-300">
            Cap ${maxCostUsd.toFixed(2)}
          </span>
          <span
            className={`rounded-md border px-2 py-0.5 ${
              !autoApprove
                ? "border-amber-400/30 bg-amber-500/15 text-amber-200"
                : "border-white/10 bg-white/[0.03] text-slate-400"
            }`}
          >
            {autoApprove ? "HITL: Auto" : "HITL: Approve Plan"}
          </span>
        </div>
      </div>

      {/* Primary 6-Node Orchestration Spine */}
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2.5">
        {ORCHESTRATION_NODES.map((node, idx) => {
          const Icon = node.icon;
          const isCompleted = !isIdle && idx < activeStageIndex;
          const isActive = !isIdle && idx === activeStageIndex;
          const isHitlNode = node.id === "plan" && (!autoApprove || isPausedHitl);

          let cardStyle =
            "border-white/10 bg-white/[0.025] text-slate-300 hover:border-white/20";
          if (isCompleted) {
            cardStyle =
              "border-emerald-400/35 bg-emerald-500/10 text-emerald-100";
          } else if (isActive && isPausedHitl) {
            cardStyle =
              "border-amber-400/60 bg-amber-500/15 text-amber-100 shadow-[0_0_20px_rgba(251,191,36,0.18)]";
          } else if (isActive) {
            cardStyle =
              "border-indigo-400/70 bg-indigo-500/20 text-white shadow-[0_0_22px_rgba(99,102,241,0.28)]";
          }

          return (
            <div
              key={node.id}
              className={`relative rounded-xl border p-3 transition-all duration-200 ${cardStyle}`}
            >
              <div className="flex items-center justify-between mb-1.5">
                <span className="font-mono text-[10px] opacity-70">{node.step}</span>
                {isCompleted ? (
                  <CheckCircle2 className="size-3.5 text-emerald-400" />
                ) : isActive && isPausedHitl ? (
                  <PauseCircle className="size-3.5 text-amber-300 animate-pulse" />
                ) : isActive ? (
                  <Loader2 className="size-3.5 text-indigo-300 animate-spin" />
                ) : (
                  <Icon className="size-3.5 opacity-75" />
                )}
              </div>
              <div className="text-xs font-semibold tracking-tight leading-tight">
                {node.name}
              </div>
              <div className="text-[10px] opacity-70 mt-0.5 leading-snug">
                {isHitlNode ? "HITL Approval Gate" : node.sub}
              </div>
            </div>
          );
        })}
      </div>

      {/* Parallel Specialist Sub-Agent Fan-Out Branch */}
      <div className="mt-3.5 pt-3.5 border-t border-dashed border-white/10">
        <div className="flex items-center justify-between mb-2">
          <span className="text-[10px] font-mono uppercase tracking-[0.16em] text-slate-400">
            ↳ Supervisor Parallel Fan-Out ({activeParallelCount} Isolated Sub-Agents · Worker Tier)
          </span>
          <span className="text-[10px] font-mono text-slate-500 hidden sm:inline">
            Condensed ResearchNotes + Dedupe Guard
          </span>
        </div>

        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-2">
          {SPECIALIST_FLEET.map((spec, idx) => {
            const Icon = spec.icon;
            const liveMatch = liveSubAgents.find((a) => a.role === spec.role);
            const willRun = idx < activeParallelCount || Boolean(liveMatch);

            return (
              <div
                key={spec.role}
                className={`rounded-lg border px-2.5 py-2 transition-all ${
                  liveMatch
                    ? `${spec.color} shadow-[0_0_16px_rgba(99,102,241,0.16)]`
                    : willRun
                    ? `${spec.color} opacity-90`
                    : "border-white/8 bg-white/[0.015] text-slate-500 opacity-55"
                }`}
              >
                <div className="flex items-center justify-between gap-1.5">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <Icon className="size-3 shrink-0" />
                    <span className="text-[11px] font-medium truncate">
                      {spec.name}
                    </span>
                  </div>
                  {liveMatch?.status === "completed" ? (
                    <CheckCircle2 className="size-3 text-emerald-400 shrink-0" />
                  ) : liveMatch?.status === "running" ? (
                    <Loader2 className="size-3 animate-spin shrink-0" />
                  ) : null}
                </div>
                <div className="text-[10px] opacity-75 truncate mt-0.5">
                  {spec.desc}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </section>
  );
}
