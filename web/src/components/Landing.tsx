import { type FormEvent, useState } from "react";
import { useTexts } from "../context";
import { Mark } from "./Mark";

export function Landing(props: { onKey: (key: string) => void; error?: string; busy: boolean }) {
  const t = useTexts();
  const [key, setKey] = useState("");
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (key.trim()) props.onKey(key.trim());
  };
  return (
    <main className="landing">
      <section>
        <p className="product">
          <Mark /> tenant-mcp
        </p>
        <h1>{t.tagline}</h1>
        <p className="lead">{t.intro}</p>
        <h2>{t.tryTitle}</h2>
        <ul className="tries">
          {[t.try1, t.try2, t.try3, t.try4].map((text) => (
            <li key={text}>{text}</li>
          ))}
        </ul>
      </section>
      <form className="entry" onSubmit={submit}>
        <h2>{t.keyTitle}</h2>
        <label>
          {t.keyLabel}
          <input
            type="password"
            autoComplete="off"
            spellCheck={false}
            value={key}
            onChange={(event) => setKey(event.target.value)}
            aria-invalid={Boolean(props.error)}
            aria-describedby="key-error"
          />
        </label>
        <p id="key-error" className="problem" role="alert">
          {props.error}
        </p>
        <button className="primary" disabled={props.busy || !key.trim()}>
          {t.enter}
        </button>
        <p>{t.noKey}</p>
        <p className="contacts">
          <a href="mailto:tech@ghostcorp.online">tech@ghostcorp.online</a>
          <a href="https://t.me/GhostCorpTech">Telegram</a>
          <a href="https://github.com/GhostCorpTech/tenant-mcp">GitHub</a>
        </p>
      </form>
    </main>
  );
}
