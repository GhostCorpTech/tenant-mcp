import { useEffect, useState } from "react";
import { request } from "../api";
import { explain, useTexts } from "../context";
import type { AuditEntry } from "../types";

const GOOD = new Set(["ok", "replayed"]);
const WAITING = new Set(["confirmation_requested", "declined"]);

export function Log() {
  const t = useTexts();
  const [entries, setEntries] = useState<AuditEntry[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    request<{ entries: AuditEntry[] }>("/api/audit").then(
      (answer) => setEntries(answer.entries),
      (problem) => setError(explain(t, problem)),
    );
  }, [t]);
  return (
    <main className="page">
      <p className="lead">{t.logIntro}</p>
      {error && <p className="problem">{error}</p>}
      {entries && !entries.length && <p className="quiet">{t.logEmpty}</p>}
      {entries && entries.length > 0 && (
        <div className="scroll" tabIndex={0}>
          <table className="log">
            <thead>
              <tr>
                {t.logColumns.map((title) => (
                  <th key={title}>{title}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {entries.map((e) => (
                <tr key={e.id}>
                  <td>{new Date(e.at).toLocaleTimeString("en-GB")}</td>
                  <td>
                    <code>{e.tool}</code>
                  </td>
                  <td>
                    <span
                      className={
                        GOOD.has(e.outcome)
                          ? "stage won"
                          : WAITING.has(e.outcome)
                            ? "stage negotiation"
                            : "stage lost"
                      }
                    >
                      {e.outcome}
                    </span>
                  </td>
                  <td>
                    {Object.entries(e.details.ids ?? {})
                      .map(([name, ids]) => `${name} ${[ids].flat().join(", ")}`)
                      .join("; ")}
                  </td>
                  <td>{e.details.fields?.join(", ")}</td>
                  <td className="num">{e.duration_ms}</td>
                  <td>
                    <code title={e.trace_id ?? ""}>{e.trace_id?.slice(0, 8)}</code>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </main>
  );
}
