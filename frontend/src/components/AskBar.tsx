import { useEffect, useState } from "react";
import { api } from "../api";
import { voice } from "../store";

/** Why Spideyy may not be answering, and the buttons for a question it asked. */
export function AskBar() {
  const [now, setNow] = useState<Awaited<ReturnType<typeof api.overlay>>>({ offer: null, problem: "" });

  useEffect(() => {
    const load = () => { if (!document.hidden) api.overlay().then(setNow).catch(() => {}); };
    load();
    const id = window.setInterval(load, 3000);
    return () => window.clearInterval(id);
  }, []);

  return (
    <>
      {now.problem && <p className="asst-problem" role="status" data-testid="problem">{now.problem}</p>}
      {now.offer && (
        <div className="asst-offer" data-testid="offer">
          <p>{now.offer.question}</p>
          <div className="asst-chips">
            {now.offer.choices.map((c) => (
              <button key={c} type="button" className="btn sm" onClick={() => { setNow({ ...now, offer: null }); voice.sendText(c); }}>{c}</button>
            ))}
          </div>
        </div>
      )}
    </>
  );
}
