import { useEffect, useState } from "react";
import { Lock, ShieldAlert, X, WifiOff, CloudOff } from "lucide-react";
import { api, type CapabilityInstallRequest } from "./api";
import { dismissToast, usePendingApprovals, useStore } from "./store";
import { go, useRoute } from "./util";
import { Orb } from "./components/Orb";
import { ApprovalCard } from "./components/ApprovalCard";
import { CapabilityApprovalCard } from "./components/CapabilityApprovalCard";
import { Assistant } from "./screens/Assistant";
import { SettingsScreen } from "./screens/Settings";
import { Memory } from "./screens/Memory";

const PAGES = [["assistant", "Today"], ["memory", "Memory"], ["settings", "Settings"]] as const;

function LockedGate() {
  const [token, setToken] = useState("");
  return (
    <main className="gate" data-testid="locked-gate">
      <form
        className="gate-card"
        onSubmit={(e) => {
          e.preventDefault();
          if (token.trim()) location.href = `/api/auth?token=${encodeURIComponent(token.trim())}&next=/`;
        }}
      >
        <Orb state="idle" size="lg" />
        <h1><Lock size={18} aria-hidden="true" /> Spideyy is locked</h1>
        <p className="soft">This browser is not authorised. Enter the access token printed when Spideyy started. It is exchanged for a secure cookie and never stored by this page.</p>
        <label className="field">
          <span>Access token</span>
          <input className="input" type="password" autoFocus autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} data-testid="token-input" />
        </label>
        <button className="btn primary" type="submit" disabled={!token.trim()}>Unlock</button>
      </form>
    </main>
  );
}

function ApprovalTray({ onClose }: { onClose: () => void }) {
  const pending = usePendingApprovals();
  const [capabilityRequests, setCapabilityRequests] = useState<CapabilityInstallRequest[]>([]);
  const refreshCapabilities = () => api.capabilityRequests().then((items) => setCapabilityRequests(items.slice(0, 20))).catch(() => {});
  useEffect(() => { refreshCapabilities(); }, []);
  useEffect(() => {
    const on = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, [onClose]);
  return (
    <>
      <div className="scrim" onClick={onClose} />
      <aside className="tray" role="dialog" aria-label="Pending approvals" data-testid="approval-tray">
        <header className="tray-head">
          <ShieldAlert size={18} aria-hidden="true" />
          <div className="grow">
            <h2>Pending approvals</h2>
            <p className="dim">Actions that change your system wait here until you decide.</p>
          </div>
          <button type="button" className="btn icon ghost" onClick={onClose} aria-label="Close approval tray"><X size={16} /></button>
        </header>
        <div className="tray-body">
          {pending.length === 0 && capabilityRequests.length === 0 && <div className="empty">Nothing is waiting for approval.</div>}
          {pending.map((a) => <ApprovalCard key={a.id} approval={a} showSource />)}
          {capabilityRequests.map((request) => <CapabilityApprovalCard key={request.id} request={request} onDecided={refreshCapabilities} />)}
        </div>
        <footer className="tray-foot">
          <button type="button" className="btn ghost sm" onClick={() => { onClose(); go("settings"); }}>Approval history &amp; permissions</button>
        </footer>
      </aside>
    </>
  );
}

function Toasts({ onOpenApprovals }: { onOpenApprovals: () => void }) {
  const toasts = useStore((s) => s.toasts);
  return (
    <div className="toasts" aria-live="polite">
      {toasts.map((t) => (
        <div key={t.id} className={`toast toast-${t.kind}`} role="status">
          <div className="grow">
            <b>{t.title}</b>
            <div className="soft truncate">{t.body}</div>
          </div>
          {t.kind === "approval" && <button type="button" className="btn sm" onClick={() => { dismissToast(t.id); onOpenApprovals(); }}>Review</button>}
          <button type="button" className="btn icon ghost sm" onClick={() => dismissToast(t.id)} aria-label="Dismiss"><X size={13} /></button>
        </div>
      ))}
    </div>
  );
}

export function App() {
  const auth = useStore((s) => s.auth);
  const route = useRoute();
  const [tray, setTray] = useState(false);
  const pending = usePendingApprovals();
  const screen = PAGES.some(([id]) => id === route[0]) ? route[0] : "assistant";

  useEffect(() => {
    if (!location.hash) history.replaceState(null, "", "#/assistant");
  }, []);
  useEffect(() => {
    document.title = `${pending.length ? `(${pending.length}) ` : ""}Spideyy`;
  }, [pending.length]);

  if (auth === "locked") return <LockedGate />;
  if (auth === "unknown") {
    return (
      <main className="gate" data-testid="booting">
        <div className="gate-card"><Orb state="thinking" size="lg" /><p className="soft">Connecting to Spideyy…</p></div>
      </main>
    );
  }
  return (
    <div className="simple-shell" data-screen={screen}>
      <Top screen={screen} onApprovals={() => setTray(true)} />
      <main className="simple-main" data-testid={`screen-${screen}`} key={screen}>
        {screen === "settings" ? <SettingsScreen /> : screen === "memory" ? <Memory /> : <Assistant listen={route[1] === "listen"} />}
      </main>
      {tray && <ApprovalTray onClose={() => setTray(false)} />}
      <Toasts onOpenApprovals={() => setTray(true)} />
    </div>
  );
}

function Top({ screen, onApprovals }: { screen: string; onApprovals: () => void }) {
  const connected = useStore((s) => s.connected);
  const status = useStore((s) => s.status);
  const pending = usePendingApprovals();
  const [capabilities, setCapabilities] = useState(0);
  useEffect(() => {
    const refresh = () => api.capabilityRequests().then((items) => setCapabilities(items.filter((x) => ["pending", "approved_for_install", "failed"].includes(x.status)).length)).catch(() => {});
    refresh();
    const timer = window.setInterval(refresh, 5000);
    return () => window.clearInterval(timer);
  }, []);
  const count = pending.length + capabilities;
  return (
    <header className="simple-top">
      <nav className="pages" aria-label="Pages">
        {PAGES.map(([id, label]) => (
          <a key={id} href={`#/${id}`} aria-current={screen === id ? "page" : undefined} data-testid={`nav-${id}`}>{label}</a>
        ))}
      </nav>
      <span className="grow" />
      {!connected && <span className="badge red" data-testid="ws-offline"><WifiOff size={12} /> offline</span>}
      {status?.llm?.degraded && <span className="badge amber" data-testid="offline-badge" title="No language model: only built-in commands work."><CloudOff size={12} /> no model</span>}
      {count > 0 && (
        <button type="button" className="btn sm topbar-approvals has-pending" onClick={onApprovals} data-testid="approvals-button" aria-label={`${count} waiting for your approval`}>
          <ShieldAlert size={14} /> <span className="count num" data-testid="approvals-count">{count}</span>
        </button>
      )}
    </header>
  );
}
