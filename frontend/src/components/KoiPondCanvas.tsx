import { useEffect, useRef } from "react";

export type PondTheme = "light" | "dark";

export interface KoiPondCanvasProps {
  theme: PondTheme;
  /** True while user is actively typing (koi gracefully swim to the edges) */
  isTyping: boolean;
  /** True while research is running or report is open (keeps center calm) */
  clearCenter?: boolean;
}

type KoiVariety = "kohaku" | "ogon" | "sanke" | "showa" | "tancho";

interface SpinePoint {
  x: number;
  y: number;
}

interface KoiFish {
  variety: KoiVariety;
  x: number;
  y: number;
  vx: number;
  vy: number;
  angle: number;
  baseSpeed: number;
  boost: number;
  turnNoise: number;
  phase: number;
  length: number;
  width: number;
  spine: SpinePoint[];
  seed: number;
}

interface WaterRipple {
  x: number;
  y: number;
  radius: number;
  maxRadius: number;
  alpha: number;
}

const ASCII_RAMP = " .,:;+*xX%#Z@";

const VARIETIES: KoiVariety[] = ["kohaku", "ogon", "sanke", "showa", "tancho"];

function hash2d(a: number, b: number, seed: number): number {
  const n = Math.sin(a * 12.9898 + b * 78.233 + seed * 37.719) * 43758.5453;
  return n - Math.floor(n);
}

function getKoiCellColor(
  variety: KoiVariety,
  u: number, // 0 = head, 1 = tail
  v: number, // -1..1 across body width
  seed: number,
  isDark: boolean
): { bg: string; fg: string } {
  // Smooth organic patch value along spine
  const patch1 = Math.sin(u * 9.5 + seed * 3.1) * Math.cos(v * 2.2 + seed);
  const patch2 = Math.cos(u * 14.0 - seed * 2.4 + v * 1.8);

  const whiteBg = isDark ? "rgba(226, 232, 240, 0.22)" : "rgba(15, 23, 42, 0.08)";
  const whiteFg = isDark ? "rgba(241, 245, 249, 0.86)" : "rgba(51, 65, 85, 0.78)";

  const redBg = isDark ? "rgba(239, 68, 68, 0.42)" : "rgba(217, 72, 38, 0.26)";
  const redFg = isDark ? "#fca5a5" : "#b92b12";

  const goldBg = isDark ? "rgba(234, 179, 8, 0.36)" : "rgba(212, 154, 26, 0.24)";
  const goldFg = isDark ? "#fde047" : "#9a6b08";

  const sumiBg = isDark ? "rgba(148, 163, 184, 0.32)" : "rgba(24, 24, 27, 0.28)";
  const sumiFg = isDark ? "#e2e8f0" : "#18181b";

  if (variety === "ogon") {
    return { bg: goldBg, fg: goldFg };
  }

  if (variety === "tancho") {
    // Iconic single crimson circle on the forehead (u ~ 0.14, center)
    const distHead = Math.hypot((u - 0.15) * 4.8, v * 1.5);
    if (distHead < 0.72) {
      return { bg: redBg, fg: redFg };
    }
    return { bg: whiteBg, fg: whiteFg };
  }

  if (variety === "kohaku") {
    if (u < 0.82 && patch1 > -0.1) {
      return { bg: redBg, fg: redFg };
    }
    return { bg: whiteBg, fg: whiteFg };
  }

  if (variety === "sanke") {
    if (u > 0.18 && u < 0.82 && patch2 > 0.58) {
      return { bg: sumiBg, fg: sumiFg };
    }
    if (u < 0.8 && patch1 > 0.02) {
      return { bg: redBg, fg: redFg };
    }
    return { bg: whiteBg, fg: whiteFg };
  }

  // Showa: deep sumi base with bold red and white bands
  if (patch1 > 0.25 && u < 0.78) {
    return { bg: redBg, fg: redFg };
  }
  if (patch2 > 0.35) {
    return { bg: whiteBg, fg: whiteFg };
  }
  return { bg: sumiBg, fg: sumiFg };
}

export function KoiPondCanvas({ theme, isTyping, clearCenter = false }: KoiPondCanvasProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const stateRef = useRef({
    isTyping,
    clearCenter,
    theme,
    pointer: { x: -9999, y: -9999, prevX: -9999, prevY: -9999, speed: 0, active: false },
    ripples: [] as WaterRipple[],
    fishes: [] as KoiFish[],
  });

  useEffect(() => {
    stateRef.current.isTyping = isTyping;
    stateRef.current.clearCenter = clearCenter;
    stateRef.current.theme = theme;
  }, [isTyping, clearCenter, theme]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    let width = window.innerWidth;
    let height = window.innerHeight;
    let dpr = Math.min(window.devicePixelRatio || 1, 2);
    const cellSize = 15;

    const resize = () => {
      width = window.innerWidth;
      height = window.innerHeight;
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.floor(width * dpr);
      canvas.height = Math.floor(height * dpr);
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };

    resize();

    // Initialize 5 Nishikigoi distributed gracefully around the pond
    if (stateRef.current.fishes.length === 0) {
      const spawns = [
        { rx: 0.48, ry: 0.2, ang: 0.15 },
        { rx: 0.18, ry: 0.35, ang: -1.3 },
        { rx: 0.14, ry: 0.82, ang: -1.2 },
        { rx: 0.84, ry: 0.86, ang: -2.4 },
        { rx: 0.68, ry: 0.66, ang: 2.6 },
      ];
      stateRef.current.fishes = VARIETIES.map((variety, i) => {
        const sp = spawns[i];
        const x = width * sp.rx;
        const y = height * sp.ry;
        const length = 155 + (i % 3) * 26;
        const segCount = 16;
        const segLen = length / segCount;
        const spine: SpinePoint[] = [];
        for (let s = 0; s < segCount; s++) {
          spine.push({
            x: x - Math.cos(sp.ang) * s * segLen,
            y: y - Math.sin(sp.ang) * s * segLen,
          });
        }
        return {
          variety,
          x,
          y,
          vx: Math.cos(sp.ang) * 0.7,
          vy: Math.sin(sp.ang) * 0.7,
          angle: sp.ang,
          baseSpeed: 0.62 + (i % 3) * 0.14,
          boost: 0,
          turnNoise: i * 1.9,
          phase: i * 1.3,
          length,
          width: 24 + (i % 2) * 5,
          spine,
          seed: i + 1.37,
        };
      });
    }

    const onPointerMove = (e: PointerEvent) => {
      const p = stateRef.current.pointer;
      const dx = p.active ? e.clientX - p.x : 0;
      const dy = p.active ? e.clientY - p.y : 0;
      const instSpeed = Math.hypot(dx, dy);
      p.prevX = p.x;
      p.prevY = p.y;
      p.x = e.clientX;
      p.y = e.clientY;
      p.speed = p.speed * 0.65 + instSpeed * 0.35;
      p.active = true;
    };
    const onPointerLeave = () => {
      stateRef.current.pointer.active = false;
      stateRef.current.pointer.speed = 0;
    };
    const onPointerDown = (e: PointerEvent) => {
      // Ignore clicks inside interactive UI controls
      const target = e.target as HTMLElement | null;
      if (target && target.closest("input, textarea, button, a, [data-ui-surface='true']")) {
        return;
      }
      const rx = e.clientX;
      const ry = e.clientY;
      stateRef.current.ripples.push({
        x: rx,
        y: ry,
        radius: 10,
        maxRadius: 210,
        alpha: 0.85,
      });

      // Dart nearby koi away from the water click
      for (const fish of stateRef.current.fishes) {
        const dx = fish.x - rx;
        const dy = fish.y - ry;
        const dist = Math.hypot(dx, dy);
        if (dist < 320 && dist > 1) {
          const impulse = (1 - dist / 320) * 3.4;
          fish.vx += (dx / dist) * impulse;
          fish.vy += (dy / dist) * impulse;
          fish.boost = Math.min(3.0, fish.boost + 2.1);
        }
      }
    };

    window.addEventListener("resize", resize);
    window.addEventListener("pointermove", onPointerMove, { passive: true });
    window.addEventListener("pointerleave", onPointerLeave);
    window.addEventListener("pointerdown", onPointerDown);

    let rafId = 0;
    let lastTime = performance.now();

    const step = (now: number) => {
      const dt = Math.min(0.05, (now - lastTime) / 1000);
      lastTime = now;
      const dtScale = dt * 60;

      const { theme: curTheme, isTyping: typing, clearCenter: calmCenter, pointer, ripples, fishes } =
        stateRef.current;
      const isDark = curTheme === "dark";

      // 1. Background + crisp hairline graph grid
      ctx.fillStyle = isDark ? "#0a0d12" : "#fafafa";
      ctx.fillRect(0, 0, width, height);

      ctx.strokeStyle = isDark ? "rgba(255, 255, 255, 0.04)" : "rgba(15, 23, 42, 0.045)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (let gx = 0; gx <= width; gx += cellSize) {
        ctx.moveTo(gx + 0.5, 0);
        ctx.lineTo(gx + 0.5, height);
      }
      for (let gy = 0; gy <= height; gy += cellSize) {
        ctx.moveTo(0, gy + 0.5);
        ctx.lineTo(width, gy + 0.5);
      }
      ctx.stroke();

      // 2. Update & draw ASCII water ripples
      ctx.font = `500 ${cellSize - 4}px ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";

      for (let i = ripples.length - 1; i >= 0; i--) {
        const rp = ripples[i];
        rp.radius += 2.6 * dtScale;
        rp.alpha *= Math.pow(0.965, dtScale);
        if (rp.radius > rp.maxRadius || rp.alpha < 0.04) {
          ripples.splice(i, 1);
          continue;
        }
        const steps = Math.max(16, Math.floor((2 * Math.PI * rp.radius) / (cellSize * 1.15)));
        ctx.fillStyle = isDark
          ? `rgba(148, 163, 184, ${rp.alpha * 0.55})`
          : `rgba(71, 85, 105, ${rp.alpha * 0.45})`;
        for (let k = 0; k < steps; k++) {
          const a = (k / steps) * Math.PI * 2;
          const cx = Math.floor((rp.x + Math.cos(a) * rp.radius) / cellSize) * cellSize + cellSize * 0.5;
          const cy = Math.floor((rp.y + Math.sin(a) * rp.radius) / cellSize) * cellSize + cellSize * 0.5;
          const glyph = k % 3 === 0 ? "~" : k % 2 === 0 ? ":" : "·";
          ctx.fillText(glyph, cx, cy);
        }
      }

      // 3. Update Koi physics
      const centerX = width * 0.5;
      const centerY = height * 0.48;
      const repelCenter = typing || calmCenter;
      // Smoothly decay pointer speed when cursor holds still
      pointer.speed *= Math.pow(0.88, dtScale);
      const pointerFast = pointer.speed > 7.5;

      for (const fish of fishes) {
        fish.phase += (0.085 + fish.boost * 0.09) * dtScale;
        fish.turnNoise += 0.012 * dtScale;
        fish.boost *= Math.pow(0.94, dtScale);

        // Organic gentle wander
        const wander = Math.sin(fish.turnNoise * 1.7 + fish.seed) * 0.022;
        const speed = fish.baseSpeed + fish.boost;
        let ax = Math.cos(fish.angle + wander) * 0.055;
        let ay = Math.sin(fish.angle + wander) * 0.055;

        // Soft boundary steering to keep koi inside viewport
        const margin = 80;
        if (fish.x < margin) ax += 0.09;
        if (fish.x > width - margin) ax -= 0.09;
        if (fish.y < margin) ay += 0.09;
        if (fish.y > height - margin) ay -= 0.09;

        // Typing / active-focus repulsion: koi swim toward the edges to make room
        if (repelCenter) {
          const dx = fish.x - centerX;
          const dy = fish.y - centerY;
          const rx = Math.max(260, width * 0.34);
          const ry = Math.max(150, height * 0.28);
          const normDist = Math.hypot(dx / rx, dy / ry);
          if (normDist < 1.15) {
            const push = (1.15 - normDist) * 0.24;
            const len = Math.hypot(dx, dy) || 1;
            ax += (dx / len) * push;
            ay += (dy / len) * push;
          }
        } else {
          // Gentle curiosity back toward the pond center when idle
          const dx = centerX - fish.x;
          const dy = centerY - fish.y;
          const dist = Math.hypot(dx, dy);
          if (dist > Math.min(width, height) * 0.42) {
            ax += (dx / dist) * 0.018;
            ay += (dy / dist) * 0.018;
          }
        }

        // Velocity-aware cursor reaction:
        // - Fast cursor flick -> ALL nearby koi startle & dart away
        // - Slow / still cursor -> curious koi (kohaku, ogon, tancho) glide toward & gently orbit cursor;
        //   shyer koi (showa, sanke) softly steer away when close
        if (pointer.active) {
          const dx = fish.x - pointer.x;
          const dy = fish.y - pointer.y;
          const dist = Math.hypot(dx, dy);
          const isCurious =
            fish.variety === "kohaku" || fish.variety === "ogon" || fish.variety === "tancho";

          if (pointerFast && dist < 260 && dist > 1) {
            const flee = (1 - dist / 260) * 0.62;
            ax += (dx / dist) * flee;
            ay += (dy / dist) * flee;
            fish.boost = Math.max(fish.boost, (1 - dist / 260) * 2.2);
          } else if (isCurious && !repelCenter && dist < 340 && dist > 1) {
            if (dist > 68) {
              // Swim gently toward cursor + slight tangential swirl so they orbit gracefully
              const pull = 0.16 * (1 - dist / 380);
              ax += (-dx / dist) * pull + (-dy / dist) * 0.04;
              ay += (-dy / dist) * pull + (dx / dist) * 0.04;
              fish.boost = Math.max(fish.boost, 0.35);
            } else {
              // Polite personal-space ring: gently circle around pointer
              const push = (1 - dist / 68) * 0.22;
              ax += (dx / dist) * push + (-dy / dist) * 0.09;
              ay += (dy / dist) * push + (dx / dist) * 0.09;
            }
          } else if (dist < 200 && dist > 1) {
            // Shy koi softly swim away from pointer
            const shy = (1 - dist / 200) * 0.42;
            ax += (dx / dist) * shy;
            ay += (dy / dist) * shy;
            fish.boost = Math.max(fish.boost, (1 - dist / 200) * 1.15);
          }
        }

        fish.vx += ax * dtScale;
        fish.vy += ay * dtScale;

        const curSpeed = Math.hypot(fish.vx, fish.vy) || 0.001;
        const targetSpeed = Math.min(3.6, speed);
        const blendedSpeed = curSpeed + (targetSpeed - curSpeed) * 0.08;
        fish.vx = (fish.vx / curSpeed) * blendedSpeed;
        fish.vy = (fish.vy / curSpeed) * blendedSpeed;

        fish.x += fish.vx * dtScale;
        fish.y += fish.vy * dtScale;
        fish.angle = Math.atan2(fish.vy, fish.vx);

        // Articulated spine follow + sinusoidal tail undulation
        const segLen = fish.length / fish.spine.length;
        fish.spine[0].x = fish.x;
        fish.spine[0].y = fish.y;
        for (let s = 1; s < fish.spine.length; s++) {
          const prev = fish.spine[s - 1];
          const cur = fish.spine[s];
          const dx = cur.x - prev.x;
          const dy = cur.y - prev.y;
          const ang = Math.atan2(dy, dx);
          const sway = Math.sin(fish.phase - s * 0.42) * (s / fish.spine.length) * 0.14;
          cur.x = prev.x + Math.cos(ang + sway) * segLen;
          cur.y = prev.y + Math.sin(ang + sway) * segLen;
        }
      }

      // 4. Rasterize all 5 koi onto discrete grid cells as ASCII glyphs
      // Collect cells in a map so overlapping fish layer cleanly
      const cellMap = new Map<
        string,
        { gx: number; gy: number; density: number; bg: string; fg: string }
      >();

      const stampCell = (
        px: number,
        py: number,
        density: number,
        variety: KoiVariety,
        u: number,
        v: number,
        seed: number
      ) => {
        const gx = Math.floor(px / cellSize);
        const gy = Math.floor(py / cellSize);
        if (gx < 0 || gy < 0 || gx * cellSize > width || gy * cellSize > height) return;
        const key = `${gx},${gy}`;
        const existing = cellMap.get(key);
        if (!existing || density > existing.density) {
          const col = getKoiCellColor(variety, u, v, seed, isDark);
          cellMap.set(key, { gx, gy, density, bg: col.bg, fg: col.fg });
        }
      };

      for (const fish of fishes) {
        const n = fish.spine.length;
        for (let s = 0; s < n; s++) {
          const u = s / (n - 1);
          const pt = fish.spine[s];
          const next = fish.spine[Math.min(n - 1, s + 1)];
          const prev = fish.spine[Math.max(0, s - 1)];
          const tangent = Math.atan2(next.y - prev.y, next.x - prev.x);
          const perp = tangent + Math.PI / 2;

          // Classic teardrop koi profile: rounded head, broad shoulders, tapering tail, flared caudal fin
          let halfW = 0;
          if (u < 0.16) {
            halfW = fish.width * Math.sin((u / 0.16) * (Math.PI / 2)) * 0.92;
          } else if (u < 0.82) {
            const t = (u - 0.16) / 0.66;
            halfW = fish.width * (0.95 * (1 - t * 0.78));
          } else {
            // Flowing forked tail fin
            const t = (u - 0.82) / 0.18;
            halfW = fish.width * (0.22 + t * 0.62);
          }

          const stepsAcross = Math.max(1, Math.ceil(halfW / (cellSize * 0.55)));
          for (let k = -stepsAcross; k <= stepsAcross; k++) {
            const v = stepsAcross === 0 ? 0 : k / stepsAcross;
            // Slight fork cutout at the very end of the tail
            if (u > 0.9 && Math.abs(v) < 0.28) continue;

            const ox = Math.cos(perp) * v * halfW;
            const oy = Math.sin(perp) * v * halfW;
            const edgeFalloff = 1 - Math.abs(v) * 0.65;
            const tailFalloff = u > 0.82 ? 0.58 : 1.0;
            const density = Math.max(0.15, Math.min(1, edgeFalloff * tailFalloff));
            stampCell(pt.x + ox, pt.y + oy, density, fish.variety, u, v, fish.seed);
          }

          // Pectoral fins near u ~ 0.24..0.34
          if (s === 4 || s === 5) {
            const finReach = fish.width * 1.65;
            const finSweep = Math.sin(fish.phase * 0.9) * 0.22;
            for (const side of [-1, 1]) {
              const finAng = tangent + side * (Math.PI * 0.64 + finSweep);
              for (let r = 0.5; r <= 1.0; r += 0.25) {
                const fx = pt.x + Math.cos(finAng) * finReach * r;
                const fy = pt.y + Math.sin(finAng) * finReach * r;
                stampCell(fx, fy, 0.32 * (1.2 - r * 0.5), fish.variety, 0.3, side, fish.seed);
              }
            }
          }
        }
      }

      // Draw all stamped ASCII cells
      for (const cell of cellMap.values()) {
        const cx = cell.gx * cellSize;
        const cy = cell.gy * cellSize;
        ctx.fillStyle = cell.bg;
        ctx.fillRect(cx + 1, cy + 1, cellSize - 2, cellSize - 2);

        const jitter = hash2d(cell.gx, cell.gy, 7.1) * 0.14;
        const idx = Math.min(
          ASCII_RAMP.length - 1,
          Math.max(1, Math.floor((cell.density + jitter) * (ASCII_RAMP.length - 1)))
        );
        ctx.fillStyle = cell.fg;
        ctx.fillText(ASCII_RAMP[idx], cx + cellSize * 0.5, cy + cellSize * 0.5 + 0.5);
      }

      rafId = requestAnimationFrame(step);
    };

    rafId = requestAnimationFrame(step);

    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener("resize", resize);
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerleave", onPointerLeave);
      window.removeEventListener("pointerdown", onPointerDown);
    };
  }, []);

  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      className="fixed inset-0 z-0 h-full w-full pointer-events-none select-none"
    />
  );
}
