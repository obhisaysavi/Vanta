import { useState } from "react";
import { Check, Plus, Trash2, ShieldCheck, DollarSign, Cpu } from "lucide-react";

export interface PendingPlanData {
  brief?: {
    research_goal?: string;
    question_type?: string;
    scope?: string;
  };
  sub_questions: string[];
  stopping_conditions?: string[];
}

interface PlanApprovalCardProps {
  query: string;
  plan: PendingPlanData;
  defaultMaxCostUsd: number;
  defaultParallelism: number;
  submitting: boolean;
  onApprove: (editedSubQuestions: string[], maxCostUsd: number, maxParallel: number) => void;
  onCancel: () => void;
}

export function PlanApprovalCard({
  query,
  plan,
  defaultMaxCostUsd,
  defaultParallelism,
  submitting,
  onApprove,
  onCancel,
}: PlanApprovalCardProps) {
  const [questions, setQuestions] = useState<string[]>(
    plan.sub_questions?.length ? plan.sub_questions : [query]
  );
  const [newQ, setNewQ] = useState("");
  const [maxCost, setMaxCost] = useState<number>(defaultMaxCostUsd);
  const [maxParallel, setMaxParallel] = useState<number>(defaultParallelism);

  const updateQuestion = (idx: number, val: string) => {
    setQuestions((prev) => prev.map((q, i) => (i === idx ? val : q)));
  };

  const removeQuestion = (idx: number) => {
    setQuestions((prev) => (prev.length > 1 ? prev.filter((_, i) => i !== idx) : prev));
  };

  const addQuestion = () => {
    const trimmed = newQ.trim();
    if (!trimmed) return;
    setQuestions((prev) => [...prev, trimmed]);
    setNewQ("");
  };

  return (
    <section
      aria-label="Human-in-the-loop research plan approval"
      className="console-card animate-fade-rise border border-indigo-400/30"
    >
      <div className="flex flex-wrap items-start justify-between gap-4 border-b border-white/10 pb-4 mb-5">
        <div>
          <div className="inline-flex items-center gap-2 rounded-full border border-amber-400/30 bg-amber-400/10 px-3 py-1 text-[11px] font-medium uppercase tracking-wider text-amber-300">
            <ShieldCheck className="size-3.5" />
            <span>Awaiting Plan Approval (HITL Gate)</span>
          </div>
          <h2
            className="text-2xl sm:text-3xl font-normal text-foreground mt-2"
            style={{ fontFamily: "'Instrument Serif', serif" }}
          >
            {query}
          </h2>
          {plan.brief?.research_goal && (
            <p className="text-xs text-slate-300 mt-1 max-w-2xl">
              Goal: {plan.brief.research_goal}
            </p>
          )}
        </div>
        {plan.brief?.question_type && (
          <span className="rounded-full border border-white/15 bg-white/5 px-3 py-1 text-xs font-mono text-indigo-300">
            {plan.brief.question_type}
          </span>
        )}
      </div>

      {/* Editable Sub-Questions */}
      <div className="space-y-2.5 mb-5">
        <div className="flex items-center justify-between">
          <label className="text-xs font-medium uppercase tracking-wider text-slate-400">
            Research Tracks & Sub-Questions ({questions.length})
          </label>
          <span className="text-[11px] text-slate-400">
            Edit before parallel sub-agents spend quota
          </span>
        </div>

        {questions.map((q, idx) => (
          <div key={idx} className="flex items-center gap-2">
            <span className="w-7 text-center font-mono text-xs text-indigo-300 shrink-0">
              T{idx + 1}
            </span>
            <input
              type="text"
              value={q}
              onChange={(e) => updateQuestion(idx, e.target.value)}
              aria-label={`Sub-question ${idx + 1}`}
              className="form-input !py-2 !text-sm"
            />
            <button
              type="button"
              onClick={() => removeQuestion(idx)}
              disabled={questions.length <= 1}
              aria-label={`Remove sub-question ${idx + 1}`}
              className="p-2 rounded-lg border border-white/10 bg-white/[0.03] text-slate-400 hover:text-rose-300 hover:border-rose-400/30 disabled:opacity-30 transition-colors cursor-pointer"
            >
              <Trash2 className="size-4" />
            </button>
          </div>
        ))}

        <div className="flex items-center gap-2 pt-1">
          <span className="w-7 text-center font-mono text-xs text-slate-500 shrink-0">+</span>
          <input
            type="text"
            value={newQ}
            onChange={(e) => setNewQ(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                addQuestion();
              }
            }}
            placeholder="Add a custom sub-question or angle..."
            className="form-input !py-2 !text-sm"
          />
          <button
            type="button"
            onClick={addQuestion}
            className="px-3 py-2 rounded-lg border border-white/15 bg-white/[0.06] text-xs font-medium text-white hover:bg-white/10 inline-flex items-center gap-1 cursor-pointer"
          >
            <Plus className="size-3.5" />
            Add
          </button>
        </div>
      </div>

      {/* Budget & Concurrency Guardrails */}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 p-3.5 rounded-xl border border-white/10 bg-black/25 mb-5">
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 text-xs text-slate-300">
            <DollarSign className="size-4 text-emerald-400" />
            <span>Hard USD Cap</span>
          </div>
          <div className="flex items-center gap-1.5">
            {[0.4, 0.8, 1.5, 3.5].map((cap) => (
              <button
                key={cap}
                type="button"
                onClick={() => setMaxCost(cap)}
                className={`px-2.5 py-1 rounded-md text-xs font-mono border transition-colors cursor-pointer ${
                  maxCost === cap
                    ? "bg-emerald-500/20 border-emerald-400/50 text-emerald-200"
                    : "bg-white/[0.03] border-white/10 text-slate-400 hover:text-white"
                }`}
              >
                ${cap.toFixed(2)}
              </button>
            ))}
          </div>
        </div>

        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 text-xs text-slate-300">
            <Cpu className="size-4 text-sky-400" />
            <span>Parallel Sub-Agents</span>
          </div>
          <div className="flex items-center gap-1.5">
            {[1, 2, 3, 4].map((n) => (
              <button
                key={n}
                type="button"
                onClick={() => setMaxParallel(n)}
                className={`w-7 h-7 rounded-md text-xs font-mono border transition-colors cursor-pointer ${
                  maxParallel === n
                    ? "bg-sky-500/20 border-sky-400/50 text-sky-200"
                    : "bg-white/[0.03] border-white/10 text-slate-400 hover:text-white"
                }`}
              >
                {n}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* Actions */}
      <div className="flex flex-wrap items-center justify-end gap-3">
        <button
          type="button"
          onClick={onCancel}
          disabled={submitting}
          className="px-4 py-2 rounded-full border border-white/15 bg-white/[0.04] text-xs font-medium text-slate-300 hover:bg-white/10 cursor-pointer"
        >
          Cancel Job
        </button>
        <button
          type="button"
          disabled={submitting}
          onClick={() =>
            onApprove(
              questions.map((q) => q.trim()).filter(Boolean),
              maxCost,
              maxParallel
            )
          }
          className="btn-primary-action !py-2.5 !px-5 !text-sm"
        >
          <Check className="size-4" />
          <span>{submitting ? "Resuming Fleet..." : "Approve Plan & Launch Sub-Agents"}</span>
        </button>
      </div>
    </section>
  );
}
