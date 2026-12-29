import { useEffect, useRef, useState } from "react";
import { ArrowDown, ArrowUpRight } from "lucide-react";
import type { PondTheme } from "./KoiPondCanvas";

interface SakuraDitherPanelProps {
  theme: PondTheme;
  githubUrl: string;
  portfolioUrl: string;
  scrollProgress: number;
  onLaunchConsole: () => void;
}

const BAYER_4X4 = [
  [0 / 16, 8 / 16, 2 / 16, 10 / 16],
  [12 / 16, 4 / 16, 14 / 16, 6 / 16],
  [3 / 16, 11 / 16, 1 / 16, 9 / 16],
  [15 / 16, 7 / 16, 13 / 16, 5 / 16],
];

interface Blossom {
  rx: number;
  ry: number;
  radius: number;
  rot: number;
  phase: number;
}

interface LoosePetal {
  x: number;
  y: number;
  vx: number;
  vy: number;
  rot: number;
  life: number;
}

// Balanced centered sakura cluster inside the ASCII editorial card
const BLOSSOMS: Blossom[] = [
  { rx: 0.56, ry: 0.25, radius: 0.115, rot: 0.25, phase: 0.0 },
  { rx: 0.72, ry: 0.30, radius: 0.125, rot: 1.05, phase: 1.1 },
  { rx: 0.58, ry: 0.44, radius: 0.135, rot: -0.35, phase: 2.0 },
  { rx: 0.76, ry: 0.49, radius: 0.12, rot: 0.75, phase: 2.8 },
  { rx: 0.47, ry: 0.57, radius: 0.125, rot: -0.85, phase: 3.5 },
  { rx: 0.35, ry: 0.62, radius: 0.10, rot: 0.45, phase: 4.2 },
  { rx: 0.65, ry: 0.69, radius: 0.13, rot: 0.15, phase: 5.0 },
  { rx: 0.52, ry: 0.76, radius: 0.105, rot: 1.35, phase: 5.7 },
];

export function SakuraDitherPanel({
  theme,
  githubUrl,
  portfolioUrl,
  scrollProgress,
  onLaunchConsole,
}: SakuraDitherPanelProps) {
  const cardRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const pointerRef = useRef({ x: -999, y: -999, normX: 0, normY: 0, active: false });
  const petalsRef = useRef<LoosePetal[]>([]);
  const [tilt, setTilt] = useState({ rx: 0, ry: 0 });
  const isDark = theme === "dark";

  useEffect(() => {
    const card = cardRef.current;
    const canvas = canvasRef.current;
    if (!card || !canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const offscreen = document.createElement("canvas");
    const octx = offscreen.getContext("2d", { willReadFrequently: true });
    if (!octx) return;

    const pixelSize = 4;
    let width = card.clientWidth;
    let height = card.clientHeight;
    let cols = 1;
    let rows = 1;

    const resize = () => {
      width = Math.max(200, card.clientWidth);
      height = Math.max(200, card.clientHeight);
      canvas.width = width;
      canvas.height = height;
      cols = Math.ceil(width / pixelSize);
      rows = Math.ceil(height / pixelSize);
      offscreen.width = cols;
      offscreen.height = rows;
    };

    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(card);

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
      const ptr = pointerRef.current;
      const pxCol = ptr.x / pixelSize;
      const pyRow = ptr.y / pixelSize;

      octx.clearRect(0, 0, cols, rows);

      // Gentle cursor-reactive branch bend
      const bendX = ptr.active ? ptr.normX * 4.0 : 0;
      const bendY = ptr.active ? ptr.normY * 3.0 : 0;

      // Centered sweeping sakura branch entering from upper-right of the card
      octx.strokeStyle = "rgba(0,0,0,0.92)";
      octx.lineCap = "round";
      octx.lineWidth = Math.max(2.0, minDim * 0.022);
      octx.beginPath();
      octx.moveTo(cols * 0.92, rows * 0.16);
      octx.bezierCurveTo(
        cols * 0.72 + bendX * 0.5,
        rows * 0.30 + bendY * 0.5,
        cols * 0.58 + bendX,
        rows * 0.48 + bendY,
        cols * 0.34 + bendX * 1.2,
        rows * 0.62 + bendY
      );
      octx.stroke();

      octx.lineWidth = Math.max(1.5, minDim * 0.015);
      octx.beginPath();
      octx.moveTo(cols * 0.64 + bendX * 0.6, rows * 0.44 + bendY * 0.6);
      octx.bezierCurveTo(
        cols * 0.66 + bendX,
        rows * 0.58 + bendY,
        cols * 0.61 + bendX,
        rows * 0.68 + bendY,
        cols * 0.52 + bendX * 1.1,
        rows * 0.77 + bendY
      );
      octx.stroke();

      // Mouse-reactive breathing sakura blossoms
      for (const b of BLOSSOMS) {
        let bx = cols * b.rx + Math.sin(t * 0.7 + b.phase) * 1.2 + bendX * 0.7;
        let by = rows * b.ry + Math.cos(t * 0.6 + b.phase) * 0.9 + bendY * 0.7;
        let extraRot = 0;

        if (ptr.active) {
          const dx = bx - pxCol;
          const dy = by - pyRow;
          const dist = Math.hypot(dx, dy);
          if (dist < 42 && dist > 0.5) {
            const push = (1 - dist / 42) * 7.5;
            bx += (dx / dist) * push;
            by += (dy / dist) * push;
            extraRot = ((dx / dist) * 0.25) * (1 - dist / 42);
          }
        }

        drawFlower(
          octx,
          bx,
          by,
          minDim * b.radius,
          b.rot + Math.sin(t * 0.45 + b.phase) * 0.04 + extraRot
        );
      }

      // Interactive cursor-spawned + ambient drifting dithered petals
      const petals = petalsRef.current;
      for (let i = petals.length - 1; i >= 0; i--) {
        const p = petals[i];
        p.x += p.vx;
        p.y += p.vy;
        p.vx *= 0.985;
        p.vy += 0.015;
        p.rot += 0.06;
        p.life -= 0.014;
        if (p.life <= 0) {
          petals.splice(i, 1);
          continue;
        }
        octx.fillStyle = `rgba(0,0,0,${Math.min(0.85, p.life)})`;
        octx.beginPath();
        octx.ellipse(p.x, p.y, 2.3, 1.2, p.rot, 0, Math.PI * 2);
        octx.fill();
      }

      // Ordered 4x4 Bayer dithering -> crisp 1-bit pixel squares
      const imgData = octx.getImageData(0, 0, cols, rows).data;

      ctx.fillStyle = isDark ? "#0d1117" : "#ffffff";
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
      ro.disconnect();
    };
  }, [isDark]);

  const handleCardMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;
    const normX = (x / rect.width - 0.5) * 2;
    const normY = (y / rect.height - 0.5) * 2;

    pointerRef.current = { x, y, normX, normY, active: true };
    setTilt({ rx: -normY * 3.2, ry: normX * 3.8 });

    // Gently shed a dithered petal on movement
    if (Math.random() < 0.18 && petalsRef.current.length < 36) {
      petalsRef.current.push({
        x: x / 4,
        y: y / 4,
        vx: (Math.random() - 0.5) * 0.9,
        vy: 0.25 + Math.random() * 0.45,
        rot: Math.random() * Math.PI,
        life: 0.95,
      });
    }
  };

  const handleCardLeave = () => {
    pointerRef.current.active = false;
    setTilt({ rx: 0, ry: 0 });
  };

  const handleCardClick = (e: React.MouseEvent<HTMLDivElement>) => {
    const target = e.target as HTMLElement | null;
    if (target && target.closest("a, button")) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const cx = (e.clientX - rect.left) / 4;
    const cy = (e.clientY - rect.top) / 4;
    for (let i = 0; i < 10; i++) {
      const ang = (i / 10) * Math.PI * 2 + Math.random() * 0.3;
      const spd = 0.6 + Math.random() * 1.1;
      petalsRef.current.push({
        x: cx,
        y: cy,
        vx: Math.cos(ang) * spd,
        vy: Math.sin(ang) * spd,
        rot: Math.random() * Math.PI,
        life: 1.0,
      });
    }
  };

  const panelOpacity = Math.max(0, 1 - scrollProgress * 1.25);
  const panelTranslateY = -scrollProgress * 56;

  return (
    <section
      aria-label="Vanta Deep Research Agent Overview"
      className={`relative z-20 flex h-screen w-full flex-col items-center justify-center px-4 sm:px-8 pt-16 pb-8 select-none transition-colors duration-300 ${
        isDark ? "bg-[#0a0d12]" : "bg-[#f8f9fa]"
      }`}
      style={{
        opacity: panelOpacity,
        transform: `translate3d(0, ${panelTranslateY}px, 0)`,
        willChange: "transform, opacity",
        pointerEvents: scrollProgress > 0.85 ? "none" : "auto",
      }}
    >
      {/* Centered ASCII-Framed Mouse-Reactive Sakura Card */}
      <div
        ref={cardRef}
        data-ui-surface="true"
        onPointerMove={handleCardMove}
        onPointerLeave={handleCardLeave}
        onClick={handleCardClick}
        className={`relative w-full max-w-[920px] h-[min(74vh,620px)] overflow-hidden border font-mono transition-transform duration-200 ease-out ${
          isDark
            ? "border-white/20 bg-[#0d1117] shadow-[0_30px_80px_rgba(0,0,0,0.65)]"
            : "border-slate-900/20 bg-white shadow-[0_24px_70px_rgba(15,23,42,0.09)]"
        }`}
        style={{
          transform: `perspective(1100px) rotateX(${tilt.rx}deg) rotateY(${tilt.ry}deg)`,
          willChange: "transform",
        }}
      >
        {/* ASCII Corner Brackets */}
        <span
          aria-hidden="true"
          className={`pointer-events-none absolute top-1.5 left-2 z-20 text-xs leading-none ${
            isDark ? "text-slate-500" : "text-slate-400"
          }`}
        >
          ┌──
        </span>
        <span
          aria-hidden="true"
          className={`pointer-events-none absolute top-1.5 right-2 z-20 text-xs leading-none ${
            isDark ? "text-slate-500" : "text-slate-400"
          }`}
        >
          ──┐
        </span>
        <span
          aria-hidden="true"
          className={`pointer-events-none absolute bottom-1.5 left-2 z-20 text-xs leading-none ${
            isDark ? "text-slate-500" : "text-slate-400"
          }`}
        >
          └──
        </span>
        <span
          aria-hidden="true"
          className={`pointer-events-none absolute bottom-1.5 right-2 z-20 text-xs leading-none ${
            isDark ? "text-slate-500" : "text-slate-400"
          }`}
        >
          ──┘
        </span>

        {/* Mouse-Reactive Bayer-Dithered Sakura Canvas inside the Card */}
        <canvas
          ref={canvasRef}
          aria-hidden="true"
          className="absolute inset-0 h-full w-full pointer-events-none"
        />

        {/* Editorial Sentences Balanced Around the Centered Sakura */}
        <div className="relative z-10 h-full w-full font-sans">
          {/* Upper-left anchor */}
          <div className="absolute left-[7%] top-[14%] max-w-[220px]">
            <p
              className={`text-sm sm:text-[15px] font-medium tracking-[-0.01em] ${
                isDark ? "text-slate-100" : "text-slate-900"
              }`}
            >
              vanta · deep research
            </p>
            <div
              className={`mt-2.5 flex items-center gap-4 text-xs ${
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

          {/* Upper-right caption */}
          <div className="absolute right-[7%] top-[10%] max-w-[215px]">
            <p
              className={`text-xs sm:text-[13px] leading-[1.45] ${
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

          {/* Mid-left caption beside blossom cluster */}
          <div className="absolute left-[7%] top-[44%] max-w-[215px]">
            <p
              className={`text-xs sm:text-[13px] leading-[1.45] ${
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

          {/* Bottom-right caption */}
          <div className="absolute right-[7%] bottom-[9%] max-w-[215px]">
            <p
              className={`text-xs sm:text-[13px] leading-[1.45] ${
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

          {/* Bottom-left subtle interaction hint */}
          <div className="absolute left-[7%] bottom-[9%]">
            <span
              className={`font-mono text-[11px] ${
                isDark ? "text-slate-500" : "text-slate-400"
              }`}
            >
              [ move cursor · click petals ]
            </span>
          </div>
        </div>
      </div>

      {/* Clean Launch Arrow Below the ASCII Card */}
      <button
        type="button"
        onClick={onLaunchConsole}
        data-ui-surface="true"
        aria-label="Launch research console"
        className={`group mt-6 inline-flex items-center gap-2.5 text-xs font-mono tracking-wide cursor-pointer transition-opacity hover:opacity-100 ${
          isDark ? "text-slate-300 opacity-85" : "text-slate-700 opacity-85"
        }`}
      >
        <span
          className={`flex size-9 items-center justify-center rounded-full border transition-all duration-200 group-hover:translate-y-1 ${
            isDark
              ? "border-white/25 bg-white/[0.04] text-white group-hover:border-white/60"
              : "border-slate-900/20 bg-white text-slate-900 group-hover:border-slate-900/50"
          }`}
        >
          <ArrowDown className="size-4 animate-gentle-bounce" />
        </span>
        <span>scroll or launch console</span>
      </button>
    </section>
  );
}
