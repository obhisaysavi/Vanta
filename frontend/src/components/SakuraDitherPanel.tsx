import { useEffect, useRef } from "react";
import { ArrowDown, ArrowUpRight } from "lucide-react";
import type { PondTheme } from "./KoiPondCanvas";

interface SakuraDitherPanelProps {
  theme: PondTheme;
  githubUrl: string;
  portfolioUrl: string;
  scrollProgress: number;
  onLaunchConsole: () => void;
}

// 4x4 Ordered Bayer dithering threshold matrix (0..15 normalized to 0..1)
const BAYER_4X4 = [
  [0 / 16, 8 / 16, 2 / 16, 10 / 16],
  [12 / 16, 4 / 16, 14 / 16, 6 / 16],
  [3 / 16, 11 / 16, 1 / 16, 9 / 16],
  [15 / 16, 7 / 16, 13 / 16, 5 / 16],
];

interface Blossom {
  rx: number; // relative x (0..1)
  ry: number; // relative y (0..1)
  radius: number; // relative to min(w,h)
  rot: number;
  phase: number;
}

const BLOSSOMS: Blossom[] = [
  { rx: 0.80, ry: 0.24, radius: 0.105, rot: 0.3, phase: 0.0 },
  { rx: 0.93, ry: 0.32, radius: 0.115, rot: 1.1, phase: 1.1 },
  { rx: 0.83, ry: 0.42, radius: 0.125, rot: -0.4, phase: 2.0 },
  { rx: 0.96, ry: 0.49, radius: 0.11, rot: 0.8, phase: 2.8 },
  { rx: 0.78, ry: 0.56, radius: 0.12, rot: -0.9, phase: 3.5 },
  { rx: 0.63, ry: 0.61, radius: 0.095, rot: 0.5, phase: 4.2 },
  { rx: 0.89, ry: 0.69, radius: 0.125, rot: 0.15, phase: 5.0 },
  { rx: 0.79, ry: 0.75, radius: 0.10, rot: 1.4, phase: 5.7 },
];

export function SakuraDitherPanel({
  theme,
  githubUrl,
  portfolioUrl,
  scrollProgress,
  onLaunchConsole,
}: SakuraDitherPanelProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const isDark = theme === "dark";

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    // Offscreen low-res buffer for smooth shading before 4x4 Bayer dithering
    const offscreen = document.createElement("canvas");
    const octx = offscreen.getContext("2d", { willReadFrequently: true });
    if (!octx) return;

    const pixelSize = 4; // Crisp 4px halftone squares matching the reference
    let width = window.innerWidth;
    let height = window.innerHeight;
    let cols = 0;
    let rows = 0;

    const resize = () => {
      width = window.innerWidth;
      height = window.innerHeight;
      canvas.width = width;
      canvas.height = height;
      cols = Math.ceil(width / pixelSize);
      rows = Math.ceil(height / pixelSize);
      offscreen.width = cols;
      offscreen.height = rows;
    };

    resize();
    window.addEventListener("resize", resize);

    let rafId = 0;
    const startTime = performance.now();

    const drawFlower = (
      c: CanvasRenderingContext2D,
      cx: number,
      cy: number,
      r: number,
      rot: number
    ) => {
      c.save();
      c.translate(cx, cy);
      c.rotate(rot);

      // 5 soft sakura petals with gentle notch & radial ink gradient
      for (let i = 0; i < 5; i++) {
        c.save();
        c.rotate((i * Math.PI * 2) / 5);
        const grad = c.createRadialGradient(0, -r * 0.25, r * 0.05, 0, -r * 0.55, r * 0.72);
        grad.addColorStop(0, "rgba(0,0,0,0.88)");
        grad.addColorStop(0.55, "rgba(0,0,0,0.46)");
        grad.addColorStop(1, "rgba(0,0,0,0.08)");
        c.fillStyle = grad;
        c.beginPath();
        c.moveTo(0, 0);
        c.bezierCurveTo(-r * 0.42, -r * 0.25, -r * 0.48, -r * 0.85, -r * 0.1, -r * 0.98);
        c.lineTo(0, -r * 0.86);
        c.lineTo(r * 0.1, -r * 0.98);
        c.bezierCurveTo(r * 0.48, -r * 0.85, r * 0.42, -r * 0.25, 0, 0);
        c.closePath();
        c.fill();
        c.restore();
      }

      // Dark stamen center
      const centerGrad = c.createRadialGradient(0, 0, 0, 0, 0, r * 0.26);
      centerGrad.addColorStop(0, "rgba(0,0,0,0.96)");
      centerGrad.addColorStop(1, "rgba(0,0,0,0)");
      c.fillStyle = centerGrad;
      c.beginPath();
      c.arc(0, 0, r * 0.26, 0, Math.PI * 2);
      c.fill();

      c.restore();
    };

    const render = (now: number) => {
      const t = (now - startTime) * 0.001;
      const minDim = Math.min(cols, rows);

      // 1. Paint smooth grayscale sakura branch & blooms onto low-res offscreen buffer
      octx.clearRect(0, 0, cols, rows);

      // Organic sweeping branch from right edge
      octx.strokeStyle = "rgba(0,0,0,0.92)";
      octx.lineCap = "round";
      octx.lineWidth = Math.max(2.2, minDim * 0.022);
      octx.beginPath();
      octx.moveTo(cols * 1.02, rows * 0.18);
      octx.bezierCurveTo(cols * 0.90, rows * 0.30, cols * 0.86, rows * 0.48, cols * 0.64, rows * 0.61);
      octx.stroke();

      octx.lineWidth = Math.max(1.6, minDim * 0.015);
      octx.beginPath();
      octx.moveTo(cols * 0.88, rows * 0.44);
      octx.bezierCurveTo(cols * 0.89, rows * 0.58, cols * 0.86, rows * 0.68, cols * 0.78, rows * 0.77);
      octx.stroke();

      // Draw breathing sakura blossoms
      for (const b of BLOSSOMS) {
        const swayX = Math.sin(t * 0.65 + b.phase) * 1.2;
        const swayY = Math.cos(t * 0.55 + b.phase) * 0.9;
        drawFlower(
          octx,
          cols * b.rx + swayX,
          rows * b.ry + swayY,
          minDim * b.radius,
          b.rot + Math.sin(t * 0.4 + b.phase) * 0.04
        );
      }

      // 3 subtle drifting loose petals
      for (let p = 0; p < 3; p++) {
        const cycle = (t * 0.045 + p * 0.33) % 1;
        const px = cols * (0.78 - cycle * 0.32) + Math.sin(t * 1.1 + p * 2.1) * 5;
        const py = rows * (0.25 + cycle * 0.55);
        octx.fillStyle = "rgba(0,0,0,0.42)";
        octx.beginPath();
        octx.ellipse(px, py, 2.2, 1.2, t + p, 0, Math.PI * 2);
        octx.fill();
      }

      // 2. Ordered 4x4 Bayer dithering -> crisp 1-bit pixel squares on main canvas
      const imgData = octx.getImageData(0, 0, cols, rows).data;

      ctx.fillStyle = isDark ? "#0a0d12" : "#ffffff";
      ctx.fillRect(0, 0, width, height);
      ctx.fillStyle = isDark ? "#e2e8f0" : "#0b0f17";

      for (let y = 0; y < rows; y++) {
        const by = y & 3;
        const rowOffset = y * cols;
        for (let x = 0; x < cols; x++) {
          const alpha = imgData[(rowOffset + x) * 4 + 3] / 255;
          if (alpha > 0.04 && alpha > BAYER_4X4[by][x & 3]) {
            ctx.fillRect(x * pixelSize, y * pixelSize, pixelSize - 1, pixelSize - 1);
          }
        }
      }

      rafId = requestAnimationFrame(render);
    };

    rafId = requestAnimationFrame(render);
    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener("resize", resize);
    };
  }, [isDark]);

  // Smooth curtain-lift & dissolve scroll transition
  const panelOpacity = Math.max(0, 1 - scrollProgress * 1.25);
  const panelTranslateY = -scrollProgress * 64;
  const panelScale = 1 - scrollProgress * 0.03;

  return (
    <section
      aria-label="Vanta Deep Research Agent Overview"
      className="relative z-20 h-screen w-full overflow-hidden select-none"
      style={{
        opacity: panelOpacity,
        transform: `translate3d(0, ${panelTranslateY}px, 0) scale(${panelScale})`,
        willChange: "transform, opacity",
        pointerEvents: scrollProgress > 0.85 ? "none" : "auto",
      }}
    >
      {/* Full-viewport Bayer-dithered Sakura Canvas */}
      <canvas
        ref={canvasRef}
        aria-hidden="true"
        className="absolute inset-0 h-full w-full pointer-events-none"
      />

      {/* Asymmetric Editorial Typography (Exact Swiss Minimalist Composition) */}
      <div className="relative z-10 h-full w-full">
        {/* Upper-left anchor (mirrors "japan aura") */}
        <div
          data-ui-surface="true"
          className="absolute left-[10%] sm:left-[15%] top-[20%] max-w-[240px]"
        >
          <p
            className={`text-sm sm:text-[15px] font-medium tracking-[-0.01em] ${
              isDark ? "text-slate-100" : "text-slate-900"
            }`}
          >
            vanta · deep research
          </p>
          <div
            className={`mt-3 flex items-center gap-4 text-xs ${
              isDark ? "text-slate-400" : "text-slate-600"
            }`}
          >
            <a
              href={githubUrl}
              target="_blank"
              rel="noopener noreferrer"
              className={`inline-flex items-center gap-0.5 underline underline-offset-4 transition-colors ${
                isDark
                  ? "decoration-white/25 hover:text-white"
                  : "decoration-slate-900/25 hover:text-slate-950"
              }`}
            >
              <span>github</span>
              <ArrowUpRight className="size-3" />
            </a>
            <a
              href={portfolioUrl}
              target="_blank"
              rel="noopener noreferrer"
              className={`inline-flex items-center gap-0.5 underline underline-offset-4 transition-colors ${
                isDark
                  ? "decoration-white/25 hover:text-white"
                  : "decoration-slate-900/25 hover:text-slate-950"
              }`}
            >
              <span>portfolio</span>
              <ArrowUpRight className="size-3" />
            </a>
          </div>
        </div>

        {/* Upper-right caption (mirrors top-right sakura text) */}
        <div className="absolute right-[8%] sm:right-[14%] top-[10%] max-w-[220px] text-left">
          <p
            className={`text-xs sm:text-[13.5px] leading-[1.45] ${
              isDark ? "text-slate-200" : "text-slate-800"
            }`}
          >
            decomposes complex questions
            <br />
            into structured tracks and
            <br />
            competing hypotheses
          </p>
        </div>

        {/* Mid-center-left caption (mirrors middle vanilla-like smell caption) */}
        <div className="absolute left-[10%] sm:left-[38%] top-[44%] max-w-[235px]">
          <p
            className={`text-xs sm:text-[13.5px] leading-[1.45] ${
              isDark ? "text-slate-200" : "text-slate-800"
            }`}
          >
            five isolated specialist agents
            <br />
            search, verify, and challenge
            <br />
            evidence in parallel
          </p>
        </div>

        {/* Bottom-right caption (mirrors Prunus subgenus Cerasus caption) */}
        <div className="absolute right-[8%] sm:right-[14%] bottom-[10%] max-w-[225px]">
          <p
            className={`text-xs sm:text-[13.5px] leading-[1.45] ${
              isDark ? "text-slate-200" : "text-slate-800"
            }`}
          >
            every claim is audited against
            <br />
            sha-256 hashed source excerpts
            <br />
            before final synthesis
          </p>
        </div>

        {/* Bottom-left clean arrow button to launch directly to the console */}
        <button
          type="button"
          onClick={onLaunchConsole}
          data-ui-surface="true"
          aria-label="Launch research console"
          className={`group absolute left-[10%] sm:left-[15%] bottom-[10%] inline-flex items-center gap-3 text-xs font-mono tracking-wide cursor-pointer transition-opacity hover:opacity-100 ${
            isDark ? "text-slate-300 opacity-85" : "text-slate-700 opacity-85"
          }`}
        >
          <span
            className={`flex size-10 items-center justify-center rounded-full border transition-all duration-200 group-hover:translate-y-1 ${
              isDark
                ? "border-white/25 bg-white/[0.04] text-white group-hover:border-white/60"
                : "border-slate-900/20 bg-slate-900/[0.03] text-slate-900 group-hover:border-slate-900/50"
            }`}
          >
            <ArrowDown className="size-4 animate-gentle-bounce" />
          </span>
          <span>scroll or launch console</span>
        </button>
      </div>
    </section>
  );
}
