"""One tool per API method, the way an existing REST API is usually wrapped.

Two toolsets share every function and argument here and differ only in text:

* `api`            one short line per tool, arguments without descriptions;
* `api-described`  descriptions written with the same care as those of the task-shaped tools.

Comparing the two separates the effect of better descriptions from the effect of fewer, larger
tools. This is meant to be a good API: filters, ranges, sorting, paging with totals, bulk updates.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from typing import Annotated, Any, Literal

from pydantic import Field

from tenant_mcp.crm.queries import CrmQueries
from tenant_mcp.crm.store import Entity, Record
from tenant_mcp.server.confirmations import confirm_bulk_change, confirm_delete
from tenant_mcp.server.tools import AnyTool, Args, Confirmation, Toolset, ToolSpec
from tenant_mcp.server.toolset_task import Ids, Stage

type Handler = Callable[[CrmQueries, Any], Awaitable[Any]]

CompanyId = Annotated[int, Field(description="Company id.")]
ContactId = Annotated[int, Field(description="Contact id.")]
DealId = Annotated[int, Field(description="Deal id.")]
TaskId = Annotated[int, Field(description="Task id.")]
NoteId = Annotated[int, Field(description="Note id.")]
Text = Annotated[str, Field(min_length=1)]


class Paged(Args):
    limit: Annotated[
        int, Field(ge=1, le=100, description="Page size. Compare `total` with it.")
    ] = 20
    offset: Annotated[int, Field(ge=0, description="How many records to skip.")] = 0


class Query(Paged):
    query: Annotated[
        str, Field(min_length=1, description="Every word must match. Part of a word is enough.")
    ]


class ByCompany(Args):
    company_id: CompanyId


class ByContact(Args):
    contact_id: ContactId


class ByDeal(Args):
    deal_id: DealId


class ByTask(Args):
    task_id: TaskId


class ByNote(Args):
    note_id: NoteId


class CompanyPage(Paged):
    company_id: CompanyId


class ContactPage(Paged):
    contact_id: ContactId


class DealPage(Paged):
    deal_id: DealId


class ListDeals(Paged):
    stage: Annotated[Stage | None, Field(description="Only this stage.")] = None
    company_id: Annotated[int | None, Field(description="Only this company.")] = None
    contact_id: Annotated[int | None, Field(description="Only this contact.")] = None
    min_amount: Annotated[float | None, Field(description="Amount at least this.")] = None
    max_amount: Annotated[float | None, Field(description="Amount at most this.")] = None
    close_from: Annotated[
        dt.date | None, Field(description="Expected close date on or after, YYYY-MM-DD.")
    ] = None
    close_to: Annotated[
        dt.date | None, Field(description="Expected close date on or before, YYYY-MM-DD.")
    ] = None
    sort: Annotated[
        Literal["id", "amount", "-amount", "close_date", "-close_date"],
        Field(description="Sort order. A leading minus means descending."),
    ] = "id"


class ListTasks(Paged):
    done: Annotated[bool | None, Field(description="false for open tasks, true for done.")] = None
    deal_id: Annotated[int | None, Field(description="Only this deal.")] = None
    contact_id: Annotated[int | None, Field(description="Only this contact.")] = None
    due_from: Annotated[dt.date | None, Field(description="Due on or after, YYYY-MM-DD.")] = None
    due_to: Annotated[
        dt.date | None,
        Field(description="Due on or before, YYYY-MM-DD. For overdue tasks pass yesterday."),
    ] = None
    sort: Annotated[
        Literal["id", "due_date", "-due_date"],
        Field(description="Sort order. A leading minus means descending."),
    ] = "id"


class CreateCompany(Args):
    name: Text
    industry: str | None = None
    city: str | None = None


class UpdateCompany(ByCompany):
    name: Annotated[str | None, Field(min_length=1)] = None
    industry: str | None = None
    city: str | None = None


class CreateContact(Args):
    company_id: Annotated[int | None, Field(description="Company the person works at.")] = None
    first_name: Text
    last_name: str = ""
    position: Annotated[str | None, Field(description="Job title.")] = None
    email: str | None = None
    phone: str | None = None


class UpdateContact(ByContact):
    company_id: Annotated[int | None, Field(description="Move to this company.")] = None
    first_name: Annotated[str | None, Field(min_length=1)] = None
    last_name: str | None = None
    position: Annotated[str | None, Field(description="Job title.")] = None
    email: str | None = None
    phone: str | None = None


class CreateDeal(Args):
    company_id: CompanyId
    title: Annotated[str, Field(min_length=1, description="Short name of the deal.")]
    amount: Annotated[float, Field(ge=0, description="Expected value. 0 if unknown.")] = 0
    stage: Annotated[Stage, Field(description="Where the deal is now.")] = "lead"
    close_date: Annotated[dt.date | None, Field(description="Expected close date, YYYY-MM-DD.")] = (
        None
    )
    contact_id: Annotated[int | None, Field(description="Main person for this deal.")] = None


class DealChanges(Args):
    title: Annotated[str | None, Field(min_length=1, description="New title.")] = None
    amount: Annotated[float | None, Field(ge=0, description="New amount.")] = None
    stage: Annotated[Stage | None, Field(description="New stage; won and lost close it.")] = None
    close_date: Annotated[
        dt.date | None, Field(description="New expected close date, YYYY-MM-DD.")
    ] = None
    contact_id: Annotated[int | None, Field(description="New main person.")] = None


class UpdateDeal(DealChanges):
    deal_id: DealId


class SetDealStage(ByDeal):
    stage: Annotated[Stage, Field(description="New stage; won and lost close the deal.")]


class BulkUpdateDeals(DealChanges):
    deal_ids: Annotated[Ids, Field(description="Deals to change. All get the same new values.")]


class CreateTask(Args):
    title: Annotated[str, Field(min_length=1, description="What has to be done.")]
    due_date: Annotated[dt.date | None, Field(description="Due date, YYYY-MM-DD.")] = None
    deal_id: Annotated[int | None, Field(description="Deal this task belongs to.")] = None
    contact_id: Annotated[int | None, Field(description="Contact this task belongs to.")] = None


class TaskChanges(Args):
    title: Annotated[str | None, Field(min_length=1, description="New title.")] = None
    due_date: Annotated[dt.date | None, Field(description="New due date, YYYY-MM-DD.")] = None
    done: Annotated[bool | None, Field(description="true completes, false reopens.")] = None


class UpdateTask(TaskChanges):
    task_id: TaskId


class BulkUpdateTasks(TaskChanges):
    task_ids: Annotated[Ids, Field(description="Tasks to change. All get the same new values.")]


class CreateNote(Args):
    body: Annotated[str, Field(min_length=1, description="Text of the note.")]
    company_id: Annotated[int | None, Field(description="Attach to this company.")] = None
    contact_id: Annotated[int | None, Field(description="Attach to this contact.")] = None
    deal_id: Annotated[int | None, Field(description="Attach to this deal.")] = None


class UpdateNote(ByNote):
    body: Annotated[str, Field(min_length=1, description="New text.")]


def _fields(args: Args, *without: str) -> Record:
    return args.model_dump(exclude=set(without), exclude_unset=True)


async def _find(crm: CrmQueries, entity: Entity, args: Paged, **options: Any) -> Record:
    page = await crm.find(entity, limit=args.limit, offset=args.offset, **options)
    return {"items": page.items, "total": page.total, "offset": args.offset}


def _list(entity: Entity, parent: Entity | None = None) -> Handler:
    async def run(crm: CrmQueries, args: Paged) -> Record:
        if parent is None:
            return await _find(crm, entity, args)
        parent_id = getattr(args, f"{parent}_id")
        await crm.get(parent, parent_id)
        return await _find(crm, entity, args, filters={f"{parent}_id": parent_id})

    return run


def _search(entity: Entity) -> Handler:
    async def run(crm: CrmQueries, args: Query) -> Record:
        return await _find(crm, entity, args, query=args.query)

    return run


def _get(entity: Entity) -> Handler:
    async def run(crm: CrmQueries, args: Args) -> Record:
        return await crm.get(entity, getattr(args, f"{entity}_id"))

    return run


def _create(entity: Entity) -> Handler:
    async def run(crm: CrmQueries, args: Args) -> Record:
        return await crm.create(entity, args.model_dump())

    return run


def _update(entity: Entity, **fixed: Any) -> Handler:
    async def run(crm: CrmQueries, args: Args) -> Record:
        key = f"{entity}_id"
        return await crm.update(entity, getattr(args, key), {**_fields(args, key), **fixed})

    return run


def _update_many(entity: Entity) -> Handler:
    async def run(crm: CrmQueries, args: Args) -> Record:
        key = f"{entity}_ids"
        return {"updated": await crm.update_many(entity, getattr(args, key), _fields(args, key))}

    return run


def _delete(entity: Entity) -> Handler:
    async def run(crm: CrmQueries, args: Args) -> Record:
        return {"deleted": await crm.delete(entity, [getattr(args, f"{entity}_id")])}

    return run


def _confirm_delete(entity: Entity) -> Callable[[CrmQueries, Any], Awaitable[Confirmation | None]]:
    async def ask(crm: CrmQueries, args: Args) -> Confirmation:
        return await confirm_delete(crm, entity, [getattr(args, f"{entity}_id")])

    return ask


def _confirm_many(entity: Entity) -> Callable[[CrmQueries, Any], Awaitable[Confirmation | None]]:
    async def ask(crm: CrmQueries, args: Args) -> Confirmation | None:
        key = f"{entity}_ids"
        changes = args.model_dump(mode="json", exclude={key}, exclude_unset=True)
        return await confirm_bulk_change(crm, entity, getattr(args, key), changes)

    return ask


async def _list_deals(crm: CrmQueries, args: ListDeals) -> Record:
    return await _find(
        crm,
        "deal",
        args,
        filters={k: getattr(args, k) for k in ("stage", "company_id", "contact_id")},
        at_least={"amount": args.min_amount, "close_date": args.close_from},
        at_most={"amount": args.max_amount, "close_date": args.close_to},
        order_by=None if args.sort == "id" else args.sort.removeprefix("-"),
        descending=args.sort.startswith("-"),
    )


async def _list_tasks(crm: CrmQueries, args: ListTasks) -> Record:
    return await _find(
        crm,
        "task",
        args,
        filters={k: getattr(args, k) for k in ("done", "deal_id", "contact_id")},
        at_least={"due_date": args.due_from},
        at_most={"due_date": args.due_to},
        order_by=None if args.sort == "id" else "due_date",
        descending=args.sort.startswith("-"),
    )


def _write(
    name: str, args: type[Args], run: Handler, *, creates: bool = False, confirm: Any = None
) -> AnyTool:
    return ToolSpec(
        name,
        "",
        args,
        run,
        scope="crm:write",
        confirm=confirm,
        creates=(lambda _: True) if creates else None,
    )


# (tool, one line as in an API reference, description written for a model)
_TOOLS: tuple[tuple[AnyTool, str, str], ...] = (
    # companies
    (
        ToolSpec("list_companies", "", Paged, _list("company")),
        "List companies.",
        "Page through all companies. To find one by name use search_companies.",
    ),
    (
        ToolSpec("search_companies", "", Query, _search("company")),
        "Search companies.",
        "Find companies by name. Start here when the request names a company. Several matches "
        "mean the name is ambiguous.",
    ),
    (
        ToolSpec("get_company", "", ByCompany, _get("company")),
        "Get a company.",
        "Name, industry and city of one company. Its people, deals and notes have their own "
        "list_company_* tools.",
    ),
    (
        _write("create_company", CreateCompany, _create("company"), creates=True),
        "Create a company.",
        "Add a new company. Search first: it may exist already. Add its people afterwards with "
        "create_contact.",
    ),
    (
        _write("update_company", UpdateCompany, _update("company")),
        "Update a company.",
        "Change name, industry or city of a company. Only the fields you pass change.",
    ),
    (
        _write("delete_company", ByCompany, _delete("company"), confirm=_confirm_delete("company")),
        "Delete a company.",
        "Delete a company for good, together with its contacts, deals, tasks and notes. Call it "
        "directly: the person gets a confirmation question automatically.",
    ),
    (
        ToolSpec("list_company_contacts", "", CompanyPage, _list("contact", "company")),
        "List contacts of a company.",
        "People who work at a company, with their ids, positions, emails and phones.",
    ),
    (
        ToolSpec("list_company_deals", "", CompanyPage, _list("deal", "company")),
        "List deals of a company.",
        "All deals of a company in every stage, closed ones included.",
    ),
    (
        ToolSpec("list_company_notes", "", CompanyPage, _list("note", "company")),
        "List notes of a company.",
        "Notes attached to the company itself. Notes on its people and deals are listed by "
        "list_contact_notes and list_deal_notes.",
    ),
    # contacts
    (
        ToolSpec("list_contacts", "", Paged, _list("contact")),
        "List contacts.",
        "Page through all people. To find one use search_contacts.",
    ),
    (
        ToolSpec("search_contacts", "", Query, _search("contact")),
        "Search contacts.",
        "Find people by first name, last name, email or phone. Start here when the request names a "
        "person. Several matches mean the name is ambiguous; company_id tells them apart.",
    ),
    (
        ToolSpec("get_contact", "", ByContact, _get("contact")),
        "Get a contact.",
        "One person with position, email, phone and company_id.",
    ),
    (
        _write("create_contact", CreateContact, _create("contact"), creates=True),
        "Create a contact.",
        "Add a person, normally at an existing company given by company_id.",
    ),
    (
        _write("update_contact", UpdateContact, _update("contact")),
        "Update a contact.",
        "Change a person's details or move them to another company. Only the fields you pass "
        "change.",
    ),
    (
        _write("delete_contact", ByContact, _delete("contact"), confirm=_confirm_delete("contact")),
        "Delete a contact.",
        "Delete a person for good, with their tasks and notes. Deals stay and lose their contact. "
        "Call it directly: a confirmation question is asked automatically.",
    ),
    (
        ToolSpec("list_contact_deals", "", ContactPage, _list("deal", "contact")),
        "List deals of a contact.",
        "Deals where this person is the main contact.",
    ),
    (
        ToolSpec("list_contact_tasks", "", ContactPage, _list("task", "contact")),
        "List tasks of a contact.",
        "Tasks attached to the person directly, open and done. Tasks on their deals are listed by "
        "list_deal_tasks.",
    ),
    (
        ToolSpec("list_contact_notes", "", ContactPage, _list("note", "contact")),
        "List notes of a contact.",
        "Notes attached to a person.",
    ),
    # deals
    (
        ToolSpec("list_deals", "", ListDeals, _list_deals),
        "List deals.",
        "Find deals by stage, customer, amount or close date, sorted as you need. A deal is open "
        "unless its stage is won or lost; `stage` takes one value, so for all open deals leave it "
        "out and skip the closed ones. The deal has company_id, not the company name.",
    ),
    (
        ToolSpec("search_deals", "", Query, _search("deal")),
        "Search deals.",
        "Find deals by words from the title.",
    ),
    (
        ToolSpec("get_deal", "", ByDeal, _get("deal")),
        "Get a deal.",
        "One deal with stage, amount, close date, company_id and contact_id.",
    ),
    (
        _write("create_deal", CreateDeal, _create("deal"), creates=True),
        "Create a deal.",
        "Open a new deal for an existing company.",
    ),
    (
        _write("update_deal", UpdateDeal, _update("deal")),
        "Update a deal.",
        "Change title, amount, stage, close date or contact of one deal. Only the fields you pass "
        "change. For several deals use bulk_update_deals.",
    ),
    (
        _write("delete_deal", ByDeal, _delete("deal"), confirm=_confirm_delete("deal")),
        "Delete a deal.",
        "Delete a deal for good, with its tasks and notes. Call it directly: the person gets a "
        "confirmation question automatically. To close a deal set its stage to won or lost.",
    ),
    (
        _write("set_deal_stage", SetDealStage, _update("deal")),
        "Set the stage of a deal.",
        "Move one deal to another stage. won and lost close it.",
    ),
    (
        _write(
            "bulk_update_deals",
            BulkUpdateDeals,
            _update_many("deal"),
            confirm=_confirm_many("deal"),
        ),
        "Update several deals.",
        "Set the same new values on many deals in one call: all of them or none.",
    ),
    (
        ToolSpec("list_deal_tasks", "", DealPage, _list("task", "deal")),
        "List tasks of a deal.",
        "Tasks of one deal, open and done. No open task means the deal has no next step.",
    ),
    (
        ToolSpec("list_deal_notes", "", DealPage, _list("note", "deal")),
        "List notes of a deal.",
        "Notes attached to a deal.",
    ),
    # tasks
    (
        ToolSpec("list_tasks", "", ListTasks, _list_tasks),
        "List tasks.",
        "Find tasks by due date, status, deal or contact. Pass done=false for open ones. A task "
        "has deal_id or contact_id, not their names.",
    ),
    (
        ToolSpec("get_task", "", ByTask, _get("task")),
        "Get a task.",
        "One task with title, due date, status and what it belongs to.",
    ),
    (
        _write("create_task", CreateTask, _create("task"), creates=True),
        "Create a task.",
        "Add one task to a deal or to a contact. Call it once per deal when several need a task.",
    ),
    (
        _write("update_task", UpdateTask, _update("task")),
        "Update a task.",
        "Rename, reschedule, complete or reopen one task. Only the fields you pass change.",
    ),
    (
        _write("delete_task", ByTask, _delete("task"), confirm=_confirm_delete("task")),
        "Delete a task.",
        "Delete a task for good. Call it directly: the person gets a confirmation question "
        "automatically. For finished work use complete_task instead.",
    ),
    (
        _write("complete_task", ByTask, _update("task", done=True)),
        "Complete a task.",
        "Mark one task as done.",
    ),
    (
        _write("reopen_task", ByTask, _update("task", done=False)),
        "Reopen a task.",
        "Mark a done task as open again.",
    ),
    (
        _write(
            "bulk_update_tasks",
            BulkUpdateTasks,
            _update_many("task"),
            confirm=_confirm_many("task"),
        ),
        "Update several tasks.",
        "Set the same new values on many tasks in one call: all of them or none.",
    ),
    # notes
    (
        ToolSpec("list_notes", "", Paged, _list("note")),
        "List notes.",
        "Page through all notes. For one record use list_company_notes, list_contact_notes or "
        "list_deal_notes.",
    ),
    (
        ToolSpec("get_note", "", ByNote, _get("note")),
        "Get a note.",
        "Full text of one note and what it is attached to.",
    ),
    (
        _write("create_note", CreateNote, _create("note"), creates=True),
        "Create a note.",
        "Write a note on exactly one company, contact or deal.",
    ),
    (
        _write("update_note", UpdateNote, _update("note")),
        "Update a note.",
        "Replace the text of a note.",
    ),
    (
        _write("delete_note", ByNote, _delete("note"), confirm=_confirm_delete("note")),
        "Delete a note.",
        "Delete a note for good. Call it directly: the person gets a confirmation question "
        "automatically.",
    ),
)


def _toolset(name: str, instructions: str, text: Mapping[str, str], *, plain: bool) -> Toolset:
    return Toolset(
        name=name,
        instructions=instructions,
        tools=tuple(
            replace(tool, description=text[tool.name], plain_arguments=plain)
            for tool, _, _ in _TOOLS
        ),
    )


API_TOOLSET = _toolset(
    "api",
    "CRM API: companies, contacts, deals, tasks, notes.",
    {tool.name: brief for tool, brief, _ in _TOOLS},
    plain=True,
)
API_DESCRIBED_TOOLSET = _toolset(
    "api-described",
    "CRM of one company: customers, their contacts, deals, tasks and notes. "
    "Ids come from search results; never guess them. "
    "If a name matches several people or companies, do not pick one silently.",
    {tool.name: full for tool, _, full in _TOOLS},
    plain=False,
)
