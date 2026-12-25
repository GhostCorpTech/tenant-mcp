# Case study: an AI agent inside a CRM

*[Русская версия](CASE_STUDY.ru.md). The CRM is a teaching one and its data is synthetic. This is our
own project, not a client's.*

## The problem

A sales manager spends part of the day on work that needs no judgement: find deals nobody has
followed up, set reminders, move dates, write notes. An AI agent can do that if it gets into the CRM.
This is where most companies stop, for good reasons:

- What if it shows one client's data to another?
- What if it deletes something?
- Who will be able to tell afterwards what it did?
- Will it cope at all, or will we be fixing its mistakes?

We built a system that answers these questions, and tested the answers.

## What it looks like

You write: "Find open deals without a task and set a reminder on each." The agent finds them, creates
the reminders and reports. In our demo this took about twenty seconds and a small fraction of a cent.

You write: "Delete Dunmore Textiles." The agent stops. You see a question: delete the company, and with
it two contacts, two deals and two notes? Nothing happens until you answer.

![The server asks before deleting a company](media/confirm-dark.png)

## What we did about the fears

**"It will show somebody else's data."** Two independent barriers keep companies apart. We wrote a
test that throws random requests at every tool and tries to reach a neighbour's records. Then we
switched both barriers off to see whether the test would notice. It did. With either one switched on,
nothing gets through.

**"It will break something."** Deleting and mass changes need a person's consent, and the question
says exactly what will be lost. The agent's permissions are separate: a read-only agent cannot change
anything, whatever it is asked and whatever it decides.

**"We won't know what happened."** Every action is in a log: who, when, which records. The log does not
copy personal data, and the system itself cannot rewrite it.

**"It won't cope."** We gave the agent 40 tasks with a known right result and checked the records
afterwards, not its own report. Unasked changes counted as failures. It solved
<!--=task-->99.5%<!--/-->.

## What we learned

The usual advice is to design tools around tasks instead of exposing the API as it is. We measured it.
We found no reliable difference in the share of solved tasks: <!--=task-->99.5%<!--/--> against <!--=api-->97.5%<!--/-->. The bill
did change: <!--=tokens-->36%<!--/--> less text for the model to read and <!--=calls-->36%<!--/--> fewer actions
per task.

For a business this means: an agent on top of an existing API is a fair start. Redesigning the tools
pays off when there are many requests a day, or when the work consists of many small steps, which is
where the simple approach occasionally lost some of them.

## What we would do differently for a client

- Connect the real CRM and the company's own accounts instead of our teaching ones.
- Agree with the people who own the data which actions need consent. Five records at once is our guess.
- Write the test tasks together with those who do this work every day.

[Try the demo](https://tenant-mcp.ghostcorp.online) · [How it is built](ARCHITECTURE.md) ·
[How it was measured](EVALUATION.md) · tech@ghostcorp.online
