import { useEffect, useRef, useState } from "react";
import {
  ArrowUp,
  ArrowDown,
  Sun,
  Moon,
  KeyRound,
  X,
  Eye,
  EyeOff,
  Copy,
  Check,
  Download,
  Printer,
  RotateCcw,
  ExternalLink,
  Loader2,
  Globe,
} from "lucide-react";
import { marked } from "marked";
import { KoiPondCanvas, PondTheme } from "./KoiPondCanvas";

const GITHUB_URL = "https://github.com/obhisaysavi/Vanta";
const PORTFOLIO_URL =
  (typeof import.meta !== "undefined" && import.meta.env?.VITE_PORTFOLIO_URL) ||
  "https://obhisaysavi.vercel.app";

const isBrowserLocal =
  typeof window !== "undefined" &&
  (window.location.hostname === "localhost" ||
    window.location.hostname === "127.0.0.1" ||
    window.location.hostname === "0.0.0.0");

const CLOUD_BACKEND_URL = "https://vanta-backend-a4il.onrender.com";

const DEFAULT_API_BASE = (
  (typeof import.meta !== "undefined" && import.meta.env?.VITE_API_URL) ||
  (isBrowserLocal ? "http://localhost:8000" : CLOUD_BACKEND_URL)
).replace(/\/$/, "");

const SUGGESTIONS = [
  "Compare solid-state EV batteries",
  "How PostgreSQL MVCC prevents wraparound",
  "State of small modular nuclear reactors",
];

const ASCII_LOGO = [
  "█   █  ███  █   █ █████  ███ ",
  "█   █ █   █ ██  █   █   █   █",
  " █ █  █████ █ █ █   █   █████",
  " █ █  █   █ █  ██   █   █   █",
  "  █   █   █ █   █   █   █   █",
].join("\n");

function getTimeGreetingPrefix(): string {
  const hour = new Date().getHours();
  if (hour >= 5 && hour < 12) return "Morning,";
  if (hour >= 12 && hour < 17) return "Afternoon,";
  if (hour >= 17 && hour < 22) return "Evening,";
  return "Good night,";
}

interface CitationItem {
  url: string;
  title?: string;
  content_hash?: string;
}

interface ReportData {
  summary?: string;
  body_md: string;
  citations: CitationItem[];
}

export function VantaPondApp() {
  const [theme, setTheme] = useState<PondTheme>(() => {
    if (typeof window !== "undefined") {
      const saved = localStorage.getItem("vanta_theme");
      if (saved === "dark" || saved === "light") return saved;
    }
    return "light";
  });

  const [query, setQuery] = useState("");
  const [isTyping, setIsTyping] = useState(false);
  const [scrollProgress, setScrollProgress] = useState(0);
  const [greetingPrefix] = useState(getTimeGreetingPrefix);

  const typingTimerRef = useRef<number | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const chatSectionRef = useRef<HTMLElement | null>(null);

  // Minimal BYOK settings modal
  const [showSettings, setShowSettings] = useState(false);
  const [showKey, setShowKey] = useState(false);
  const [apiKey, setApiKey] = useState(() =>
    typeof window !== "undefined" ? localStorage.getItem("vanta_api_key") || "" : ""
  );
  const [modelName, setModelName] = useState(() =>
    typeof window !== "undefined" ? localStorage.getItem("vanta_model_override") || "" : ""
  );
  const [backendUrl, setBackendUrl] = useState(() =>
    typeof window !== "undefined"
      ? (localStorage.getItem("vanta_backend_url") || DEFAULT_API_BASE).replace(/\/$/, "")
      : DEFAULT_API_BASE
  );

  // Research execution state
  const [loading, setLoading] = useState(false);
  const [jobId, setJobId] = useState<string | null>(null);
  const [stageText, setStageText] = useState("Planning research tracks…");
  const [progress, setProgress] = useState(0);
  const [elapsedSec, setElapsedSec] = useState(0);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [report, setReport] = useState<ReportData | null>(null);
  const [copied, setCopied] = useState(false);

  const pollRef = useRef<number | null>(null);
  const timerRef = useRef<number | null>(null);

  const isDark = theme === "dark";

  useEffect(() => {
    localStorage.setItem("vanta_theme", theme);
  }, [theme]);

  // Smooth GPU-composited scroll progress (0 = top intro panel, 1 = chat pond panel)
  useEffect(() => {
    let ticking = false;
    const updateScroll = () => {
      const vh = Math.max(1, window.innerHeight);
      const p = Math.max(0, Math.min(1, window.scrollY / (vh * 0.85)));
      setScrollProgress(p);
      ticking = false;
    };
    const onScroll = () => {
      if (!ticking) {
        ticking = true;
        requestAnimationFrame(updateScroll);
      }
    };
    updateScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    window.addEventListener("resize", updateScroll, { passive: true });
    return () => {
      window.removeEventListener("scroll", onScroll);
      window.removeEventListener("resize", updateScroll);
    };
  }, []);

  useEffect(() => {
    return () => {
      if (typingTimerRef.current) window.clearTimeout(typingTimerRef.current);
      if (pollRef.current) window.clearInterval(pollRef.current);
      if (timerRef.current) window.clearInterval(timerRef.current);
    };
  }, []);

  const scrollToChat = () => {
    chatSectionRef.current?.scrollIntoView({ behavior: "smooth" });
    setTimeout(() => textareaRef.current?.focus({ preventScroll: true }), 550);
  };

  const handleQueryChange = (val: string) => {
    setQuery(val);
    setErrorMsg(null);
    if (val.trim().length > 0) {
      setIsTyping(true);
      if (typingTimerRef.current) window.clearTimeout(typingTimerRef.current);
      typingTimerRef.current = window.setTimeout(() => {
        setIsTyping(false);
      }, 2200);
    } else {
      setIsTyping(false);
    }
  };

  const saveSettings = () => {
    localStorage.setItem("vanta_api_key", apiKey.trim());
    localStorage.setItem("vanta_model_override", modelName.trim());
    localStorage.setItem("vanta_backend_url", backendUrl.trim().replace(/\/$/, ""));
    setShowSettings(false);
  };

  const stopTimers = () => {
    if (pollRef.current) {
      window.clearInterval(pollRef.current);
      pollRef.current = null;
    }
    if (timerRef.current) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
  };

  const startResearch = async (overrideQuery?: string) => {
    const q = (overrideQuery ?? query).trim();
    if (!q || loading) return;

    if (!apiKey.trim()) {
      setShowSettings(true);
      return;
    }

    setQuery(q);
    setErrorMsg(null);
    setReport(null);
    setLoading(true);
    setProgress(8);
    setElapsedSec(0);
    setStageText("Planning research tracks…");

    timerRef.current = window.setInterval(() => {
      setElapsedSec((s) => s + 1);
    }, 1000);

    const host = backendUrl.trim().replace(/\/$/, "");
    try {
      const res = await fetch(`${host}/v1/research`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${apiKey.trim()}`,
          ...(modelName.trim() ? { "X-Model": modelName.trim() } : {}),
        },
        body: JSON.stringify({
          query: q,
          mode: "research",
          api_key: apiKey.trim(),
          model: modelName.trim() || undefined,
        }),
      });

      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.error || err.detail || `Server returned ${res.status}`);
      }

      const data = await res.json();
      setJobId(data.id);

      let ticks = 0;
      pollRef.current = window.setInterval(async () => {
        ticks += 1;
        try {
          const pollRes = await fetch(`${host}/v1/research/${data.id}`, {
            headers: { Authorization: `Bearer ${apiKey.trim()}` },
          });
          if (!pollRes.ok) return;
          const job = await pollRes.json();

          if (job.status === "running" || job.status === "queued") {
            const pct = Math.min(92, Math.max(12, ticks * 6));
            setProgress(pct);
            if (pct < 28) setStageText("Decomposing question into specialist tracks…");
            else if (pct < 58) setStageText("Parallel specialist agents gathering & verifying sources…");
            else if (pct < 78) setStageText("Checking for evidence gaps and contradictions…");
            else setStageText("Synthesizing report & auditing citations…");
          } else if (job.status === "completed" || job.status === "completed_with_warnings") {
            stopTimers();
            setProgress(100);
            const rObj = typeof job.report === "object" && job.report ? job.report : null;
            setReport({
              summary: rObj?.summary || job.summary || "",
              body_md: rObj?.body_md || rObj?.content_md || job.body_md || "",
              citations: Array.isArray(rObj?.citations) ? rObj.citations : [],
            });
            setLoading(false);
          } else if (job.status === "failed" || job.status === "cancelled") {
            stopTimers();
            setLoading(false);
            setErrorMsg(job.error || "Research stopped before completion.");
          }
        } catch {
          // Keep polling on transient error
        }
      }, 2000);
    } catch (err: any) {
      stopTimers();
      setLoading(false);
      setErrorMsg(err?.message || "Could not connect to Vanta backend.");
    }
  };

  const cancelResearch = async () => {
    stopTimers();
    setLoading(false);
    if (jobId) {
      try {
        await fetch(`${backendUrl.trim().replace(/\/$/, "")}/v1/research/${jobId}`, {
          method: "DELETE",
          headers: { Authorization: `Bearer ${apiKey.trim()}` },
        });
      } catch {
        // ignore
      }
    }
  };

  const resetAll = () => {
    stopTimers();
    setReport(null);
    setJobId(null);
    setLoading(false);
    setErrorMsg(null);
    setQuery("");
    setIsTyping(false);
    scrollToChat();
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Escape") {
      e.preventDefault();
      handleQueryChange("");
      return;
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      startResearch();
    }
  };

  const copyMarkdown = () => {
    if (!report?.body_md) return;
    navigator.clipboard.writeText(`# ${query}\n\n${report.body_md}`);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  };

  const downloadMarkdown = () => {
    if (!report?.body_md) return;
    const sourcesMd = report.citations.length
      ? "\n\n## Sources\n" +
        report.citations.map((c, i) => `- [${i + 1}] [${c.title || c.url}](${c.url})`).join("\n")
      : "";
    const blob = new Blob([`# ${query}\n\n${report.body_md}${sourcesMd}`], {
      type: "text/markdown;charset=utf-8",
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `vanta-research-${Date.now()}.md`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const formatElapsed = (sec: number) =>
    sec < 60 ? `${sec}s` : `${Math.floor(sec / 60)}m ${sec % 60}s`;

  // Smooth scroll-driven transform & opacity values
  const showIntroPanel = !loading && !report;
  const introOpacity = Math.max(0, 1 - scrollProgress * 1.35);
  const introTranslateY = -scrollProgress * 44;
  const chatOpacity = showIntroPanel ? Math.min(1, 0.15 + scrollProgress * 1.1) : 1;
  const chatTranslateY = showIntroPanel ? (1 - scrollProgress) * 34 : 0;

  return (
    <div
      className={`relative min-h-screen w-full transition-colors duration-300 ${
        isDark ? "text-slate-100" : "text-slate-900"
      }`}
    >
      {/* Persistent Canvas 2D ASCII Koi Pond */}
      <KoiPondCanvas theme={theme} isTyping={isTyping} clearCenter={loading || Boolean(report)} />

      {/* Fixed Minimal Top Bar */}
      <header
        data-ui-surface="true"
        className="fixed top-0 left-0 right-0 z-30 mx-auto flex h-16 max-w-5xl items-center justify-between px-6"
      >
        <button
          type="button"
          onClick={() => window.scrollTo({ top: 0, behavior: "smooth" })}
          className={`font-pixel text-sm tracking-wider cursor-pointer transition-opacity hover:opacity-75 ${
            isDark ? "text-white" : "text-slate-900"
          }`}
        >
          VANTA
        </button>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setShowSettings(true)}
            aria-label="API Key Settings"
            className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-medium backdrop-blur-md transition-colors cursor-pointer ${
              isDark
                ? "border-white/15 bg-slate-900/75 text-slate-200 hover:bg-slate-800/85"
                : "border-slate-900/10 bg-white/85 text-slate-700 hover:bg-white"
            }`}
          >
            <KeyRound className="size-3.5" />
            <span>{apiKey ? "Key Ready" : "API Key"}</span>
            <span
              className={`size-1.5 rounded-full ${apiKey ? "bg-emerald-500" : "bg-amber-500"}`}
            />
          </button>

          <button
            type="button"
            onClick={() => setTheme(isDark ? "light" : "dark")}
            aria-label={isDark ? "Switch to light mode" : "Switch to dark mode"}
            className={`flex size-8 items-center justify-center rounded-full border backdrop-blur-md transition-colors cursor-pointer ${
              isDark
                ? "border-white/15 bg-slate-900/75 text-slate-200 hover:bg-slate-800/85"
                : "border-slate-900/10 bg-white/85 text-slate-700 hover:bg-white"
            }`}
          >
            {isDark ? <Sun className="size-4" /> : <Moon className="size-4" />}
          </button>
        </div>
      </header>

      {/* ================================================================ */}
      {/* PANEL 1: ASCII / Pixelated Intro Hero (What Vanta Does + Links)  */}
      {/* ================================================================ */}
      {showIntroPanel && (
        <section
          aria-label="About Vanta Deep Research Agent"
          className="relative z-10 mx-auto flex min-h-screen w-full max-w-4xl flex-col items-center justify-center px-5 pt-16 pb-10"
          style={{
            opacity: introOpacity,
            transform: `translate3d(0, ${introTranslateY}px, 0)`,
            willChange: "transform, opacity",
          }}
        >
          <div
            data-ui-surface="true"
            className={`w-full max-w-[700px] rounded-2xl border p-6 sm:p-9 backdrop-blur-md ${
              isDark
                ? "border-white/12 bg-slate-950/76 shadow-[0_24px_65px_rgba(0,0,0,0.6)]"
                : "border-slate-900/10 bg-white/84 shadow-[0_20px_55px_rgba(15,23,42,0.08)]"
            }`}
          >
            {/* Pixelated Eyebrow */}
            <div className="flex items-center justify-between gap-2 mb-5">
              <span
                className={`font-pixel text-[10px] tracking-[0.2em] uppercase ${
                  isDark ? "text-orange-300" : "text-orange-700"
                }`}
              >
                [ DEEP RESEARCH AGENT ]
              </span>
              <span
                className={`font-mono text-[11px] ${
                  isDark ? "text-slate-400" : "text-slate-500"
                }`}
              >
                BYOK · MULTI-AGENT
              </span>
            </div>

            {/* ASCII Block Wordmark */}
            <pre
              aria-label="VANTA"
              className={`overflow-x-auto font-mono text-[10px] sm:text-xs leading-[1.15] tracking-tight select-none mb-5 ${
                isDark ? "text-slate-100" : "text-slate-900"
              }`}
            >
              {ASCII_LOGO}
            </pre>

            <p
              className={`text-base sm:text-lg leading-relaxed ${
                isDark ? "text-slate-200" : "text-slate-700"
              }`}
            >
              An autonomous deep research agent that plans your investigation, spawns parallel
              specialist sub-agents in isolated contexts, detects evidence gaps, and audits every
              citation against verified sources.
            </p>

            {/* 3 Pixel-Grid Pillars */}
            <div className="mt-6 grid grid-cols-1 sm:grid-cols-3 gap-2.5">
              {[
                { num: "01", title: "PLAN", desc: "Decomposes into tracks & hypotheses" },
                { num: "02", title: "FLEET", desc: "5 isolated specialist sub-agents" },
                { num: "03", title: "AUDIT", desc: "SHA-256 hashed citations & brief" },
              ].map((item) => (
                <div
                  key={item.num}
                  className={`rounded-xl border p-3.5 ${
                    isDark
                      ? "border-white/10 bg-white/[0.03]"
                      : "border-slate-900/10 bg-slate-50/75"
                  }`}
                >
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-[11px] text-orange-500">[{item.num}]</span>
                    <span className="font-pixel text-xs">{item.title}</span>
                  </div>
                  <p
                    className={`mt-1.5 text-xs leading-snug ${
                      isDark ? "text-slate-400" : "text-slate-600"
                    }`}
                  >
                    {item.desc}
                  </p>
                </div>
              ))}
            </div>

            {/* Links Row: GitHub + Portfolio + Enter Chat */}
            <div
              className={`mt-6 flex flex-wrap items-center justify-between gap-3 border-t pt-5 ${
                isDark ? "border-white/10" : "border-slate-900/10"
              }`}
            >
              <div className="flex flex-wrap items-center gap-2.5">
                <a
                  href={GITHUB_URL}
                  target="_blank"
                  rel="noopener noreferrer"
                  className={`inline-flex items-center gap-1.5 rounded-full border px-3.5 py-1.5 text-xs font-medium transition-colors ${
                    isDark
                      ? "border-white/15 bg-white/[0.04] text-slate-200 hover:bg-white/10"
                      : "border-slate-900/15 bg-white text-slate-800 hover:bg-slate-100"
                  }`}
                >
                  <svg viewBox="0 0 24 24" className="size-3.5 fill-current" aria-hidden="true">
                    <path d="M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12" />
                  </svg>
                  <span>GitHub</span>
                </a>
                <a
                  href={PORTFOLIO_URL}
                  target="_blank"
                  rel="noopener noreferrer"
                  className={`inline-flex items-center gap-1.5 rounded-full border px-3.5 py-1.5 text-xs font-medium transition-colors ${
                    isDark
                      ? "border-white/15 bg-white/[0.04] text-slate-200 hover:bg-white/10"
                      : "border-slate-900/15 bg-white text-slate-800 hover:bg-slate-100"
                  }`}
                >
                  <Globe className="size-3.5" />
                  <span>Portfolio</span>
                </a>
              </div>

              <button
                type="button"
                onClick={scrollToChat}
                className={`inline-flex items-center gap-1.5 rounded-full px-4 py-1.5 text-xs font-medium transition-all cursor-pointer ${
                  isDark
                    ? "bg-white text-slate-950 hover:bg-slate-200"
                    : "bg-slate-900 text-white hover:bg-slate-800"
                }`}
              >
                <span>Enter the Pond</span>
                <ArrowDown className="size-3.5" />
              </button>
            </div>
          </div>

          {/* Subtle Scroll Indicator */}
          <button
            type="button"
            onClick={scrollToChat}
            data-ui-surface="true"
            className={`mt-8 inline-flex items-center gap-2 font-mono text-xs cursor-pointer transition-opacity hover:opacity-100 ${
              isDark ? "text-slate-400 opacity-80" : "text-slate-500 opacity-80"
            }`}
          >
            <ArrowDown className="size-3.5 animate-gentle-bounce" />
            <span>scroll to start researching</span>
          </button>
        </section>
      )}

      {/* ================================================================ */}
      {/* PANEL 2: Chat / Deep Research Pond UI (Revealed on Scroll)       */}
      {/* ================================================================ */}
      <main
        ref={chatSectionRef}
        className="relative z-10 mx-auto flex min-h-screen w-full max-w-4xl flex-col items-center justify-center px-5 pt-20 pb-16"
        style={{
          opacity: chatOpacity,
          transform: `translate3d(0, ${chatTranslateY}px, 0)`,
          willChange: "transform, opacity",
        }}
      >
        {/* IDLE CHAT UI — Time Greeting + Glowing Researcher + Clean Input */}
        {!loading && !report && (
          <div className="w-full max-w-[660px] flex flex-col items-center">
            <h1 className="font-editorial text-5xl sm:text-6xl md:text-[64px] font-normal tracking-tight leading-[1.08] text-center select-none">
              <span className={isDark ? "text-white" : "text-slate-900"}>
                {greetingPrefix}{" "}
              </span>
              <span className={isDark ? "researcher-glow-dark" : "researcher-glow-light"}>
                Researcher
              </span>
            </h1>

            <h2
              className={`mt-2 text-lg sm:text-xl font-semibold tracking-tight text-center ${
                isDark ? "text-slate-100" : "text-slate-800"
              }`}
            >
              What would you like to know?
            </h2>

            <p
              className={`mt-1 mb-7 text-xs sm:text-sm text-center ${
                isDark ? "text-slate-400" : "text-slate-500"
              }`}
            >
              Use one of the common prompts below or enter your own to begin
            </p>

            {/* Clean Frosted Input Box */}
            <div
              data-ui-surface="true"
              className={`w-full rounded-2xl border p-4 sm:p-5 backdrop-blur-md transition-all ${
                isDark
                  ? "border-white/12 bg-slate-950/78 shadow-[0_18px_50px_rgba(0,0,0,0.55)] focus-within:border-white/25"
                  : "border-slate-900/10 bg-white/86 shadow-[0_16px_45px_rgba(15,23,42,0.08)] focus-within:border-slate-900/20"
              }`}
            >
              <textarea
                ref={textareaRef}
                value={query}
                onChange={(e) => handleQueryChange(e.target.value)}
                onKeyDown={handleKeyDown}
                rows={2}
                maxLength={2000}
                placeholder="Ask whatever you want…"
                aria-label="Research question"
                className={`w-full resize-none bg-transparent text-base sm:text-[17px] leading-relaxed outline-none ${
                  isDark
                    ? "text-slate-100 placeholder:text-slate-500"
                    : "text-slate-900 placeholder:text-slate-400"
                }`}
              />

              <div className="mt-3 flex items-center justify-between pt-1">
                <span
                  className={`font-mono text-xs select-none ${
                    isDark ? "text-slate-500" : "text-slate-400"
                  }`}
                >
                  esc clear · ↵ ask
                </span>

                <button
                  type="button"
                  onClick={() => startResearch()}
                  disabled={!query.trim()}
                  aria-label="Start deep research"
                  className={`flex size-9 items-center justify-center rounded-full transition-all cursor-pointer disabled:opacity-35 disabled:cursor-not-allowed ${
                    isDark
                      ? "bg-white text-slate-950 hover:bg-slate-200"
                      : "bg-slate-900 text-white hover:bg-slate-800"
                  }`}
                >
                  <ArrowUp className="size-4" />
                </button>
              </div>
            </div>

            {errorMsg && (
              <p
                data-ui-surface="true"
                className={`mt-3 rounded-xl border px-3.5 py-2 text-xs ${
                  isDark
                    ? "border-rose-500/30 bg-rose-950/70 text-rose-200"
                    : "border-rose-200 bg-rose-50/90 text-rose-700"
                }`}
              >
                {errorMsg}
              </p>
            )}

            {/* 3 Quiet Suggestion Pills */}
            <div
              data-ui-surface="true"
              className="mt-5 flex flex-wrap items-center justify-center gap-2.5"
            >
              {SUGGESTIONS.map((s) => (
                <button
                  key={s}
                  type="button"
                  onClick={() => {
                    handleQueryChange(s);
                    textareaRef.current?.focus();
                  }}
                  className={`rounded-full border px-4 py-2 text-xs sm:text-[13px] backdrop-blur-md transition-colors cursor-pointer ${
                    isDark
                      ? "border-white/10 bg-slate-900/65 text-slate-300 hover:border-white/25 hover:text-white"
                      : "border-slate-900/10 bg-white/80 text-slate-600 hover:border-slate-900/20 hover:text-slate-900"
                  }`}
                >
                  {s}
                </button>
              ))}
            </div>
          </div>
        )}

        {/* ACTIVE RESEARCH PROGRESS CARD */}
        {loading && (
          <div
            data-ui-surface="true"
            className={`w-full max-w-2xl rounded-2xl border p-6 sm:p-8 backdrop-blur-md ${
              isDark
                ? "border-white/12 bg-slate-950/82 shadow-[0_20px_60px_rgba(0,0,0,0.55)]"
                : "border-slate-900/10 bg-white/90 shadow-[0_18px_50px_rgba(15,23,42,0.08)]"
            }`}
          >
            <div className="flex items-start justify-between gap-4">
              <div>
                <p
                  className={`font-mono text-[11px] uppercase tracking-widest ${
                    isDark ? "text-slate-400" : "text-slate-500"
                  }`}
                >
                  Deep Research · {formatElapsed(elapsedSec)}
                </p>
                <h2 className="mt-1.5 text-xl sm:text-2xl font-medium tracking-tight">
                  {query}
                </h2>
              </div>
              <button
                type="button"
                onClick={cancelResearch}
                className={`rounded-full border px-3 py-1 text-xs font-medium cursor-pointer transition-colors ${
                  isDark
                    ? "border-white/15 text-slate-300 hover:bg-white/10"
                    : "border-slate-900/15 text-slate-600 hover:bg-slate-100"
                }`}
              >
                Stop
              </button>
            </div>

            <div className="mt-6 flex items-center gap-2.5 text-sm">
              <Loader2 className="size-4 animate-spin text-orange-500 shrink-0" />
              <span className={isDark ? "text-slate-300" : "text-slate-700"}>{stageText}</span>
            </div>

            <div
              className={`mt-4 h-1.5 w-full overflow-hidden rounded-full ${
                isDark ? "bg-white/10" : "bg-slate-200"
              }`}
            >
              <div
                className="h-full rounded-full bg-orange-500 transition-all duration-500"
                style={{ width: `${progress}%` }}
              />
            </div>
          </div>
        )}

        {/* FINAL REPORT DOSSIER */}
        {report && (
          <article
            data-ui-surface="true"
            className={`my-6 w-full rounded-2xl border p-6 sm:p-10 backdrop-blur-md ${
              isDark
                ? "border-white/12 bg-slate-950/88 shadow-[0_24px_70px_rgba(0,0,0,0.6)]"
                : "border-slate-900/10 bg-white/94 shadow-[0_20px_60px_rgba(15,23,42,0.08)]"
            }`}
          >
            <div
              className={`flex flex-wrap items-start justify-between gap-4 border-b pb-5 ${
                isDark ? "border-white/10" : "border-slate-200"
              }`}
            >
              <div className="max-w-2xl">
                <p
                  className={`font-mono text-[11px] uppercase tracking-widest ${
                    isDark ? "text-slate-400" : "text-slate-500"
                  }`}
                >
                  Vanta Research Dossier · {report.citations.length} Verified Sources
                </p>
                <h2 className="mt-1.5 text-2xl sm:text-3xl font-medium tracking-tight">
                  {query}
                </h2>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={copyMarkdown}
                  className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-medium cursor-pointer ${
                    isDark
                      ? "border-white/15 hover:bg-white/10"
                      : "border-slate-900/15 hover:bg-slate-100"
                  }`}
                >
                  {copied ? (
                    <Check className="size-3.5 text-emerald-500" />
                  ) : (
                    <Copy className="size-3.5" />
                  )}
                  {copied ? "Copied" : "Copy"}
                </button>
                <button
                  type="button"
                  onClick={downloadMarkdown}
                  className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-medium cursor-pointer ${
                    isDark
                      ? "border-white/15 hover:bg-white/10"
                      : "border-slate-900/15 hover:bg-slate-100"
                  }`}
                >
                  <Download className="size-3.5" />
                  .md
                </button>
                <button
                  type="button"
                  onClick={() => window.print()}
                  className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-xs font-medium cursor-pointer ${
                    isDark
                      ? "border-white/15 hover:bg-white/10"
                      : "border-slate-900/15 hover:bg-slate-100"
                  }`}
                >
                  <Printer className="size-3.5" />
                  PDF
                </button>
                <button
                  type="button"
                  onClick={resetAll}
                  className={`inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-xs font-medium cursor-pointer ${
                    isDark
                      ? "bg-white text-slate-950 hover:bg-slate-200"
                      : "bg-slate-900 text-white hover:bg-slate-800"
                  }`}
                >
                  <RotateCcw className="size-3.5" />
                  New
                </button>
              </div>
            </div>

            <div
              className={`mt-6 space-y-4 text-sm sm:text-[15px] leading-relaxed [&_h1]:text-xl [&_h1]:font-semibold [&_h2]:text-lg [&_h2]:font-semibold [&_h2]:mt-6 [&_h3]:font-semibold [&_h3]:mt-4 [&_ul]:list-disc [&_ul]:pl-5 [&_ol]:list-decimal [&_ol]:pl-5 [&_a]:underline ${
                isDark
                  ? "text-slate-200 [&_a]:text-orange-300"
                  : "text-slate-800 [&_a]:text-orange-700"
              }`}
              dangerouslySetInnerHTML={{
                __html: (marked.parse(report.body_md || "") as string) || "",
              }}
            />

            {report.citations.length > 0 && (
              <div
                className={`mt-8 border-t pt-5 ${
                  isDark ? "border-white/10" : "border-slate-200"
                }`}
              >
                <h3 className="text-xs font-mono uppercase tracking-widest opacity-70 mb-3">
                  Sources ({report.citations.length})
                </h3>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                  {report.citations.map((c, idx) => (
                    <a
                      key={`${c.url}-${idx}`}
                      href={c.url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className={`flex items-start justify-between gap-2 rounded-xl border p-3 text-xs transition-colors ${
                        isDark
                          ? "border-white/10 bg-white/[0.02] hover:border-white/25"
                          : "border-slate-200 bg-slate-50/70 hover:border-slate-300"
                      }`}
                    >
                      <div className="min-w-0">
                        <div className="font-medium line-clamp-1">
                          [{idx + 1}] {c.title || c.url}
                        </div>
                        <div className="mt-0.5 truncate font-mono text-[11px] opacity-60">
                          {c.url}
                        </div>
                      </div>
                      <ExternalLink className="size-3.5 shrink-0 opacity-60 mt-0.5" />
                    </a>
                  ))}
                </div>
              </div>
            )}
          </article>
        )}
      </main>

      {/* Minimal API Key Modal */}
      {showSettings && (
        <div
          data-ui-surface="true"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4 backdrop-blur-sm"
          onClick={() => setShowSettings(false)}
        >
          <div
            className={`w-full max-w-md rounded-2xl border p-6 shadow-2xl ${
              isDark
                ? "border-white/12 bg-slate-950 text-slate-100"
                : "border-slate-200 bg-white text-slate-900"
            }`}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between mb-4">
              <h3 className="text-base font-semibold">API Key</h3>
              <button
                type="button"
                onClick={() => setShowSettings(false)}
                aria-label="Close"
                className="p-1 rounded-lg opacity-60 hover:opacity-100 cursor-pointer"
              >
                <X className="size-4" />
              </button>
            </div>

            <div className="space-y-4">
              <div>
                <label className="block text-xs font-medium opacity-75 mb-1.5">
                  LLM Provider Key (OpenAI, Anthropic, OpenRouter, Gemini, Groq, Ollama)
                </label>
                <div className="relative">
                  <input
                    type={showKey ? "text" : "password"}
                    value={apiKey}
                    onChange={(e) => setApiKey(e.target.value)}
                    placeholder="sk-... / sk-or-... / sk-ant-..."
                    className={`w-full rounded-xl border px-3.5 py-2.5 pr-10 text-sm outline-none ${
                      isDark
                        ? "border-white/15 bg-slate-900 text-white focus:border-white/35"
                        : "border-slate-300 bg-slate-50 text-slate-900 focus:border-slate-500"
                    }`}
                  />
                  <button
                    type="button"
                    onClick={() => setShowKey(!showKey)}
                    aria-label={showKey ? "Hide key" : "Show key"}
                    className="absolute right-3 top-1/2 -translate-y-1/2 opacity-60 hover:opacity-100 cursor-pointer"
                  >
                    {showKey ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
                  </button>
                </div>
              </div>

              <div>
                <label className="block text-xs font-medium opacity-75 mb-1.5">
                  Model (optional — auto-detected if blank)
                </label>
                <input
                  type="text"
                  value={modelName}
                  onChange={(e) => setModelName(e.target.value)}
                  placeholder="e.g. gpt-4o, claude-3-5-sonnet-latest, openrouter/free"
                  className={`w-full rounded-xl border px-3.5 py-2.5 text-sm outline-none ${
                    isDark
                      ? "border-white/15 bg-slate-900 text-white focus:border-white/35"
                      : "border-slate-300 bg-slate-50 text-slate-900 focus:border-slate-500"
                  }`}
                />
              </div>

              <div>
                <label className="block text-xs font-medium opacity-75 mb-1.5">
                  Backend URL
                </label>
                <input
                  type="text"
                  value={backendUrl}
                  onChange={(e) => setBackendUrl(e.target.value)}
                  placeholder="http://localhost:8000"
                  className={`w-full rounded-xl border px-3.5 py-2.5 text-sm font-mono outline-none ${
                    isDark
                      ? "border-white/15 bg-slate-900 text-white focus:border-white/35"
                      : "border-slate-300 bg-slate-50 text-slate-900 focus:border-slate-500"
                  }`}
                />
              </div>
            </div>

            <div className="mt-6 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setShowSettings(false)}
                className="rounded-full px-4 py-2 text-xs font-medium opacity-70 hover:opacity-100 cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={saveSettings}
                className={`rounded-full px-5 py-2 text-xs font-medium cursor-pointer ${
                  isDark
                    ? "bg-white text-slate-950 hover:bg-slate-200"
                    : "bg-slate-900 text-white hover:bg-slate-800"
                }`}
              >
                Save
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
