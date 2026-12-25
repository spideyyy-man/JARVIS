import { useEffect, useRef, useState } from "react";
import type { AssistantState } from "../api";

interface Props {
  state: AssistantState;
  size?: "sm" | "lg";
  /** An action waits for the owner's yes. */
  needsYou?: boolean;
  /** Optional live amplitude source (0..1) for speaking/listening. */
  level?: () => number;
}

// clip -> [frames, frames per second]; the same strips the desktop icon plays (backend/jarvis/assets/spideyy)
const CLIPS = { idle: [48, 15], hover: [24, 15], listen: [24, 15], think: [40, 12], work: [24, 16], talk: [24, 15], alert: [20, 14], oops: [24, 12] } as const;
const ACTS: Record<AssistantState, keyof typeof CLIPS> = { idle: "idle", listening: "listen", thinking: "think", executing: "work", speaking: "talk", error: "oops" };

/** Spideyy: a 3D character, played as finished frames, whose act shows the state. */
export function Orb({ state, size = "sm", needsYou, level }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const [hover, setHover] = useState(false);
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

  const clip = state === "idle" ? (needsYou ? "alert" : hover ? "hover" : "idle") : ACTS[state];
  const [shown, setShown] = useState<keyof typeof CLIPS>("idle");
  useEffect(() => { // the old act plays on until the next one is ready, so he never blinks out
    let live = true;
    const img = new Image();
    img.src = `/spideyy/${clip}.webp`;
    img.decode().catch(() => {}).then(() => { if (live) setShown(clip); });
    return () => { live = false; };
  }, [clip]);
  const [n, fps] = CLIPS[shown];
  return (
    <div ref={ref} className={`orb orb-${size}`} data-state={state} role="img" aria-label={`Spideyy is ${needsYou ? "waiting for you" : state}`}
      onPointerEnter={() => setHover(true)} onPointerLeave={() => setHover(false)}>
      <i key={shown} style={{ backgroundImage: `url(/spideyy/${shown}.webp)`, backgroundSize: `${n * 100}% 100%`, animation: `play ${n / fps}s steps(${n}, jump-none) infinite` }} />
    </div>
  );
}
