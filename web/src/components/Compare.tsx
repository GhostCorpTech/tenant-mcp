import { useTexts } from "../context";
import type { Run, Side } from "../types";
import { Composer } from "./Agent";
import { ChangeList } from "./Crm";
import { Result, Steps } from "./Steps";

export type Pair = Record<Side, Run>;

export function Compare(props: {
  pair: Pair | null;
  running: boolean;
  draft: string;
  onDraft: (value: string) => void;
  onRun: () => void;
  onStop: () => void;
  onAnswer: (id: string, allow: boolean) => void;
  max: number;
}) {
  const t = useTexts();
  return (
    <main className="page">
      <p className="lead">{t.compareIntro}</p>
      <Composer
        value={props.draft}
        onChange={props.onDraft}
        onRun={props.onRun}
        onStop={props.onStop}
        running={props.running}
        label={t.compareRun}
        max={props.max}
        examples={props.pair ? undefined : t.examplesList.slice(0, 3)}
      />
      {props.pair && (
        <div className="pair">
          {(["left", "right"] as const).map((side) => {
            const run = props.pair![side];
            return (
              <section key={side}>
                <h2>{t[side]}</h2>
                {run.report ? (
                  <>
                    <Result report={run.report} />
                    <p className="caption">{t.compareChanges}</p>
                    <ChangeList changes={run.report.changes ?? []} />
                  </>
                ) : run.failure ? (
                  <p className="problem">{run.failure}</p>
                ) : (
                  <p className="thinking">
                    {t.thinking} {run.thinking || 1}
                  </p>
                )}
                <Steps steps={run.steps} onAnswer={props.onAnswer} />
              </section>
            );
          })}
        </div>
      )}
    </main>
  );
}
