import { useState } from "react";
import { KeyRound } from "lucide-react";
import { api } from "../api";
import { errText, useApi } from "../store";
import { Loading, Panel } from "./Panel";

/** Settings: use a hosted model with your own API key. */
export function Providers({ onChange }: { onChange: () => void }) {
  const list = useApi(() => api.providers(), []);
  const [picked, setPicked] = useState("groq");
  const [key, setKey] = useState("");
  const [url, setUrl] = useState<string | null>(null);
  const [model, setModel] = useState<string | null>(null);
  const [models, setModels] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const data = list.data;
  const p = data?.items.find((i) => i.id === picked);
  const active = data?.items.find((i) => i.id === data.active);

  const run = async (work: () => Promise<string>) => {
    setBusy(true);
    setNote("");
    try {
      setNote(await work());
    } catch (e) {
      setNote(errText(e));
    }
    setBusy(false);
    list.reload();
    onChange();
  };
  const pick = (id: string) => {
    setPicked(id);
    setKey("");
    setUrl(null);
    setModel(null);
    setModels([]);
    setNote("");
  };
  const save = () => run(async () => {
    const r = await api.saveProvider(picked, key, url ?? p?.base_url ?? "");
    setKey("");
    setModels(r.models);
    return `Key works: ${r.models.length} models. Choose one and press Use.`;
  });

  return (
    <Panel title="AI provider (your own key)" icon={<KeyRound size={14} />} testid="providers">
      <Loading error={list.error} loading={list.loading} empty={!data} />
      {p && (
        <div className="col" style={{ gap: 8 }}>
          <p className="soft">
            {active ? `The model on this computer answers first. When it can't, ${active.label} (${active.model}) and your other saved keys take over.` : "Using the model on this computer only."} Whenever a
            hosted provider answers, what you say and what Spideyy reads for you (files, pages, screen text, memories) is sent to that company.
          </p>
          <label className="field"><span>Provider</span>
            <select className="select" value={picked} onChange={(e) => pick(e.target.value)} data-testid="provider-pick">
              {data!.items.map((i) => <option key={i.id} value={i.id}>{i.label}{i.has_key ? " (key saved)" : ""}</option>)}
            </select>
          </label>
          {picked === "custom" && (
            <label className="field"><span>Address</span>
              <input className="input" value={url ?? p.base_url} onChange={(e) => setUrl(e.target.value)} placeholder="https://host/v1" data-testid="provider-url" />
            </label>
          )}
          <label className="field"><span>API key</span>
            <input className="input" type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)}
              placeholder={p.has_key ? "Saved. Leave empty to keep it" : "Paste your key"} data-testid="provider-key" />
          </label>
          {p.key_url && <a className="soft" href={p.key_url} target="_blank" rel="noreferrer">Get a {p.label} key</a>}
          <button type="button" className="btn" disabled={busy || (!key.trim() && !p.has_key)} onClick={() => void save()} data-testid="provider-save">
            {busy ? "Working…" : "Save and check key"}
          </button>
          {p.has_key && (
            <>
              <label className="field"><span>Model</span>
                <input className="input" list="provider-models" value={model ?? p.model} onChange={(e) => setModel(e.target.value)}
                  placeholder="Save the key to see the list, or type a model name" data-testid="provider-model" />
                <datalist id="provider-models">{models.map((m) => <option key={m} value={m} />)}</datalist>
              </label>
              <div className="row between">
                <button type="button" className="btn" disabled={busy || !(model ?? p.model).trim()} data-testid="provider-use"
                  onClick={() => void run(async () => { await api.useProvider(picked, model ?? p.model); return "Switched."; })}>Use this model</button>
                <button type="button" className="btn danger sm" disabled={busy}
                  onClick={() => void run(async () => { await api.forgetProvider(picked); setModels([]); setModel(null); return "Key removed."; })}>Remove key</button>
              </div>
            </>
          )}
          {active && <button type="button" className="btn sm" disabled={busy} onClick={() => void run(async () => { await api.providerOff(); return "Cloud keys are off."; })}>Use only this computer</button>}
          {note && <p className="soft" role="status" data-testid="provider-note">{note}</p>}
        </div>
      )}
    </Panel>
  );
}
