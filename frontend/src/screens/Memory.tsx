import { useState } from "react";
import { Pencil, Trash2 } from "lucide-react";
import { api } from "../api";
import { errText, useApi, useStore } from "../store";
import { Loading } from "../components/Panel";

/** What Spideyy has saved about you: read it, correct it, remove it. */
export function Memory() {
  const rev = useStore((s) => s.rev.tool);
  const memory = useApi(api.memory, [rev]);
  const proposals = useApi(api.memoryProposals, [rev]);
  const shared = useApi(api.sharedMemoryProposals, [rev]);
  const waiting = [
    ...(proposals.data ?? []).map((p) => ({ ...p, review: api.reviewMemoryProposal })),
    ...(shared.data ?? []).map((p) => ({ ...p, review: api.reviewSharedMemoryProposal })),
  ];
  const decide = async (p: (typeof waiting)[number], decision: "approve" | "reject") => {
    try {
      await p.review(p.id, decision);
      await Promise.all([proposals.reload(), shared.reload(), memory.reload()]);
    } catch (e) {
      setError(errText(e));
    }
  };
  const [text, setText] = useState("");
  const [editing, setEditing] = useState("");
  const [error, setError] = useState("");

  const save = async () => {
    try {
      const old = memory.data?.find((m) => m.id === editing);
      await api.addMemory(text.trim(), old?.kind ?? "fact");
      if (old) await api.deleteMemory(old.id); // only once the corrected one is saved
      setText("");
      setEditing("");
      setError("");
      await memory.reload();
    } catch (e) {
      setError(errText(e));
    }
  };

  return (
    <div className="memory-page">
      <header>
        <h1>What I remember</h1>
        <p className="soft">Kept on this computer. Change or forget anything.</p>
      </header>
      <form className="asst-composer" onSubmit={(e) => { e.preventDefault(); if (text.trim()) void save(); }}>
        <input className="input grow" value={text} onChange={(e) => setText(e.target.value)} placeholder="Something I should remember" aria-label={editing ? "Correct this" : "New memory"} data-testid="memory-input" />
        <button type="submit" className="btn primary" disabled={!text.trim()} data-testid="memory-add">{editing ? "Save change" : "Remember"}</button>
        {editing && <button type="button" className="btn ghost" onClick={() => { setEditing(""); setText(""); }}>Cancel</button>}
      </form>
      {error && <p className="error-text" role="alert">{error}</p>}
      {waiting.length > 0 && (
        <div className="card list">
          <h2>Should I remember these?</h2>
          {waiting.map((p) => (
            <div key={p.id} className="list-item" data-testid="memory-proposal">
              <span className="grow" style={{ overflowWrap: "anywhere" }}>{p.content}</span>
              <button type="button" className="btn sm" onClick={() => void decide(p, "approve")}>Remember</button>
              <button type="button" className="btn ghost sm" onClick={() => void decide(p, "reject")}>No</button>
            </div>
          ))}
        </div>
      )}
      <Loading error={memory.error} loading={memory.loading} empty={!memory.data} />
      {memory.data?.length === 0 && <div className="card soft">Nothing yet. Tell me something about yourself, or type it above.</div>}
      {(memory.data?.length ?? 0) > 0 && <div className="card list">
        {(memory.data ?? []).map((m) => (
          <div key={m.id} className="list-item" data-testid="memory-item">
            <span className="grow" style={{ overflowWrap: "anywhere" }}>{m.content}</span>
            <button type="button" className="btn icon ghost sm" aria-label={`Edit: ${m.content}`} onClick={() => { setEditing(m.id); setText(m.content); }}><Pencil size={13} /></button>
            <button type="button" className="btn icon ghost sm" aria-label={`Forget: ${m.content}`} onClick={() => void api.deleteMemory(m.id).then(memory.reload)}><Trash2 size={13} /></button>
          </div>
        ))}
      </div>}
    </div>
  );
}
