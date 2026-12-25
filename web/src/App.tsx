import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, forgetKey, request, savedKey, saveKey, stream } from "./api";
import { diff } from "./changes";
import { Agent } from "./components/Agent";
import { Compare, type Pair } from "./components/Compare";
import { Crm } from "./components/Crm";
import { Landing } from "./components/Landing";
import { Log } from "./components/Log";
import { Mark } from "./components/Mark";
import { Reach } from "./components/Reach";
import { explain, Language } from "./context";
import { texts } from "./i18n";
import type { Change, Config, Locale, Run, Session, State, StreamEvent } from "./types";

type View = "agent" | "compare" | "reach" | "log";
const VIEWS: View[] = ["agent", "compare", "reach", "log"];

const blank = (request: string, readOnly: boolean, toolset: Run["toolset"]): Run => ({
  request,
  readOnly,
  toolset,
  steps: [],
  thinking: 0,
});

/** The next state of a run after one event of the stream. */
function apply(run: Run, event: StreamEvent): Run {
  switch (event.type) {
    case "thinking":
      return { ...run, thinking: event.step };
    case "tool_call":
      return {
        ...run,
        steps: [...run.steps, { kind: "tool", name: event.name, arguments: event.arguments }],
      };
    case "tool_result": {
      const { error, text, ms } = event;
      const at = run.steps.findLastIndex((s) => s.kind === "tool" && !s.result);
      return {
        ...run,
        steps: run.steps.map((s, i) =>
          i === at && s.kind === "tool" ? { ...s, result: { error, text, ms } } : s,
        ),
      };
    }
    case "question":
      return {
        ...run,
        steps: [...run.steps, { kind: "question", id: event.id, message: event.message }],
      };
    case "answer":
      return {
        ...run,
        steps: run.steps.map((s) =>
          s.kind === "question" && s.allowed === undefined ? { ...s, allowed: event.allowed } : s,
        ),
      };
    case "done":
      return { ...run, report: event };
    default:
      return run;
  }
}

export function App() {
  const [locale, setLocale] = useState<Locale>(() =>
    localStorage.getItem("locale") === "ru" ? "ru" : "en",
  );
  const t = texts[locale];
  const [config, setConfig] = useState<Config | null>(null);
  const [state, setState] = useState<State | null>(null);
  const [remaining, setRemaining] = useState(0);
  const [entryError, setEntryError] = useState("");
  const [entering, setEntering] = useState(Boolean(savedKey()));
  const [view, setView] = useState<View>("agent");
  const [pane, setPane] = useState<"chat" | "crm">("chat");
  const [runs, setRuns] = useState<Run[]>([]);
  const [pair, setPair] = useState<Pair | null>(null);
  const [changes, setChanges] = useState<Change[] | null>(null);
  const [draft, setDraft] = useState("");
  const [readOnly, setReadOnly] = useState(false);
  const running = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    document.documentElement.lang = locale;
    localStorage.setItem("locale", locale);
  }, [locale]);
  useEffect(() => {
    fetch("/api/config")
      .then((r) => r.json())
      .then(setConfig, () => undefined);
  }, []);

  const enter = useCallback(async (language: Locale) => {
    setEntering(true);
    try {
      const session = await request<Session>("/api/session", { locale: language });
      setState(session.state);
      setRemaining(session.remaining);
      setEntryError("");
    } catch (error) {
      if (error instanceof ApiError && error.code !== "network") forgetKey();
      setEntryError(explain(texts[language], error));
    }
    setEntering(false);
  }, []);

  const started = useRef(false);
  useEffect(() => {
    if (!started.current && savedKey()) void enter(locale);
    started.current = true;
  }, [enter, locale]);

  const begin = async (
    path: string,
    body: unknown,
    onEvent: (event: StreamEvent) => void,
    onFailure: (text: string) => void,
  ) => {
    running.current = new AbortController();
    setBusy(true);
    try {
      await stream(path, body, running.current.signal, (event) => {
        if (event.type === "limits") setRemaining(event.remaining);
        else if (event.type === "failed") onFailure(t.errors[event.error] ?? t.errors.internal!);
        else onEvent(event);
      });
    } catch (error) {
      onFailure(running.current.signal.aborted ? t.noOutcome : explain(t, error));
    }
    running.current = null;
    setBusy(false);
  };

  const run = () => {
    const text = draft.trim();
    if (busy || text.length < 3 || !state) return;
    const before = state;
    setDraft("");
    setChanges(null);
    setRuns((all) => [...all, blank(text, readOnly, "task")]);
    const update = (change: (run: Run) => Run) =>
      setRuns((all) => all.map((r, i) => (i === all.length - 1 ? change(r) : r)));
    const refresh = async () => {
      const now = await request<State>("/api/state");
      setState(now);
      setChanges(diff(before, now));
    };
    void begin(
      "/api/runs",
      { request: text, read_only: readOnly },
      (event) => {
        update((r) => apply(r, event));
        // Show changes while the agent is still working.
        if (event.type === "tool_result" && !event.error) void refresh().catch(() => undefined);
      },
      (failure) => update((r) => ({ ...r, failure })),
    ).then(() => refresh().catch(() => undefined));
  };

  const compare = () => {
    const text = draft.trim();
    if (busy || text.length < 3) return;
    setPair({ left: blank(text, false, "api"), right: blank(text, false, "task") });
    void begin(
      "/api/compare",
      { request: text },
      (event) =>
        setPair((p) => p && event.side ? { ...p, [event.side]: apply(p[event.side], event) } : p),
      (failure) =>
        setPair(
          (p) =>
            p && {
              left: p.left.report ? p.left : { ...p.left, failure },
              right: p.right.report ? p.right : { ...p.right, failure },
            },
        ),
    );
  };

  const answer = (id: string, allow: boolean) => {
    void request("/api/answer", { question: id, allow }).catch(() => undefined);
  };
  const stop = () => running.current?.abort();

  const reset = async (language: Locale) => {
    stop();
    const fresh = await request<Session>("/api/reset", { locale: language });
    setState(fresh.state);
    setRuns([]);
    setPair(null);
    setChanges(null);
  };
  const switchLanguage = () => {
    const next = locale === "en" ? "ru" : "en";
    setLocale(next);
    // Sample records are in the language of the page. Work already done is kept.
    if (state && !runs.length && !busy) void enter(next);
  };
  const switchTheme = () => {
    const root = document.documentElement;
    const dark =
      root.dataset.theme === "dark" ||
      (!root.dataset.theme && matchMedia("(prefers-color-scheme: dark)").matches);
    root.dataset.theme = dark ? "light" : "dark";
    localStorage.setItem("theme", root.dataset.theme);
  };
  const leave = () => {
    stop();
    forgetKey();
    setState(null);
    setRuns([]);
    setPair(null);
  };

  const max = config?.max_request_chars ?? 500;
  return (
    <Language value={locale}>
      <header className="bar">
        {state && (
          <>
            <p className="product">
              <Mark /> tenant-mcp
            </p>
            <nav>
              {VIEWS.map((name) => (
                <button
                  key={name}
                  aria-current={view === name ? "page" : undefined}
                  onClick={() => setView(name)}
                >
                  {t[name]}
                </button>
              ))}
            </nav>
          </>
        )}
        <div className="tools">
          {state && (
            <>
              <span className="remaining">
                <b>{remaining}</b> {t.runsLeft}
              </span>
              <button
                disabled={busy}
                onClick={() => {
                  if (confirm(t.resetConfirm)) void reset(locale).catch(() => undefined);
                }}
              >
                {t.reset}
              </button>
            </>
          )}
          <button onClick={switchLanguage} disabled={busy} lang={locale === "en" ? "ru" : "en"}>
            {t.language}
          </button>
          <button onClick={switchTheme} aria-label={t.theme} title={t.theme} className="theme">
            <svg viewBox="0 0 20 20" aria-hidden="true">
              <circle cx="10" cy="10" r="7" />
              <path d="M10 3a7 7 0 0 1 0 14z" />
            </svg>
          </button>
          {state && <button onClick={leave}>{t.leave}</button>}
        </div>
      </header>

      {!state ? (
        <Landing
          busy={entering}
          error={entryError}
          onKey={(key) => {
            saveKey(key);
            void enter(locale);
          }}
        />
      ) : view === "agent" ? (
        <main className="desk" data-pane={pane}>
          <div className="panes" role="tablist">
            <button role="tab" aria-selected={pane === "chat"} onClick={() => setPane("chat")}>
              {t.chat}
            </button>
            <button role="tab" aria-selected={pane === "crm"} onClick={() => setPane("crm")}>
              {t.crm}
              {changes && changes.length > 0 && <span className="dot">{changes.length}</span>}
            </button>
          </div>
          <Agent
            runs={runs}
            running={busy}
            draft={draft}
            onDraft={setDraft}
            onRun={run}
            onStop={stop}
            onAnswer={answer}
            readOnly={readOnly}
            onReadOnly={setReadOnly}
            max={max}
          />
          <Crm state={state} changes={changes} running={busy} />
        </main>
      ) : view === "compare" ? (
        <Compare
          pair={pair}
          running={busy}
          draft={draft}
          onDraft={setDraft}
          onRun={compare}
          onStop={stop}
          onAnswer={answer}
          max={max}
        />
      ) : view === "reach" ? (
        <Reach
          onAsk={(text) => {
            setDraft(text);
            setView("agent");
            setPane("chat");
          }}
        />
      ) : (
        <Log />
      )}

      <footer>
        <span>© {new Date().getFullYear()} GhostCorp</span>
        <a href="https://ghostcorp.online">ghostcorp.online</a>
        <a href="https://github.com/GhostCorpTech/tenant-mcp">GitHub</a>
        {config && (
          <span>
            {config.model}, v{config.version}
          </span>
        )}
      </footer>
    </Language>
  );
}
