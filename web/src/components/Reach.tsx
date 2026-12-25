import { useState } from "react";
import { request } from "../api";
import { explain, useTexts } from "../context";
import type { Reach as Probe } from "../types";

export function Reach(props: { onAsk: (text: string) => void }) {
  const t = useTexts();
  const [probe, setProbe] = useState<Probe | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const attempt = async (action: "read" | "change" | "delete") => {
    setBusy(true);
    setError("");
    try {
      setProbe(await request<Probe>("/api/reach", { action }));
    } catch (problem) {
      setError(explain(t, problem));
    }
    setBusy(false);
  };
  const id = probe && String(probe.answers.foreign.id);
  return (
    <main className="page narrow">
      <p className="lead">{id ? t.reachIntro.replace("{id}", id) : t.reachIntroStart}</p>
      <div className="buttons">
        {(["read", "change", "delete"] as const).map((action) => (
          <button key={action} disabled={busy} onClick={() => attempt(action)}>
            {t.reachActions[action]}
          </button>
        ))}
        {id && (
          <button onClick={() => props.onAsk(t.reachPrompt.replace("{id}", id))}>
            {t.reachAgent}
          </button>
        )}
      </div>
      {error && <p className="problem">{error}</p>}
      {probe && (
        <>
          <h2>{t.reachAnswer}</h2>
          <dl className="answers">
            {(["foreign", "missing"] as const).map((name) => (
              <div key={name}>
                <dt>{name === "foreign" ? t.reachForeign : t.reachMissing}</dt>
                <dd>
                  <code>
                    {probe.tool}(deal_id={probe.answers[name].id})
                  </code>
                  <code className="reply">{probe.answers[name].text}</code>
                </dd>
              </div>
            ))}
          </dl>
          <p>{t.reachSame}</p>
          <h2>{t.reachLines}</h2>
          <table className="lines">
            <tbody>
              <tr>
                <td>{t.lineExists}</td>
                <td>{probe.exists ? t.exists : "0"}</td>
              </tr>
              <tr>
                <td>{t.lineFilter}</td>
                <td>
                  {probe.with_filter_only} {t.rows}
                </td>
              </tr>
              <tr>
                <td>{t.lineRls}</td>
                <td>
                  {probe.with_rls_only} {t.rows}
                </td>
              </tr>
            </tbody>
          </table>
        </>
      )}
    </main>
  );
}
