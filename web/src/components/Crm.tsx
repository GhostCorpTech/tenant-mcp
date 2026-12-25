import { useContext, useEffect, useMemo, useState } from "react";
import { label, target } from "../changes";
import { Language, useTexts } from "../context";
import type { Change, Row, State, Table } from "../types";

const TABLES: Table[] = ["deals", "tasks", "companies", "contacts", "notes"];

const ATTACHED = new Set<Table>(["tasks", "notes", "deals"]);

export function ChangeList(props: { changes: Change[]; state?: State; limit?: number }) {
  const { changes, state, limit = 8 } = props;
  const t = useTexts();
  if (!changes.length) return <p className="quiet">{t.noChanges}</p>;
  return (
    <ul className="changes">
      {changes.slice(0, limit).map((change) => (
        <li key={`${change.table}${change.id}`} className={change.action}>
          <span className="tag">{t.actions[change.action]}</span>
          <span>
            {t.tables[change.table]}: {label(change.table, change.record)}
            {change.action === "created" && ATTACHED.has(change.table) && (
              <small> · {change.about ?? (state && target(state, change.record))}</small>
            )}
            {change.fields && (
              <small>
                {" "}
                {Object.entries(change.fields)
                  .map(([name, value]) => `${name} → ${String(value)}`)
                  .join(", ")}
              </small>
            )}
          </span>
        </li>
      ))}
      {changes.length > limit && (
        <li className="quiet">{t.more.replace("{n}", String(changes.length - limit))}</li>
      )}
    </ul>
  );
}

export function Crm(props: { state: State; changes: Change[] | null; running: boolean }) {
  const t = useTexts();
  const locale = useContext(Language);
  const [table, setTable] = useState<Table>("deals");
  const { state, changes } = props;

  const companies = useMemo(
    () => new Map(state.companies.map((row) => [row.id, label("companies", row)])),
    [state],
  );
  const touched = new Map(changes?.map((c) => [`${c.table}${c.id}`, c]));
  const counts = new Map<Table, number>();
  for (const change of changes ?? [])
    counts.set(change.table, (counts.get(change.table) ?? 0) + 1);

  // Go where the changes are, unless the open table has some of them.
  const busiest = [...counts].sort((a, b) => b[1] - a[1])[0]?.[0];
  useEffect(() => {
    if (busiest) setTable((open) => (counts.has(open) ? open : busiest));
  }, [busiest, changes]);

  const date = (value: unknown) =>
    value
      ? new Date(`${value}T00:00:00`).toLocaleDateString(locale === "ru" ? "ru-RU" : "en-GB", {
          day: "numeric",
          month: "short",
          year: "2-digit",
        })
      : "";
  const money = (value: unknown) =>
    Number(value).toLocaleString(locale === "ru" ? "ru-RU" : "en-GB");
  const now = new Date();
  const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  const c = t.columns;
  const views: Record<Table, [string, (row: Row) => React.ReactNode, string?][]> = {
    deals: [
      ["№", (r) => r.id, "id"],
      [c.title, (r) => String(r.title), "main"],
      [c.company, (r) => companies.get(r.company_id as number)],
      [c.amount, (r) => money(r.amount), "num"],
      [
        c.stage,
        (r) => (
          <span className={`stage ${r.stage}`}>{t.stages[r.stage as keyof typeof t.stages]}</span>
        ),
      ],
      [c.close_date, (r) => date(r.close_date)],
    ],
    tasks: [
      ["№", (r) => r.id, "id"],
      [c.title, (r) => String(r.title), "main"],
      [c.target, (r) => target(state, r)],
      [c.due_date, (r) => date(r.due_date)],
      [
        c.done,
        (r) =>
          r.done ? (
            <span className="stage won">{t.finished}</span>
          ) : r.due_date && String(r.due_date) < today ? (
            <span className="stage lost">{t.overdue}</span>
          ) : (
            <span className="stage">{t.open}</span>
          ),
      ],
    ],
    companies: [
      ["№", (r) => r.id, "id"],
      [c.name, (r) => String(r.name), "main"],
      [c.industry, (r) => String(r.industry ?? "")],
      [c.city, (r) => String(r.city ?? "")],
    ],
    contacts: [
      ["№", (r) => r.id, "id"],
      [c.person, (r) => label("contacts", r), "main"],
      [c.company, (r) => companies.get(r.company_id as number)],
      [c.position, (r) => String(r.position ?? "")],
      [c.phone, (r) => String(r.phone ?? "")],
    ],
    notes: [
      ["№", (r) => r.id, "id"],
      [c.body, (r) => String(r.body), "main"],
      [c.target, (r) => target(state, r)],
    ],
  };
  // The records a run touched come first, otherwise a change on row 38 goes unnoticed.
  const rows = [...state[table]].sort(
    (a, b) =>
      Number(touched.has(`${table}${b.id}`)) - Number(touched.has(`${table}${a.id}`)) ||
      a.id - b.id,
  );

  return (
    <section className="crm" aria-label={t.crm}>
      {changes && (changes.length > 0 || !props.running) && (
        <div className="lastrun" aria-live="polite">
          <p className="caption">{changes.length ? t.changed : t.nothingChanged}</p>
          {changes.length > 0 && <ChangeList changes={changes} state={state} limit={4} />}
        </div>
      )}
      <div className="tabs" role="tablist">
        {TABLES.map((name) => (
          <button
            key={name}
            role="tab"
            aria-selected={table === name}
            onClick={() => setTable(name)}
          >
            {t.tables[name]} <span className="count">{state[name].length}</span>
            {counts.has(name) && <span className="dot">{counts.get(name)}</span>}
          </button>
        ))}
      </div>
      <div className="scroll" tabIndex={0} role="tabpanel" aria-label={t.tables[table]}>
        <table>
          <thead>
            <tr>
              {views[table].map(([title, , kind]) => (
                <th key={title} className={kind}>
                  {title}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.id} className={touched.get(`${table}${row.id}`)?.action}>
                {views[table].map(([title, cell, kind]) => (
                  <td key={title} className={kind}>
                    {cell(row)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
