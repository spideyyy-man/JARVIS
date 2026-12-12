import { useState } from "react";
import { Check, ShieldAlert, ShieldCheck, ShieldX, X } from "lucide-react";
import type { CapabilityInstallRequest } from "../api";
import { api, ApiError } from "../api";
import { ago, pretty } from "../util";

export function CapabilityApprovalCard({ request, onDecided }: { request: CapabilityInstallRequest; onDecided: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = request.status === "pending";
  const decide = async (approve: boolean) => {
    setBusy(true); setError("");
    try {
      await api.decideCapabilityRequest(request.id, approve, approve ? "User approved reviewed installation plan; execution remains a separate gated step." : "Rejected by user");
      onDecided();
    } catch (e) { setError(e instanceof ApiError ? e.message : String(e)); }
    finally { setBusy(false); }
  };
  const Icon = pending ? ShieldAlert : request.status === "rejected" ? ShieldX : ShieldCheck;
  return <article className={`approval ${pending ? "is-pending" : "is-approved"}`} data-testid="capability-approval-card">
    <header className="approval-head"><Icon size={18} className="approval-icon" aria-hidden="true"/><div className="grow">
      <div className="row wrap" style={{gap:6}}><span className="approval-title">New capability · {request.name}</span><span className="badge mono amber">{request.risk.toUpperCase()} RISK</span></div>
      <div className="approval-sub dim">{request.package}@{request.version} · {ago(request.created)}</div>
    </div></header>
    <div className="note note-warning" role="note">Review the exact source, permissions and dependencies. Approval records authorization for this plan only; it does not execute an installer.</div>
    <div className="label">Why it is needed</div><p>{request.reason}</p>
    <div className="label">Source</div><pre className="code approval-preview">{request.source}</pre>
    <div className="label">Requested permissions</div><pre className="code">{pretty(request.permissions)}</pre>
    <div className="label">Dependencies</div><pre className="code">{pretty(request.dependencies)}</pre>
    {request.decision_note && <p className="dim">{request.decision_note}</p>}
    {error && <div className="error-text" role="alert">{error}</div>}
    {pending && <footer className="approval-actions">
      <button type="button" className="btn approve" disabled={busy} onClick={() => decide(true)}><Check size={15}/>{busy ? "Saving…" : "Approve plan"}</button>
      <button type="button" className="btn danger" disabled={busy} onClick={() => decide(false)}><X size={15}/>Reject</button>
    </footer>}
    {!pending && <div className="approval-sub dim">Plan status: {request.status.replace(/_/g, " ")}</div>}
  </article>;
}
