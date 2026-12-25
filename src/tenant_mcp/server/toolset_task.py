"""Tools shaped after what people ask for, not after database tables."""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from tenant_mcp.crm.errors import InvalidInputError
from tenant_mcp.crm.queries import CrmQueries
from tenant_mcp.crm.store import Entity, Record
from tenant_mcp.server.confirmations import confirm_bulk_change, confirm_delete
from tenant_mcp.server.tools import Args, Confirmation, Toolset, ToolSpec

type Stage = Literal["lead", "qualified", "proposal", "negotiation", "won", "lost"]
type Ids = Annotated[list[int], Field(min_length=1, max_length=50)]


class FindCustomer(Args):
    query: Annotated[
        str | None,
        Field(description="Company name, person's name, email or phone. Part of a word is enough."),
    ] = None
    city: Annotated[str | None, Field(description="Companies in this city.")] = None
    industry: Annotated[str | None, Field(description="Companies in this industry.")] = None

    @model_validator(mode="after")
    def _something(self) -> Self:
        if not (self.query or self.city or self.industry):
            raise ValueError("pass query, city or industry")
        return self


async def find_customer(crm: CrmQueries, args: FindCustomer) -> Record:
    return await crm.find_customers(args.query, city=args.city, industry=args.industry)


class GetCustomer(Args):
    company_id: Annotated[int, Field(description="Company id from find_customer or search_deals.")]


async def get_customer(crm: CrmQueries, args: GetCustomer) -> Record:
    return await crm.customer_card(args.company_id)


class SearchDeals(Args):
    text: Annotated[
        str | None, Field(description="Words from the deal title or the company name.")
    ] = None
    company_id: Annotated[int | None, Field(description="Only this company's deals.")] = None
    stages: Annotated[
        list[Stage] | None,
        Field(
            description="Only these stages. Leave out to get all open deals (not won, not lost)."
        ),
    ] = None
    min_amount: Annotated[float | None, Field(description="Amount at least this, inclusive.")] = (
        None
    )
    max_amount: Annotated[float | None, Field(description="Amount at most this, inclusive.")] = None
    close_from: Annotated[
        dt.date | None, Field(description="Expected close date on or after, YYYY-MM-DD.")
    ] = None
    close_to: Annotated[
        dt.date | None, Field(description="Expected close date on or before, YYYY-MM-DD.")
    ] = None
    without_open_tasks: Annotated[
        bool, Field(description="Only deals nobody has a next step for: no open task at all.")
    ] = False
    sort: Annotated[
        Literal["close_date", "largest", "smallest"],
        Field(description="Soonest close date first, or by amount."),
    ] = "close_date"


async def search_deals(crm: CrmQueries, args: SearchDeals) -> Record:
    return await crm.search_deals(**args.model_dump(), only_open=not args.stages, limit=100)


class SearchTasks(Args):
    text: Annotated[str | None, Field(description="Words from the task title.")] = None
    company_id: Annotated[
        int | None,
        Field(description="Tasks on this company's deals and contacts."),
    ] = None
    deal_id: Annotated[int | None, Field(description="Tasks of one deal.")] = None
    contact_id: Annotated[int | None, Field(description="Tasks of one contact.")] = None
    due_from: Annotated[dt.date | None, Field(description="Due on or after, YYYY-MM-DD.")] = None
    due_to: Annotated[
        dt.date | None,
        Field(description="Due on or before, YYYY-MM-DD. For overdue tasks pass yesterday."),
    ] = None
    status: Annotated[
        Literal["open", "done", "any"], Field(description="Open tasks by default.")
    ] = "open"


async def search_tasks(crm: CrmQueries, args: SearchTasks) -> Record:
    filters = args.model_dump(exclude={"status"})
    done = {"open": False, "done": True, "any": None}[args.status]
    return await crm.search_tasks(**filters, done=done, limit=100)


class CompanyFields(Args):
    name: str | None = None
    industry: str | None = None
    city: str | None = None


class ContactFields(Args):
    contact_id: Annotated[
        int | None, Field(description="Set to change an existing person, leave out to add one.")
    ] = None
    first_name: str | None = None
    last_name: str | None = None
    position: Annotated[str | None, Field(description="Job title.")] = None
    email: str | None = None
    phone: str | None = None


class SaveCustomer(Args):
    company_id: Annotated[
        int | None,
        Field(description="Existing company. Leave out to create one from `company`."),
    ] = None
    company: Annotated[
        CompanyFields | None, Field(description="Company fields to set. Omitted ones stay as is.")
    ] = None
    contact: Annotated[
        ContactFields | None,
        Field(description="A person at this company to add, or to change by contact_id."),
    ] = None


async def save_customer(crm: CrmQueries, args: SaveCustomer) -> Record:
    company_fields = args.company.model_dump(exclude_unset=True) if args.company else {}
    contact_fields = args.contact.model_dump(exclude_unset=True) if args.contact else {}
    contact_id = contact_fields.pop("contact_id", None)
    if not company_fields and not contact_fields:
        raise InvalidInputError("pass `company`, `contact` or both")
    company_id = args.company_id
    result: Record = {}
    if company_id is None and contact_id is None:
        if not company_fields:
            raise InvalidInputError(
                "to add a person, pass company_id of an existing company or `company` for a new one"
            )
        result["company"] = await crm.create("company", company_fields)
        company_id = result["company"]["id"]
    elif company_fields:
        if company_id is None:
            raise InvalidInputError("pass company_id to change company fields")
        result["company"] = await crm.update("company", company_id, company_fields)
    if contact_id is not None:
        if company_id is not None:
            contact_fields["company_id"] = company_id
        result["contact"] = await crm.update("contact", contact_id, contact_fields)
    elif contact_fields:
        contact_fields.setdefault("last_name", "")
        result["contact"] = await crm.create(
            "contact", {**contact_fields, "company_id": company_id}
        )
    return result


class CreateDeal(Args):
    company_id: Annotated[int, Field(description="Company id from find_customer.")]
    title: Annotated[str, Field(min_length=1, description="Short name of the deal.")]
    amount: Annotated[float, Field(ge=0, description="Expected value. 0 if unknown.")] = 0
    stage: Annotated[Stage, Field(description="Where the deal is now.")] = "lead"
    close_date: Annotated[dt.date | None, Field(description="Expected close date, YYYY-MM-DD.")] = (
        None
    )
    contact_id: Annotated[int | None, Field(description="Main person for this deal.")] = None


async def create_deal(crm: CrmQueries, args: CreateDeal) -> Record:
    return await crm.create("deal", args.model_dump())


class UpdateDeals(Args):
    deal_ids: Annotated[Ids, Field(description="Deals to change. All get the same new values.")]
    stage: Annotated[Stage | None, Field(description="New stage; won and lost close it.")] = None
    amount: Annotated[float | None, Field(ge=0, description="New amount.")] = None
    close_date: Annotated[
        dt.date | None, Field(description="New expected close date, YYYY-MM-DD.")
    ] = None
    title: Annotated[str | None, Field(min_length=1, description="New title.")] = None
    contact_id: Annotated[int | None, Field(description="New main person.")] = None


async def update_deals(crm: CrmQueries, args: UpdateDeals) -> Record:
    fields = args.model_dump(exclude={"deal_ids"}, exclude_unset=True)
    return {"updated": await crm.update_many("deal", args.deal_ids, fields)}


async def confirm_update_deals(crm: CrmQueries, args: UpdateDeals) -> Confirmation | None:
    fields = args.model_dump(mode="json", exclude={"deal_ids"}, exclude_unset=True)
    return await confirm_bulk_change(crm, "deal", args.deal_ids, fields)


class CreateTasks(Args):
    title: Annotated[str, Field(min_length=1, description="What has to be done.")]
    due_date: Annotated[dt.date | None, Field(description="Due date, YYYY-MM-DD.")] = None
    deal_ids: Annotated[
        list[int],
        Field(default=[], max_length=50, description="One task is created for each deal."),
    ]
    contact_ids: Annotated[
        list[int],
        Field(default=[], max_length=50, description="One task is created for each contact."),
    ]

    @model_validator(mode="after")
    def _some_target(self) -> Self:
        if not self.deal_ids and not self.contact_ids:
            raise ValueError("pass deal_ids or contact_ids: a task belongs to a deal or a person")
        return self


async def create_tasks(crm: CrmQueries, args: CreateTasks) -> Record:
    targets: list[dict[str, Any]] = [{"deal_id": i} for i in dict.fromkeys(args.deal_ids)]
    targets += [{"contact_id": i} for i in dict.fromkeys(args.contact_ids)]
    return {
        "created": [
            await crm.create("task", {**target, "title": args.title, "due_date": args.due_date})
            for target in targets
        ]
    }


class UpdateTasks(Args):
    task_ids: Annotated[Ids, Field(description="Tasks to change. All get the same new values.")]
    done: Annotated[bool | None, Field(description="true completes, false reopens.")] = None
    due_date: Annotated[dt.date | None, Field(description="New due date, YYYY-MM-DD.")] = None
    title: Annotated[str | None, Field(min_length=1, description="New title.")] = None


async def update_tasks(crm: CrmQueries, args: UpdateTasks) -> Record:
    fields = args.model_dump(exclude={"task_ids"}, exclude_unset=True)
    return {"updated": await crm.update_many("task", args.task_ids, fields)}


async def confirm_update_tasks(crm: CrmQueries, args: UpdateTasks) -> Confirmation | None:
    fields = args.model_dump(mode="json", exclude={"task_ids"}, exclude_unset=True)
    return await confirm_bulk_change(crm, "task", args.task_ids, fields)


class SaveNote(Args):
    body: Annotated[str, Field(min_length=1, description="Text of the note.")]
    note_id: Annotated[int | None, Field(description="Set to replace an existing note.")] = None
    company_id: Annotated[int | None, Field(description="Attach to this company.")] = None
    contact_id: Annotated[int | None, Field(description="Attach to this person.")] = None
    deal_id: Annotated[int | None, Field(description="Attach to this deal.")] = None


async def save_note(crm: CrmQueries, args: SaveNote) -> Record:
    if args.note_id is not None:
        if (args.company_id, args.contact_id, args.deal_id) != (None, None, None):
            raise InvalidInputError("a note cannot be moved: pass either note_id or a target")
        return await crm.update("note", args.note_id, {"body": args.body})
    return await crm.create("note", args.model_dump(exclude={"note_id"}))


class DeleteRecords(Args):
    kind: Annotated[
        Literal["company", "contact", "deal", "task", "note"],
        Field(description="Deleting a company also deletes its contacts, deals, tasks and notes."),
    ]
    ids: Annotated[Ids, Field(description="Records of this kind to delete.")]


async def delete_records(crm: CrmQueries, args: DeleteRecords) -> Record:
    kind: Entity = args.kind
    return {"deleted": await crm.delete(kind, args.ids)}


async def confirm_delete_records(crm: CrmQueries, args: DeleteRecords) -> Confirmation:
    return await confirm_delete(crm, args.kind, args.ids)


TASK_TOOLSET = Toolset(
    name="task",
    instructions=(
        "CRM of one company: customers, their contacts, deals, tasks and notes. "
        "Ids come from search results; never guess them. "
        "If a name matches several people or companies, do not pick one silently."
    ),
    tools=(
        ToolSpec(
            "find_customer",
            "Find customers by company name, city or industry, or by a person's name, email or "
            "phone. Start here when the request names somebody. Returns matching companies with "
            "their people and open deals total, and matching people with their company. Several "
            "matches for one name mean it is ambiguous.",
            FindCustomer,
            find_customer,
        ),
        ToolSpec(
            "get_customer",
            "Everything about one company in one call: contacts, all deals with stage and amount, "
            "open tasks, latest notes.",
            GetCustomer,
            get_customer,
        ),
        ToolSpec(
            "search_deals",
            "Find deals by stage, amount, close date, customer or missing next step. Each deal "
            "comes with its customer and number of open tasks. `total` and `total_amount` cover "
            "all matches, so use them instead of adding up.",
            SearchDeals,
            search_deals,
        ),
        ToolSpec(
            "search_tasks",
            "Find tasks by due date, customer, deal or text, for example overdue ones. Each task "
            "comes with its deal, person and company.",
            SearchTasks,
            search_tasks,
        ),
        ToolSpec(
            "save_customer",
            "Create or change a company, a person, or both at once. Without company_id and "
            "contact_id it creates a new company, with its first contact if given.",
            SaveCustomer,
            save_customer,
            scope="crm:write",
            creates=lambda a: bool(
                (a.contact and a.contact.contact_id is None) or (a.company and not a.company_id)
            ),
        ),
        ToolSpec(
            "create_deal",
            "Open a new deal for an existing company.",
            CreateDeal,
            create_deal,
            scope="crm:write",
            creates=lambda _: True,
        ),
        ToolSpec(
            "update_deals",
            "Change stage, amount, close date, title or contact of one or more deals. Only the "
            "fields you pass change.",
            UpdateDeals,
            update_deals,
            scope="crm:write",
            confirm=confirm_update_deals,
        ),
        ToolSpec(
            "create_tasks",
            "Create the same task for one or many deals or contacts in one call.",
            CreateTasks,
            create_tasks,
            scope="crm:write",
            creates=lambda _: True,
        ),
        ToolSpec(
            "update_tasks",
            "Complete, reopen, reschedule or rename one or more tasks.",
            UpdateTasks,
            update_tasks,
            scope="crm:write",
            confirm=confirm_update_tasks,
        ),
        ToolSpec(
            "save_note",
            "Write a note on exactly one company, person or deal, or replace the text of an "
            "existing note.",
            SaveNote,
            save_note,
            scope="crm:write",
            creates=lambda a: a.note_id is None,
        ),
        ToolSpec(
            "delete_records",
            "Delete companies, contacts, deals, tasks or notes for good. Call it directly: the "
            "person gets a confirmation question automatically. Not for finishing work: complete "
            "tasks with update_tasks and close deals with update_deals.",
            DeleteRecords,
            delete_records,
            scope="crm:write",
            confirm=confirm_delete_records,
        ),
    ),
)
