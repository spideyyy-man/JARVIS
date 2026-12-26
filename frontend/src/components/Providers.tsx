import { useEffect, useState } from "react";
import { ExternalLink, Laptop, Plug, Zap } from "lucide-react";
import { api } from "../api";
import type { AiMode, Provider, ProviderList } from "../api";
import { errText, useApi } from "../store";
import { Loading, Panel } from "./Panel";

const MODES: [AiMode, string, string][] = [
  ["auto", "Automatic", "This computer takes everyday questions while its model is awake. The best key takes big jobs, and everything while it sleeps."],
  ["cloud", "Fastest", "Your keys answer first. This computer steps in when they can't."],
  ["local", "This computer first", "Your keys only help when the model here fails. More private, slower."],
  ["off", "Only this computer", "Nothing is ever sent to an AI company."],
];
// the makers' own colours, so a service is found by a glance
const COLORS: Record<string, string> = {
  groq: "#f55036", cerebras: "#ff7a45", google: "#6ea0ff", nvidia: "#86c814", openrouter: "#a99cff", mistral: "#ffa31a", zai: "#7fd4ff", cohere: "#ff9f8a",
  sambanova: "#ff8f3d", huggingface: "#ffd21e", dahl: "#5fd6b4", deepseek: "#7c93ff", moonshot: "#c9d4ff", together: "#58b8ff", xai: "#d5dbea", openai: "#74d6b8", anthropic: "#e8a283", custom: "#93a4e0",
};

function Mark({ id, label }: { id: string; label: string }) {
  return (
    <span className="ai-mark" aria-hidden="true" style={{ background: COLORS[id] ?? "var(--line-strong)" }}>
      {id === "openai_compat" ? <Laptop size={18} /> : id === "offline" ? <Zap size={18} /> : label.slice(0, 2)}
    </span>
  );
}

const minutes = (s: number) => (s >= 5400 ? `${Math.round(s / 3600)} h` : `${Math.max(1, Math.round(s / 60))} min`);

/** Who would answer now, first to last. */
function Line({ data, big }: { data: ProviderList; big: boolean }) {
  return (
    <ol className="ai-line" data-testid="ai-line">
      {(big ? data.line.big : data.line.quick).map((id, n) => {
        const p = data.items.find((i) => i.id === id);
        const label = p?.label ?? (id === "openai_compat" ? "This computer" : "Built-in commands");
        const facts = p
          ? [p.model, p.ms ? `starts in ${(p.ms / 1000).toFixed(1)} s` : "", p.per_day ? `${p.today} of about ${p.per_day.toLocaleString("en-IN")} today` : p.today ? `${p.today} today` : ""]
          : id === "openai_compat" ? [data.local?.model ?? "", data.local?.loaded ? "awake" : "asleep, needs about a minute to wake"] : ["Timers, apps, volume and other fixed commands"];
        return (
          <li key={id}>
            <Mark id={id} label={label} />
            <div className="grow">
              <b>{label}</b>
              <small>{facts.filter(Boolean).join(", ")}</small>
              {p?.problem && <small className="ai-problem">{p.problem}{p.rest > 0 && ` Next try in ${minutes(p.rest)}.`}</small>}
            </div>
            {n === 0 && <span className="badge green">Answers first</span>}
          </li>
        );
      })}
    </ol>
  );
}

/** Settings: which AI answers, and the keys of the services it can choose from. */
export function Providers({ onChange }: { onChange: () => void }) {
  const list = useApi(() => api.providers(), []);
  const [big, setBig] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [pasted, setPasted] = useState("");
  const [key, setKey] = useState("");
  const [url, setUrl] = useState<string | null>(null);
  const [model, setModel] = useState<string | null>(null);
  const [models, setModels] = useState<string[]>([]);
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState<{ id: string; text: string; bad?: boolean } | null>(null);
  const data = list.data;
  const openHasKey = !!data?.items.find((i) => i.id === open)?.has_key;

  useEffect(() => {
    if (!open || !openHasKey) return;
    let gone = false;
    api.providerModels(open).then((r) => { if (!gone) setModels(r.models); }).catch(() => undefined); // the name can still be typed
    return () => { gone = true; };
  }, [open, openHasKey]);

  const run = async (id: string, work: () => Promise<string>) => {
    setBusy(id);
    setNote(null);
    try {
      setNote({ id, text: await work() });
    } catch (e) {
      setNote({ id, text: errText(e), bad: true });
    }
    setBusy("");
    list.reload();
    onChange();
  };
  const show = (id: string | null) => {
    setOpen(id);
    setKey(id && !match ? pasted.trim() : ""); // a key nobody recognised goes to the service the user picks
    setUrl(null);
    setModel(null);
    setModels([]);
    setNote(null);
  };
  const connect = (id: string, value: string, base = "") => run(id, async () => {
    const r = await api.connectProvider(id, value, base);
    setKey("");
    setPasted("");
    setModel(null);
    setOpen(r.model ? null : id);
    return r.note;
  });
  const keyPage = (p: Provider) => {
    if (open !== p.id) show(p.id);
    api.openKeyPage(p.id).catch(() => window.open(p.key_url, "_blank", "noreferrer"));
  };

  const match = data?.items.find((i) => i.prefix.some((x) => pasted.trim().startsWith(x) && pasted.trim().length > x.length + 8));
  const says = (id: string) => note?.id === id && <p className={note.bad ? "error-text" : "ai-ok"} role={note.bad ? "alert" : "status"} data-testid="provider-note">{note.text}</p>;

  const card = (p: Provider) => {
    const isOpen = open === p.id;
    return (
      <li key={p.id} className={`ai-card${isOpen ? " open" : ""}`} data-testid="ai-card" data-provider={p.id}>
        <div className="ai-top">
          <Mark id={p.id} label={p.label} />
          <div className="grow">
            <h4>{p.label}</h4>
            <small>{p.has_key ? p.model || "No model chosen yet" : p.about}</small>
          </div>
          {p.has_key && data!.first === p.id && <span className="badge cyan">Tried first</span>}
        </div>
        {!p.has_key && p.cost && <small className={p.free ? "ai-free" : "dim"}>{p.cost}</small>}
        {p.learns && <small>May use free requests to train its models</small>}
        {p.has_key && p.problem && <small className="ai-problem">{p.problem}{p.rest > 0 && ` Next try in ${minutes(p.rest)}.`}</small>}
        {isOpen && (
          <form className="col" onSubmit={(e) => { e.preventDefault(); void connect(p.id, key, url ?? p.base_url); }}>
            {p.id === "custom" && (
              <label className="field"><span>Address</span>
                <input className="input" value={url ?? p.base_url} onChange={(e) => setUrl(e.target.value)} placeholder="https://host/v1" data-testid="provider-url" />
              </label>
            )}
            {p.has_key && (
              <label className="field"><span>Model</span>
                <span className="row">
                  <input className="input" list="provider-models" value={model ?? p.model} onChange={(e) => setModel(e.target.value)} placeholder="Choose or type a name" data-testid="provider-model" />
                  <datalist id="provider-models">{models.map((m) => <option key={m} value={m} />)}</datalist>
                  <button type="button" className="btn" disabled={!!busy || !model?.trim() || model === p.model} data-testid="provider-use"
                    onClick={() => void run(p.id, async () => { await api.useProvider(p.id, model!); setModel(null); return "It answered a test and is in use."; })}>Use model</button>
                </span>
              </label>
            )}
            <label className="field"><span>{p.has_key ? "Replace the key" : "API key"}</span>
              <span className="row">
                <input className="input" type="password" autoComplete="off" autoFocus={!p.has_key} value={key} onChange={(e) => setKey(e.target.value)} placeholder={`Paste your ${p.label} key`} data-testid="provider-key" />
                <button className="btn primary" disabled={!!busy || !key.trim()} data-testid="provider-save">{busy === p.id ? "Testing…" : p.has_key ? "Replace" : "Connect"}</button>
              </span>
            </label>
            {p.has_key && (
              <div className="row wrap">
                <button type="button" className="btn sm" aria-pressed={data!.first === p.id} disabled={!!busy}
                  onClick={() => void run(p.id, async () => { const on = data!.first !== p.id; await api.chooseProvider({ first: on ? p.id : "" }); return on ? "It is now tried before your other keys." : "Spideyy picks the order again."; })}>
                  {data!.first === p.id ? "Let Spideyy pick the order" : "Try this key first"}
                </button>
                <button type="button" className="btn danger sm" disabled={!!busy}
                  onClick={() => void run(p.id, async () => { await api.forgetProvider(p.id); setOpen(null); return "Key removed from this computer."; })}>Remove key</button>
              </div>
            )}
          </form>
        )}
        {says(p.id)}
        <div className="ai-actions">
          {p.key_url && <a className="btn sm" href={p.key_url} target="_blank" rel="noreferrer" data-testid="key-page" onClick={(e) => { e.preventDefault(); keyPage(p); }}><ExternalLink size={13} /> {p.has_key ? "Your keys" : "Get a key"}</a>}
          <button type="button" className={`btn sm${p.has_key || isOpen ? "" : " primary"}`} aria-expanded={isOpen} onClick={() => show(isOpen ? null : p.id)} data-testid="ai-open">
            {isOpen ? "Close" : p.has_key ? "Manage" : "Connect"}
          </button>
        </div>
      </li>
    );
  };
  const groups: [string, Provider[]][] = data
    ? [["Connected", data.items.filter((i) => i.has_key)], ["Free to start", data.items.filter((i) => !i.has_key && i.free)], ["Paid, or a small free credit", data.items.filter((i) => !i.has_key && !i.free)]]
    : [];

  return (
    <>
      <Panel title="Who answers" icon={<Zap size={14} />} testid="ai-order">
        <Loading error={list.error} loading={list.loading} empty={!data} />
        {data && (
          <>
            <div className="ai-modes" role="radiogroup" aria-label="Who answers">
              {MODES.map(([id, name, about]) => (
                <label key={id} className={data.mode === id ? "on" : ""}>
                  <input type="radio" name="ai-mode" checked={data.mode === id} disabled={!!busy} data-testid={`ai-mode-${id}`}
                    onChange={() => void run("mode", async () => { await api.chooseProvider({ mode: id }); return ""; })} />
                  <span><b>{name}</b><small>{about}</small></span>
                </label>
              ))}
            </div>
            {note?.bad && says("mode")}
            <div className="row between wrap ai-line-head">
              <h3>Right now, in this order</h3>
              <div className="seg" role="group" aria-label="Kind of request">
                <button type="button" className={big ? "" : "on"} aria-pressed={!big} onClick={() => setBig(false)}>Everyday question</button>
                <button type="button" className={big ? "on" : ""} aria-pressed={big} onClick={() => setBig(true)}>Big job</button>
              </div>
            </div>
            <Line data={data} big={big} />
            <p className="soft">
              Free keys go before paid ones, then the fastest, measured on this computer. A big job (writing, explaining, code, long requests) prefers the strongest model.
              An AI that fails or runs out rests while the next one takes over.
            </p>
            {data.mode !== "off" && data.items.some((i) => i.has_key) && (
              <p className="soft">When a connected AI answers, your words and what Spideyy reads for you (files, pages, screen text, memories) go to that company.</p>
            )}
          </>
        )}
      </Panel>
      <Panel title="Connect an AI" icon={<Plug size={14} />} testid="providers">
        {data && (
          <>
            <form className="ai-paste" onSubmit={(e) => { e.preventDefault(); if (match) void connect(match.id, pasted); }}>
              <label htmlFor="ai-paste">Paste any API key. Spideyy finds the service, tests the key and picks a model.</label>
              <div className="row">
                <input id="ai-paste" className="input" type="password" autoComplete="off" value={pasted} onChange={(e) => setPasted(e.target.value)} placeholder="gsk_…, AIza…, sk-or-…" data-testid="ai-paste" />
                <button className="btn primary" disabled={!match || !!busy} data-testid="ai-paste-go">{busy && busy === match?.id ? "Testing…" : match ? `Connect ${match.label}` : "Connect"}</button>
              </div>
              {pasted.trim().length > 8 && !match && <small role="status">This key doesn't show which service it is from. Press Connect on its card below.</small>}
              <small>Keys stay in Windows' own password store on this computer.</small>
            </form>
            {groups.filter(([, items]) => items.length).map(([name, items]) => (
              <section key={name}>
                <h3>{name}</h3>
                <ul className="ai-cards">{items.map(card)}</ul>
              </section>
            ))}
          </>
        )}
      </Panel>
    </>
  );
}
