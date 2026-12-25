import { useTexts } from "../context";
import type { Report, Run, Step } from "../types";

function short(value: unknown): string {
  const text = typeof value === "string" ? value : JSON.stringify(value);
  return text.length > 48 ? `${text.slice(0, 47)}…` : text;
}

function pretty(text: string): string {
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    return text;
  }
}

export function Steps(props: { steps: Step[]; onAnswer?: (id: string, allow: boolean) => void }) {
  const t = useTexts();
  return (
    <ol className="steps">
      {props.steps.map((step, i) =>
        step.kind === "tool" ? (
          <li key={i} className={step.result?.error ? "tool bad" : "tool"}>
            <details>
              <summary>
                <code className="name">{step.name}</code>
                <span className="given">
                  {Object.entries(step.arguments)
                    .filter(([, value]) => value !== null)
                    .map(([name, value]) => (
                      <span key={name}>
                        {name} <b>{short(value)}</b>
                      </span>
                    ))}
                </span>
                <span className="ms">{step.result ? `${step.result.ms} ms` : "…"}</span>
              </summary>
              <p className="caption">{t.arguments}</p>
              <pre>{JSON.stringify(step.arguments, null, 2)}</pre>
              {step.result && (
                <>
                  <p className="caption">{t.answer}</p>
                  <pre>{pretty(step.result.text)}</pre>
                </>
              )}
            </details>
            {step.result?.error && <p className="problem">{step.result.text}</p>}
          </li>
        ) : (
          <li key={i} className="question">
            <p className="caption">{t.asks}</p>
            <p>{step.message}</p>
            {step.allowed === undefined ? (
              <div className="buttons">
                <button className="primary" onClick={() => props.onAnswer?.(step.id, true)}>
                  {t.approve}
                </button>
                <button onClick={() => props.onAnswer?.(step.id, false)}>{t.decline}</button>
              </div>
            ) : (
              <p className={step.allowed ? "verdict" : "verdict no"}>
                {step.allowed ? t.approved : t.declined}
              </p>
            )}
          </li>
        ),
      )}
    </ol>
  );
}

export function Result({ report }: { report: Report }) {
  const t = useTexts();
  if (report.error) {
    return (
      <p className="problem" role="alert">
        {t.errors[report.error] ?? t.errors.internal} {t.diagnostic}: {report.diagnostic_id}
      </p>
    );
  }
  const cost = report.cost_usd === null ? t.unknown : `$${report.cost_usd.toFixed(5)}`;
  return (
    <div className={`result ${report.outcome ?? "none"}`}>
      <p className="outcome">{report.outcome ? t.outcomes[report.outcome] : t.noOutcome}</p>
      <p>{report.out_of_steps ? t.outOfSteps : report.message}</p>
      <p className="facts">
        {report.tool_calls} {t.calls} · {report.seconds} {t.seconds} ·{" "}
        {(report.input_tokens + report.output_tokens).toLocaleString("en-US").replaceAll(",", " ")}{" "}
        {t.tokens} · {cost} · {report.models.join(", ")}
      </p>
    </div>
  );
}

/** Not shown while the server waits for the person: nobody is thinking then. */
export function Thinking({ run }: { run: Run }) {
  const t = useTexts();
  const last = run.steps.at(-1);
  if (last?.kind === "question" && last.allowed === undefined) return null;
  return (
    <p className="thinking">
      {t.thinking} {run.thinking || 1}
    </p>
  );
}
