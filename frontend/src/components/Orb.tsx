import { useEffect, useRef } from "react";
import type { AssistantState } from "../api";

interface Props {
  state: AssistantState;
  size?: "sm" | "md" | "lg";
  /** Optional live amplitude source (0..1) for speaking/listening. */
  level?: () => number;
}

/** The voice mark: five bars whose motion shows the state (the desktop icon draws the same, orb.py). */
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
    <div ref={ref} className={`orb orb-${size}${level ? " orb-reactive" : ""}`} data-state={state} role="img" aria-label={`Assistant is ${state}`}>
      <i /><i /><i /><i /><i />
    </div>
  );
}
