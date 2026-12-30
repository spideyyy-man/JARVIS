import { Activity, CheckCircle2, Circle, Clock3, LoaderCircle, ShieldAlert, XCircle } from "lucide-react";
import { useStore } from "../store";

const STATUS: Record<string, string> = {
  idle: "Standing by", listening: "Listening", thinking: "Planning", speaking: "Responding",
  executing: "Executing", error: "Error",
};

export function ActivityHud() {
  const activity = useStore((s) => s.activityHud);
  const state = useStore((s) => s.assistantState);
  const pending = useStore((s) => Object.values(s.approvals).filter((a) => a.status === "pending").length);
  const active = state === "thinking" || state === "executing" || pending > 0;
  const steps = activity.plan;
  const done = steps.filter((step) => step.status === "done" || step.status === "skipped").length;
  const current = steps.find((step) => step.status === "in_progress");
  const stateLabel = pending ? "Waiting for your approval" : STATUS[state] ?? state;
  const StateIcon = pending ? ShieldAlert : state === "error" ? XCircle : active ? LoaderCircle : CheckCircle2;

  if (!activity.request && !activity.lastAction && !steps.length && !pending) return null;

  return (
    <section className="activity-hud" data-testid="activity-hud" aria-live="polite">
      <header className="activity-hud-head">
        <div className="activity-hud-heading"><Activity size={15} /><span>LIVE EXECUTION</span></div>
        <span className={`activity-hud-state ${pending ? "waiting" : state === "error" ? "failed" : active ? "active" : "complete"}`}>
          <StateIcon size={13} className={active && !pending ? "activity-spin" : ""} /> {stateLabel}
        </span>
      </header>
      {activity.request && <div className="activity-hud-request"><span className="activity-hud-label">REQUEST</span><span>{activity.request}</span></div>}
      {steps.length > 0 && (
        <div className="activity-hud-plan">
          <div className="activity-hud-plan-head"><span>Plan</span><span className="num">{done}/{steps.length} complete</span></div>
          <div className="activity-hud-progress"><i style={{ width: `${(done / steps.length) * 100}%` }} /></div>
          {steps.map((step) => {
            const Icon = step.status === "done" || step.status === "skipped" ? CheckCircle2 : step.status === "failed" ? XCircle : step.status === "in_progress" ? LoaderCircle : Circle;
            return <div className={`activity-hud-step step-${step.status}`} key={step.n}><Icon size={14} className={step.status === "in_progress" ? "activity-spin" : ""} /><span>{step.title}</span>{step.note && <small>{step.note}</small>}</div>;
          })}
        </div>
      )}
      <div className="activity-hud-current">
        <span className="activity-hud-label">CURRENT ACTION</span>
        <span>{pending ? "Approval required — no action runs until you decide." : current?.title || activity.lastAction || (state === "thinking" ? "Working out the next step…" : state === "executing" ? "Executing task…" : "No action currently running.")}</span>
      </div>
      {activity.lastAction && <div className={`activity-hud-outcome ${activity.lastOk === false ? "bad" : "good"}`}><span className="activity-hud-label">LAST TOOL RESULT</span><span>{activity.lastOk === false ? "Failed · " : "Completed · "}{activity.lastAction}</span></div>}
      {pending > 0 && <div className="activity-hud-approval"><ShieldAlert size={14} /><span>{pending} action{pending === 1 ? "" : "s"} waiting in Approvals. Review before JARVIS continues.</span></div>}
      {activity.updatedAt > 0 && <div className="activity-hud-foot"><Clock3 size={11} /> Updated {new Date(activity.updatedAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</div>}
    </section>
  );
}
