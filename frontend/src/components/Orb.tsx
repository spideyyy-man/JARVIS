import { useEffect, useRef } from "react";
import type { AssistantState } from "../api";

interface Props {
  state: AssistantState;
  size?: "sm" | "md" | "lg";
  /** Optional live amplitude source (0..1) for speaking/listening. */
  level?: () => number;
}

// a kolam: one unbroken line looping around four dots (the desktop icon draws the same, orb.py)
const K = 0.85;
const LOOP = "M" + Array.from({ length: 180 }, (_, i) => {
  const t = (i / 180) * Math.PI * 2;
  return `${(Math.cos(t) + K * Math.cos(3 * t)).toFixed(3)} ${(Math.sin(t) - K * Math.sin(3 * t)).toFixed(3)}`;
}).join("L") + "Z";
const DOTS = [[0, -1.15], [1.15, 0], [0, 1.15], [-1.15, 0]];

/** JARVIS's mark: a kolam whose motion shows the state. */
export function Orb({ state, size = "sm", level }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el || !level || (state !== "speaking" && state !== "listening")) {
      el?.style.removeProperty("--amp");
      return;
    }
    let raf = 0;
    let smooth = 0;
    const tick = () => {
      smooth += (level() - smooth) * 0.35;
      el.style.setProperty("--amp", smooth.toFixed(3));
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [state, level]);

  return (
    <div ref={ref} className={`orb orb-${size}`} data-state={state} role="img" aria-label={`Assistant is ${state}`}>
      <svg viewBox="-2.1 -2.1 4.2 4.2" aria-hidden="true">
        <path className="loop" d={LOOP} />
        <path className="run" d={LOOP} pathLength={100} />
        {DOTS.map(([x, y], i) => <circle key={i} cx={x} cy={y} r={0.21} />)}
      </svg>
    </div>
  );
}
