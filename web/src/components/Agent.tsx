import { useEffect, useRef } from "react";
import { useTexts } from "../context";
import type { Run } from "../types";
import { Result, Steps } from "./Steps";

export function Composer(props: {
  value: string;
  onChange: (value: string) => void;
  onRun: () => void;
  onStop: () => void;
  running: boolean;
  label: string;
  max: number;
  examples?: string[];
  children?: React.ReactNode;
}) {
  const t = useTexts();
  return (
    <form
      className="composer"
      onSubmit={(event) => {
        event.preventDefault();
        props.onRun();
      }}
    >
      {props.examples && (
        <div className="examples">
          <p className="caption">{t.examples}</p>
          {props.examples.map((text) => (
            <button key={text} type="button" onClick={() => props.onChange(text)}>
              {text}
            </button>
          ))}
        </div>
      )}
      <label htmlFor="request">{t.requestLabel}</label>
      <textarea
        id="request"
        rows={3}
        maxLength={props.max}
        placeholder={t.requestHint}
        value={props.value}
        onChange={(event) => props.onChange(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) props.onRun();
        }}
      />
      <div className="controls">
        {props.children}
        <span className="length">
          {props.value.length}/{props.max}
        </span>
        {props.running ? (
          <button type="button" onClick={props.onStop}>
            {t.stop}
          </button>
        ) : (
          <button className="primary" disabled={props.value.trim().length < 3}>
            {props.label}
          </button>
        )}
      </div>
      <p className="privacy">{t.privacy}</p>
    </form>
  );
}

export function Agent(props: {
  runs: Run[];
  running: boolean;
  draft: string;
  onDraft: (value: string) => void;
  onRun: () => void;
  onStop: () => void;
  onAnswer: (id: string, allow: boolean) => void;
  readOnly: boolean;
  onReadOnly: (value: boolean) => void;
  max: number;
}) {
  const t = useTexts();
  const end = useRef<HTMLDivElement>(null);
  const last = props.runs.at(-1);
  useEffect(() => {
    end.current?.scrollIntoView({ block: "nearest" });
  }, [props.runs.length, last?.steps.length, last?.report]);

  return (
    <section className="agent" aria-label={t.chat}>
      <div className="transcript" aria-live="polite">
        {!props.runs.length && <p className="quiet">{t.empty}</p>}
        {props.runs.map((run, i) => (
          <article key={i}>
            <p className="request">
              {run.request}
              {run.readOnly && <span className="tag">{t.viewer}</span>}
            </p>
            <Steps steps={run.steps} onAnswer={props.onAnswer} />
            {run.report ? (
              <Result report={run.report} />
            ) : run.failure ? (
              <p className="problem" role="alert">
                {run.failure}
              </p>
            ) : (
              <p className="thinking">
                {t.thinking} {run.thinking || 1}
              </p>
            )}
          </article>
        ))}
        <div ref={end} />
      </div>
      <Composer
        value={props.draft}
        onChange={props.onDraft}
        onRun={props.onRun}
        onStop={props.onStop}
        running={props.running}
        label={t.run}
        max={props.max}
        examples={props.runs.length ? undefined : t.examplesList}
      >
        <fieldset className="switch" disabled={props.running}>
          <legend>{t.role}</legend>
          {[false, true].map((value) => (
            <label key={String(value)}>
              <input
                type="radio"
                name="role"
                checked={props.readOnly === value}
                onChange={() => props.onReadOnly(value)}
              />
              <span>{value ? t.viewer : t.editor}</span>
            </label>
          ))}
        </fieldset>
      </Composer>
    </section>
  );
}
