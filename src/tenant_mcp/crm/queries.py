"""Read queries that join several record types, for tools that answer a whole question at once."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from typing import Any, Literal, LiteralString

from psycopg import sql

from tenant_mcp.crm.store import CLOSED_STAGES, MAX_LIMIT, Crm, Entity, Record, _like, _record

_DEAL_ORDER: dict[str, LiteralString] = {
    "close_date": "d.close_date NULLS LAST",
    "largest": "d.amount DESC",
    "smallest": "d.amount",
}


class CrmQueries(Crm):
    def _words(self, text: str, columns: Sequence[str], params: list[Any]) -> sql.Composed:
        """Every word matches at least one of the columns."""
        clauses = []
        for word in text.split() or [text]:
            clauses.append(
                sql.SQL("({})").format(
                    sql.SQL(" OR ").join(sql.SQL(f"{c} ILIKE %s") for c in columns)
                )
            )
            params.extend([_like(word)] * len(columns))
        return sql.SQL(" AND ").join(clauses)

    async def find_customers(
        self,
        text: str | None = None,
        *,
        city: str | None = None,
        industry: str | None = None,
        limit: int = 30,
    ) -> Record:
        """Companies by name, city or industry and people by name, email or phone, together."""
        params: list[Any] = [list(CLOSED_STAGES)]
        where = [self._scope("c")]
        for value, column in ((text, "c.name"), (city, "c.city"), (industry, "c.industry")):
            if value:
                where.append(self._words(value, [column], params))
        companies = await self._rows(
            sql.SQL(
                "SELECT c.id, c.name, c.industry, c.city, o.open_deals, o.open_amount, w.people "
                "FROM crm.companies c "
                "CROSS JOIN LATERAL (SELECT count(*) AS open_deals, "
                "  coalesce(sum(d.amount), 0) AS open_amount FROM crm.deals d "
                "  WHERE d.company_id = c.id AND {} AND d.stage::text <> ALL(%s)) o "
                "CROSS JOIN LATERAL (SELECT coalesce(jsonb_agg(jsonb_build_object('id', p.id, "
                "  'name', concat_ws(' ', p.first_name, p.last_name), 'position', p.position) "
                "  ORDER BY p.id), '[]') AS people FROM crm.contacts p "
                "  WHERE p.company_id = c.id AND {}) w "
                "WHERE {} ORDER BY c.name LIMIT %s"
            ).format(self._scope("d"), self._scope("p"), sql.SQL(" AND ").join(where)),
            [*params, limit],
        )
        contacts: list[Record] = []
        if text and not city and not industry:
            params = []
            columns = ["p.first_name", "p.last_name", "p.email", "p.phone"]
            person = self._words(text, columns, params)
            contacts = await self._rows(
                sql.SQL(
                    "SELECT p.id, p.first_name, p.last_name, p.position, p.email, p.phone, "
                    "       p.company_id, c.name AS company_name "
                    "FROM crm.contacts p "
                    "LEFT JOIN crm.companies c ON c.id = p.company_id AND {} "
                    "WHERE {} AND {} ORDER BY p.last_name, p.first_name, p.id LIMIT %s"
                ).format(self._scope("c"), self._scope("p"), person),
                [*params, limit],
            )
        return {
            "companies": [_record(row) for row in companies],
            "contacts": [_record(row) for row in contacts],
        }

    async def dependents(self, entity: Entity, ids: Sequence[int]) -> dict[str, int]:
        """How many other records disappear together with these."""
        if entity in ("task", "note"):
            return {}
        params: dict[str, Any] = {"ids": list(ids)}
        contacts = sql.SQL(
            "SELECT p.id FROM crm.contacts p WHERE {} AND (p.company_id = ANY(%(ids)s))"
        ).format(self._scope("p"))
        deals = sql.SQL(
            "SELECT d.id FROM crm.deals d WHERE {} AND (d.company_id = ANY(%(ids)s))"
        ).format(self._scope("d"))
        given = sql.SQL("SELECT unnest(%(ids)s::bigint[]) AS id").format()
        nothing = sql.SQL("SELECT NULL::bigint AS id WHERE false").format()
        rows = await self._rows(
            sql.SQL(
                "WITH people AS ({people}), sales AS ({sales}) SELECT "
                "(SELECT count(*) FROM people) AS contact, (SELECT count(*) FROM sales) AS deal, "
                "(SELECT count(*) FROM crm.tasks k WHERE {k} AND (k.deal_id IN (TABLE sales) "
                "   OR k.contact_id IN (TABLE people))) AS task, "
                "(SELECT count(*) FROM crm.notes n WHERE {n} AND (n.deal_id IN (TABLE sales) "
                "   OR n.contact_id IN (TABLE people) "
                "   OR (%(company)s AND n.company_id = ANY(%(ids)s)))) AS note"
            ).format(
                people={"company": contacts, "contact": given}.get(entity, nothing),
                sales={"company": deals, "deal": given}.get(entity, nothing),
                k=self._scope("k"),
                n=self._scope("n"),
            ),
            {**params, "company": entity == "company"},
        )
        return {kind: n for kind, n in rows[0].items() if kind != entity}

    async def customer_card(self, company_id: int) -> Record:
        """One company with its people, deals, open tasks and latest notes."""
        company = await self.get("company", company_id)
        contacts = (await self.find("contact", filters={"company_id": company_id}, limit=50)).items
        deals = (await self.search_deals(company_id=company_id, only_open=False, limit=50))["deals"]
        tasks = (await self.search_tasks(company_id=company_id, limit=50))["tasks"]
        notes = await self._rows(
            sql.SQL(
                "SELECT n.id, n.body, n.company_id, n.contact_id, n.deal_id, n.created_at "
                "FROM crm.notes n "
                "LEFT JOIN crm.contacts p ON p.id = n.contact_id AND {} "
                "LEFT JOIN crm.deals d ON d.id = n.deal_id AND {} "
                "WHERE {} AND %s IN (n.company_id, p.company_id, d.company_id) "
                "ORDER BY n.id DESC LIMIT 20"
            ).format(self._scope("p"), self._scope("d"), self._scope("n")),
            [company_id],
        )
        return {
            "company": company,
            "contacts": contacts,
            "deals": deals,
            "open_tasks": tasks,
            "notes": [_record(row) for row in notes],
        }

    async def search_deals(
        self,
        *,
        text: str | None = None,
        company_id: int | None = None,
        stages: Sequence[str] | None = None,
        only_open: bool = True,
        min_amount: float | None = None,
        max_amount: float | None = None,
        close_from: dt.date | None = None,
        close_to: dt.date | None = None,
        without_open_tasks: bool = False,
        sort: Literal["close_date", "largest", "smallest"] = "close_date",
        limit: int = 50,
    ) -> Record:
        """Deals with their customer and task counters, plus totals over all matches."""
        where = [self._scope("d")]
        params: list[Any] = []
        if text:
            where.append(self._words(text, ["d.title", "c.name"], params))
        simple: list[tuple[str, Any]] = [
            ("d.company_id = %s", company_id),
            ("d.stage::text = ANY(%s)", list(stages) if stages else None),
            ("d.stage::text <> ALL(%s)", list(CLOSED_STAGES) if only_open and not stages else None),
            ("d.amount >= %s", min_amount),
            ("d.amount <= %s", max_amount),
            ("d.close_date >= %s", close_from),
            ("d.close_date <= %s", close_to),
        ]
        for clause, value in simple:
            if value is not None:
                where.append(sql.SQL(clause).format())
                params.append(value)
        if without_open_tasks:
            where.append(sql.SQL("t.open_tasks = 0").format())
        rows = await self._rows(
            sql.SQL(
                "SELECT d.id, d.title, d.stage, d.amount, d.close_date, d.company_id, "
                "       c.name AS company_name, d.contact_id, "
                "       nullif(concat_ws(' ', p.first_name, p.last_name), '') AS contact_name, "
                "       t.open_tasks, t.next_task_due, "
                "       count(*) OVER () AS total_rows, sum(d.amount) OVER () AS total_amount "
                "FROM crm.deals d "
                "LEFT JOIN crm.companies c ON c.id = d.company_id AND {} "
                "LEFT JOIN crm.contacts p ON p.id = d.contact_id AND {} "
                "CROSS JOIN LATERAL (SELECT count(*) AS open_tasks, min(k.due_date) AS "
                "  next_task_due FROM crm.tasks k WHERE k.deal_id = d.id AND NOT k.done AND {}) t "
                "WHERE {} ORDER BY {}, d.id LIMIT %s"
            ).format(
                self._scope("c"),
                self._scope("p"),
                self._scope("k"),
                sql.SQL(" AND ").join(where),
                sql.SQL(_DEAL_ORDER[sort]),
            ),
            [*params, max(1, min(limit, MAX_LIMIT))],
        )
        head = _record(rows[0]) if rows else {}
        return {
            "total": rows[0]["total_rows"] if rows else 0,
            "total_amount": head.get("total_amount", 0),
            "deals": [
                {k: v for k, v in _record(row).items() if k != "total_amount"} for row in rows
            ],
        }

    async def search_tasks(
        self,
        *,
        text: str | None = None,
        company_id: int | None = None,
        deal_id: int | None = None,
        contact_id: int | None = None,
        due_from: dt.date | None = None,
        due_to: dt.date | None = None,
        done: bool | None = False,
        limit: int = 50,
    ) -> Record:
        """Tasks with the deal, person and company they belong to. Open ones by default."""
        where = [self._scope("k")]
        params: list[Any] = []
        if text:
            where.append(self._words(text, ["k.title"], params))
        simple: list[tuple[str, Any]] = [
            ("c.id = %s", company_id),
            ("k.deal_id = %s", deal_id),
            ("k.contact_id = %s", contact_id),
            ("k.due_date >= %s", due_from),
            ("k.due_date <= %s", due_to),
            ("k.done = %s", done),
        ]
        for clause, value in simple:
            if value is not None:
                where.append(sql.SQL(clause).format())
                params.append(value)
        rows = await self._rows(
            sql.SQL(
                "SELECT k.id, k.title, k.due_date, k.done, k.deal_id, d.title AS deal_title, "
                "       k.contact_id, "
                "       nullif(concat_ws(' ', p.first_name, p.last_name), '') AS contact_name, "
                "       c.id AS company_id, c.name AS company_name, "
                "       count(*) OVER () AS total_rows "
                "FROM crm.tasks k "
                "LEFT JOIN crm.deals d ON d.id = k.deal_id AND {} "
                "LEFT JOIN crm.contacts p ON p.id = k.contact_id AND {} "
                "LEFT JOIN crm.companies c ON c.id = coalesce(d.company_id, p.company_id) AND {} "
                "WHERE {} ORDER BY k.due_date NULLS LAST, k.id LIMIT %s"
            ).format(
                self._scope("d"),
                self._scope("p"),
                self._scope("c"),
                sql.SQL(" AND ").join(where),
            ),
            [*params, max(1, min(limit, MAX_LIMIT))],
        )
        return {
            "total": rows[0]["total_rows"] if rows else 0,
            "tasks": [_record(row) for row in rows],
        }
