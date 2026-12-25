import type { Change, Row, State, Table } from "./types";

/** What happened to the records between two snapshots. */
export function diff(before: State, after: State): Change[] {
  const out: Change[] = [];
  for (const table of Object.keys(after) as Table[]) {
    const old = new Map(before[table].map((row) => [row.id, row]));
    const now = new Set<number>();
    for (const row of after[table]) {
      now.add(row.id);
      const previous = old.get(row.id);
      if (!previous) out.push({ table, id: row.id, action: "created", record: row });
      else if (previous.updated_at !== row.updated_at) {
        const fields = Object.fromEntries(
          Object.entries(row).filter(([k, v]) => k !== "updated_at" && v !== previous[k]),
        );
        if (Object.keys(fields).length)
          out.push({ table, id: row.id, action: "updated", record: row, fields });
      }
    }
    for (const [id, record] of old)
      if (!now.has(id)) out.push({ table, id, action: "deleted", record });
  }
  return out;
}

export function label(table: Table, row: Row): string {
  if (table === "contacts") return `${row.first_name} ${row.last_name}`.trim();
  if (table === "notes") return String(row.body);
  return String(row.name ?? row.title);
}

/** What a task or a note is attached to, by name. */
export function target(state: State, row: Row): string | undefined {
  const find = (table: Table, id: unknown) => {
    const found = state[table].find((r) => r.id === id);
    return found ? label(table, found) : undefined;
  };
  return (
    find("deals", row.deal_id) ??
    find("contacts", row.contact_id) ??
    find("companies", row.company_id)
  );
}
