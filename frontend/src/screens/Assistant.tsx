import { useEffect, useRef, useState } from "react";
import { AlertTriangle, Ear, Plus, SendHorizontal, Square, Volume2, VolumeX } from "lucide-react";
import { api } from "../api";
import type { AssistantState } from "../api";
import { errText, setState, useApi, usePendingApprovals, useStore, useVoice, voice } from "../store";
import { Orb } from "../components/Orb";
import { Markdown } from "../components/Markdown";
import { ApprovalCard } from "../components/ApprovalCard";
import { AskBar } from "../components/AskBar";

const CAPTION: Record<AssistantState, string> = {
  idle: "Standing by", listening: "Listening…", thinking: "Thinking…", speaking: "Speaking…", executing: "Working…", error: "Something went wrong",
};
const getLevel = () => voice.getLevel();
const LANGS = [{ code: "auto", label: "Auto" }, { code: "en-IN", label: "English" }, { code: "ta-IN", label: "தமிழ்" }] as const;

/** The whole assistant on one screen: talk (wake word, hotkey or mic), read the conversation, approve actions. */
export function Assistant({ listen = false }: { listen?: boolean }) {
  const v = useVoice();
  const server = useStore((s) => s.assistantState);
  const settings = useStore((s) => s.settings);
  const pending = usePendingApprovals();
  const [typed, setTyped] = useState("");
  const [saveError, setSaveError] = useState("");
  const scroller = useRef<HTMLDivElement>(null);
  const vs = settings?.voice;
  const wake = v.local || !vs?.wake_word || ["spideyy", "jarvis"].includes(vs.wake_word) ? "Spideyy" : vs.wake_word.split(",")[0].trim();
  const speakReplies = vs?.speak_replies !== false;
  const lang = vs?.language === "auto" ? "auto" : vs?.language?.startsWith("ta") ? "ta-IN" : "en-IN";

  // the server's "speaking" counts too: with the offline listener Spideyy says the reply itself after the page went idle
  const state: AssistantState = v.phase === "thinking" ? (server === "executing" ? "executing" : "thinking") : v.phase !== "idle" ? v.phase : server === "error" || server === "speaking" ? server : "idle";
  const busy = v.phase === "thinking" || v.phase === "speaking";
  // Opened by the hotkey/tray while no window existed (#/assistant/listen): start listening once, then drop the flag.
  useEffect(() => {
    if (!listen) return;
    const t = setTimeout(() => voice.listenNow(), 400);
    history.replaceState(null, "", "#/assistant");
    return () => clearTimeout(t);
  }, [listen]);

  useEffect(() => {
    scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: "smooth" });
  }, [v.turns.length, v.reply, pending.length, v.interim]);

  const saveVoice = async (patch: { speak_replies?: boolean; language?: string }) => {
    setSaveError("");
    voice.configure(patch);
    try {
      const next = await api.putSettings({ voice: patch });
      setState({ settings: next });
      voice.configure(next.voice);
    } catch (e) {
      setSaveError(errText(e));
    }
  };

  const live = v.interim;
  // the big Spideyy greets an empty screen; once there is something to read it shrinks into one row
  const talking = v.turns.length > 0 || !!v.reply || !!live || v.replyStreaming || pending.length > 0;
  const armed = v.wakeMode || (v.local && !!vs?.wake_on_start);
  return (
    <div className={`asst ${talking ? "has-log" : ""}`} data-testid="assistant" data-phase={v.phase}>
      <section className="asst-stage" data-testid="voice-stage">
        {/* Spideyy is the button: press it to talk, press again to stop */}
        <button type="button" className={`talk ${v.capturing ? "on" : ""}`} onClick={() => voice.toggleMic()} disabled={!v.sttSupported} data-testid="mic-btn"
          aria-pressed={v.capturing} aria-label={busy ? "Interrupt and talk" : v.capturing ? "Stop listening" : "Talk"}>
          <Orb state={state} size={talking ? "sm" : "lg"} needsYou={pending.length > 0} level={getLevel} />
        </button>
        {!talking && <h1 className="hello">{greeting()}<Name /></h1>}
        <div className="asst-caption" data-testid="voice-caption">{state !== "idle" ? CAPTION[state] : pending.length ? `${pending.length === 1 ? "One thing needs" : `${pending.length} things need`} your yes.` : talking ? "Ready" : "Nothing is waiting for you."}</div>
        <AskBar />
        {busy && <button type="button" className="btn sm" onClick={() => voice.interrupt()} data-testid="voice-stop"><Square size={12} /> Stop</button>}
        <div className="asst-chips">
          {armed && <span className="badge cyan" data-testid="wake-indicator" data-wake="armed"><Ear size={12} /> say “{wake}”</span>}
          {!v.local && (
          <div className="seg" role="group" aria-label="Language">
            {LANGS.map((l) => (
              <button key={l.code} type="button" className={lang === l.code ? "on" : ""} aria-pressed={lang === l.code} onClick={() => void saveVoice({ language: l.code })} data-testid={`lang-${l.code}`}>
                {l.label}{l.code === "auto" && lang === "auto" ? <span className="dim"> · {v.listenLang.startsWith("ta") ? "த" : "EN"}</span> : null}
              </button>
            ))}
          </div>)}
        </div>
        <TimerChips />
      </section>

      {!v.sttSupported && (
        <div className="banner" role="alert" data-testid="stt-unsupported"><AlertTriangle size={16} /><div>Speech recognition is not available in this browser. Type below instead.</div></div>
      )}
      {v.error && <div className="banner red" role="alert"><AlertTriangle size={16} /><div>{v.error}</div></div>}
      {saveError && <div className="error-text" role="alert">{saveError}</div>}

      <div className="asst-log" ref={scroller} data-testid="voice-turns" aria-live="polite">
        {!talking && <Today armed={armed} wake={wake} />}
        {v.turns.map((t, i) => (
          <div key={i} className={`asst-msg ${t.role}`}>
            {t.role === "user" ? <span>{t.text}</span> : <Markdown text={t.text} />}
          </div>
        ))}
        {v.reply && v.replyStreaming && <div className="asst-msg assistant" data-testid="voice-reply" data-streaming="true"><Markdown text={v.reply} /></div>}
        {!v.reply && v.replyStreaming && <div className="asst-msg assistant"><span className="typing" aria-label="Thinking"><i /><i /><i /></span></div>}
        {live && <div className="asst-msg user interim" data-testid="voice-interim">{live}</div>}
        {pending.map((a) => <ApprovalCard key={a.id} approval={a} />)}
      </div>

      <form className="asst-composer" onSubmit={(e) => { e.preventDefault(); voice.sendText(typed); setTyped(""); }}>
        <button type="button" className="btn icon ghost" onClick={() => voice.newSession()} aria-label="New conversation" title="New conversation"><Plus size={16} /></button>
        <input className="input" value={typed} onChange={(e) => setTyped(e.target.value)} placeholder="Type a request…" aria-label="Type a request" data-testid="voice-typed" />
        <button type="button" className="btn icon ghost" role="switch" aria-checked={speakReplies} aria-label="Speak replies" title={speakReplies ? "Replies are spoken. Press to mute." : "Replies are muted. Press to hear them."}
          onClick={() => void saveVoice({ speak_replies: !speakReplies })} disabled={!v.ttsSupported}>{speakReplies ? <Volume2 size={16} /> : <VolumeX size={16} />}</button>
        <button type="submit" className="btn primary icon" disabled={!typed.trim()} aria-label="Send"><SendHorizontal size={15} /></button>
      </form>
    </div>
  );
}

const TRY = ["what's the weather", "set a timer for 5 minutes", "open notepad", "நேரம் என்ன"];

function greeting(): string {
  const h = new Date().getHours();
  return h < 5 ? "Still up" : h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
}

function Name() {
  const me = useApi(api.details, []);
  const name = (me.data?.details.first_name || me.data?.details.full_name || "").split(" ")[0];
  return <>{name ? `, ${name}` : ""}</>;
}

/** An empty conversation shows the owner's own day: what Spideyy knows and did, then things to ask. */
function Today({ armed, wake }: { armed: boolean; wake: string }) {
  const rev = useStore((s) => s.rev.tool);
  const memory = useApi(api.memory, [rev]);
  const audit = useApi(() => api.audit(30), [rev]);
  const today = new Date().toDateString();
  const done = (audit.data ?? []).filter((a) => a.outcome === "ok" && a.level === "confirm" && new Date(a.ts * 1000).toDateString() === today).slice(0, 3);
  const known = (memory.data ?? []).slice(0, 3);
  return (
    <div className="today">
      {done.length > 0 && (
        <section>
          <h2>Done for you today</h2>
          <ul>{done.map((a) => <li key={a.id}>{a.tool.replace(/_/g, " ")}<time>{new Date(a.ts * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}</time></li>)}</ul>
        </section>
      )}
      <section>
        <h2>What I know about you</h2>
        {known.length ? <ul>{known.map((m) => <li key={m.id}>{m.content}</li>)}</ul> : <p className="dim">Nothing yet. Tell me about yourself and I will remember it.</p>}
      </section>
      <section>
        <h2>Ask me</h2>
        <div className="asst-try" data-testid="try-chips">
          {TRY.map((t) => <button key={t} type="button" className="try-chip" onClick={() => voice.sendText(t)}>{t}</button>)}
        </div>
        <p className="dim">{armed ? <>Say “{wake}”, or press me.</> : <>Hold <kbd>Ctrl</kbd> <kbd>Enter</kbd>, press me, or type.</>}</p>
      </section>
    </div>
  );
}

function clock(left: number): string {
  const s = Math.max(0, Math.round(left));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}` : `${m}:${String(sec).padStart(2, "0")}`;
}

/** Running timers (live countdown, with a thin progress bar) and alarms; × cancels one. */
function TimerChips() {
  const timers = useStore((s) => s.timers);
  const [, tick] = useState(0);
  useEffect(() => {
    if (!timers.length) return;
    const id = window.setInterval(() => tick((n) => n + 1), 1000);
    return () => window.clearInterval(id);
  }, [timers.length]);
  if (!timers.length) return null;
  const now = Date.now() / 1000;
  return (
    <div className="timer-chips" data-testid="timer-chips">
      {timers.map((t) => {
        const left = t.due - now;
        const frac = t.kind === "timer" && t.seconds ? Math.max(0, Math.min(1, left / t.seconds)) : null;
        const label = t.kind === "timer" ? `${t.label ? t.label + " · " : ""}${clock(left)}`
          : `${new Date(t.due * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}${t.label ? " · " + t.label : ""}`;
        return (
          <span key={t.id} className={`timer-chip ${t.kind}`} title={t.kind === "timer" ? "Timer" : "Alarm"}>
            <span aria-hidden="true">{t.kind === "timer" ? "⏱" : "⏰"}</span> {label}
            {frac !== null && <i className="timer-bar" style={{ width: `${frac * 100}%` }} />}
            <button type="button" aria-label={`Cancel ${t.label || t.kind}`} onClick={() => void api.cancelTimer(t.id)}>×</button>
          </span>
        );
      })}
    </div>
  );
}
