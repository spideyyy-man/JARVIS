import { useEffect, useState } from "react";
import { Check, ShieldAlert, ShieldCheck, ShieldX, X } from "lucide-react";
import type { CapabilityInstallRequest, CapabilityRuntime } from "../api";
import { api, ApiError } from "../api";
import { ago, pretty } from "../util";

export function CapabilityApprovalCard({ request, onDecided }: { request: CapabilityInstallRequest; onDecided: () => void }) {
  const [current, setCurrent] = useState(request);
  const [busy, setBusy] = useState(false);
  const [installing, setInstalling] = useState(false);
  const [uninstalling, setUninstalling] = useState(false);
  const [error, setError] = useState("");
  const [runtime, setRuntime] = useState<CapabilityRuntime | null>(null);
  const [moduleName, setModuleName] = useState("");
  const [runtimeBusy, setRuntimeBusy] = useState(false);
  const pending = current.status === "pending";
  const approved = current.status === "approved_for_install";
  const installed = current.status === "installed";

  useEffect(() => {
    if (!installed) return;
    let active = true;
    api.capabilityRuntimes().then((items) => {
      if (!active) return;
      const found = items.find((item) => item.id === current.id) || null;
      setRuntime(found);
      if (found?.module) setModuleName(found.module);
    }).catch(() => {});
    return () => { active = false; };
  }, [current.id, installed]);

  const startRuntime = async () => {
    if (!moduleName.trim()) { setError("Enter the MCP Python module entry point first."); return; }
    setRuntimeBusy(true); setError("");
    try {
      const updated = await api.startCapabilityRuntime(current.id, moduleName.trim());
      setRuntime(updated);
      setModuleName(updated.module);
    } catch (e) { setError(e instanceof ApiError ? e.message : String(e)); }
    finally { setRuntimeBusy(false); }
  };

  const stopRuntime = async () => {
    setRuntimeBusy(true); setError("");
    try { setRuntime(await api.stopCapabilityRuntime(current.id)); }
    catch (e) { setError(e instanceof ApiError ? e.message : String(e)); }
    finally { setRuntimeBusy(false); }
  };

  const decide = async (approve: boolean) => {
    setBusy(true); setError("");
    try {
      const updated = await api.decideCapabilityRequest(current.id, approve, approve ? "User approved reviewed installation plan." : "Rejected by user");
      setCurrent(updated); onDecided();
    } catch (e) { setError(e instanceof ApiError ? e.message : String(e)); }
    finally { setBusy(false); }
  };
  const install = async () => {
    setInstalling(true); setError("");
    try {
      const updated = await api.installCapabilityRequest(current.id);
      setCurrent(updated); onDecided();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
      try {
        const latest = (await api.capabilityRequests()).find((item) => item.id === current.id);
        if (latest) setCurrent(latest);
        onDecided();
      } catch { /* Keep the original install error visible. */ }
    } finally { setInstalling(false); }
  };
  const uninstall = async () => {
    const accepted = window.confirm(`Remove ${current.package}@${current.version} from JARVIS-managed storage? This cannot be undone by JARVIS.`);
    if (!accepted) return;
    setUninstalling(true); setError("");
    try {
      const updated = await api.uninstallCapabilityRequest(current.id);
      setCurrent(updated); onDecided();
    } catch (e) { setError(e instanceof ApiError ? e.message : String(e)); }
    finally { setUninstalling(false); }
  };
  const Icon = pending ? ShieldAlert : current.status === "rejected" || current.status === "failed" ? ShieldX : ShieldCheck;
  return <article className={`approval ${pending ? "is-pending" : "is-approved"}`} data-testid="capability-approval-card">
    <header className="approval-head"><Icon size={18} className="approval-icon" aria-hidden="true"/><div className="grow">
      <div className="row wrap" style={{gap:6}}><span className="approval-title">New capability · {current.name}</span><span className="badge mono amber">{current.risk.toUpperCase()} RISK</span></div>
      <div className="approval-sub dim">{current.package}@{current.version} · {ago(current.created)}</div>
    </div></header>
    <div className="note note-warning" role="note">Only official PyPI wheels with an exact SHA-256 match are accepted. The wheel is unpacked into JARVIS-managed storage, not globally installed or launched.</div>
    <div className="label">Why it is needed</div><p>{current.reason}</p>
    <div className="label">Source</div><pre className="code approval-preview">{current.source}</pre>
    <div className="label">Approved wheel SHA-256</div><pre className="code">{current.integrity_sha256}</pre>
    <div className="label">Requested permissions</div><pre className="code">{pretty(current.permissions)}</pre>
    {current.decision_note && <p className="dim">{current.decision_note}</p>}
    {current.install_log && <><div className="label">Installer log</div><pre className="code">{current.install_log}</pre></>}
    {error && <div className="error-text" role="alert">{error}</div>}
    {pending && <footer className="approval-actions">
      <button type="button" className="btn approve" disabled={busy} onClick={() => decide(true)}><Check size={15}/>{busy ? "Saving…" : "Approve plan"}</button>
      <button type="button" className="btn danger" disabled={busy} onClick={() => decide(false)}><X size={15}/>Reject</button>
    </footer>}
    {approved && <footer className="approval-actions">
      <button type="button" className="btn approve" disabled={installing} onClick={install}><Check size={15}/>{installing ? "Installing…" : "Install verified wheel"}</button>
    </footer>}
    {installed && <>
      <div className="note note-success">Installed into JARVIS-managed storage. Not globally installed or launched.<pre className="code">{current.install_path}</pre></div>
      <section className="runtime-controls" aria-label="Isolated runtime controls">
        <div className="label">Isolated MCP runtime</div>
        <p className="dim">Starting is a separate owner action. The process stays sandboxed and its tools are not added to JARVIS's main tool executor.</p>
        <label className="field"><span>Python module entry point</span>
          <input className="input" value={moduleName} onChange={(e) => setModuleName(e.target.value)} placeholder="package.server" disabled={runtimeBusy || runtime?.status === "running"} />
        </label>
        <div className="row wrap" style={{gap:8,alignItems:"center"}}>
          <span className={`badge mono ${runtime?.status === "running" && runtime.process_alive ? "green" : "amber"}`}>{runtime?.status || "stopped"}</span>
          {runtime?.status === "running" && runtime.process_alive
            ? <button type="button" className="btn danger" disabled={runtimeBusy} onClick={stopRuntime}>{runtimeBusy ? "Stopping…" : "Stop runtime"}</button>
            : <button type="button" className="btn approve" disabled={runtimeBusy} onClick={startRuntime}>{runtimeBusy ? "Starting…" : "Start isolated runtime"}</button>}
        </div>
        {runtime?.last_error && <p className="error-text">{runtime.last_error}</p>}
        {runtime?.tools?.length ? <div><div className="label">Discovered tools (not registered)</div><pre className="code">{runtime.tools.map((tool) => tool.name).join("\n")}</pre></div> : null}
      </section>
      <footer className="approval-actions"><button type="button" className="btn danger" disabled={uninstalling || runtime?.status === "running"} onClick={uninstall}><X size={15}/>{uninstalling ? "Removing…" : "Uninstall managed package"}</button></footer>
    </>}
    {!pending && !approved && !installed && <div className="approval-sub dim">Plan status: {current.status.replace(/_/g, " ")}</div>}
  </article>;
}
