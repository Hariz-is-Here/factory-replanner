# Design

What the replanner does, who uses it and how it fits together. This describes what's built.

## The problem

Kenari Electronics builds ten products on six stations. The plan for the day depends on orders, stock, deliveries and machines, and any of those can change before lunch. The changes arrive as free text: a WhatsApp from maintenance, an email from purchasing, an engineering change. Today a planner reads all of that, works out what it means and redoes the plan by hand. By then the station has been standing still for an hour.

Late orders cost a penalty every day. Overtime, fast delivery and stock cost money too. The factory adds all of it up, and that total is what we want to keep low.

## Users

| Who | What they do here |
| --- | --- |
| Planner | Reads the plan, approves or declines the expensive parts, confirms what was understood from messages, sends the plan |
| Viewer (production, purchasing, sales) | Sees every screen and can ask questions. Can't approve or send |
| Admin | Makes and switches off accounts, reads the log of actions. Can't approve or send plans, so nobody gives themselves that right quietly |

## What happens when something changes

1. The worker hears an event from the factory, or sees a difference in the briefing it reads every two seconds. It writes one job. Ten events at once are still one job, because only the newest state matters.
2. New messages are read by rules first. That takes a few milliseconds.
3. Code works out what the factory will look like: capacity per station and day, deliveries with their delays, part lists that change, scrap.
4. Code decides what to buy, then searches for a good order of work, overtime and fast deliveries.
5. The plan goes through checks and a dry run at the factory. If it fails, a simple due date plan takes its place.
6. The plan appears on the screens with an explanation written by code.
7. Only now the AI reads the same messages. If it understands something differently, the plan is made again. Then it writes a better explanation.
8. If something newer arrives during step 7, nobody waits for the AI. The new change goes first.

The steps are a LangGraph graph in `src/replanner/ai/flow.py`.

**Target:** a new plan within 5 seconds of a change, and the AI's reading within 30 seconds with a cloud model. The Results page shows the real times.

## What is done by code, the AI and a person

| Step | Who | Why |
| --- | --- | --- |
| Turn a message into facts | Rules, then the AI | People write freely and in two languages. The AI understands more, the rules are always there |
| Check the facts | Code | A number that isn't in the message, an unknown station or an odd sender has to be caught the same way every time |
| Forecast, buying, order of work, overtime | Code | It's arithmetic with a right answer. An AI would be slower, dearer and sometimes wrong |
| Check the plan | Code and the factory's dry run | Nothing reaches the factory without it |
| Explain the plan | The AI, checked by code | Good at wording. Every number and name has to be in the plan |
| Big purchase, fast delivery, overtime | A person | It's the company's money |
| A fact that looks wrong | A person | Better to ask than to stop a station because of a misread message |

An AI never decides anything here that costs money.

## How a message becomes a fact

A message can only turn into one of six kinds of fact: breakdown, part list change, supplier delay, QA hold, scrap, or a note about an order. Each has fixed fields. There's no kind called "buy something" or "send the plan", so a message can't ask for that and get it.

| Status | When | In the plan? |
| --- | --- | --- |
| Used | The rules and the AI agree | Yes |
| Used, please confirm | Only one of them found it, they differ on a detail, or both found it but the AI says the message also gives orders | Yes, and a person is asked |
| Not used until someone confirms | A number or name isn't in the message, the sender doesn't normally report this, or the message tries to give orders (a known phrase, or the AI says so and the readers don't agree) | No |
| Not used | A person said it's wrong | No |

Vague ones get a careful guess. "About 2 days" is planned as two and a half. When the factory's own status says the station is up again, that wins over the message.

## How the plan is made

**A digital twin.** `core/twin.py` plays the rest of the scenario the way the factory does: setup times, scrap, parts used at each station, deliveries, work that moves from station to station. So any idea can be tried without touching the factory. A test compares it with the simulator.

**What to buy.** Open orders need a known amount of every part by a known day. On top comes a guess for orders that haven't come in yet: code draws weeks from the order history many times and takes the amount that's enough in three cases out of four. Suppliers who are often late get a day extra. The result is rounded to what the supplier sells.

**The order of work.** The search starts from a few sensible orders of work, such as earliest due date. Then it tries small changes: move an order forward, add overtime, buy a missing part by express. Better ones are kept, and now and then a worse one, so it doesn't get stuck (simulated annealing). It tries up to 1,500 plans or three seconds, whichever comes first.

**Rescue purchases.** A late order is often short of two parts. Buying only one by express helps nobody. So the search buys everything an order lacks together, puts the order first, and checks if that's cheaper than being late.

I tried more than this (longer cover, more search, other safety levels) and dropped what didn't clearly help. See [evaluation.md](evaluation.md).

## What needs a person

| Decision | From | If nobody says yes |
| --- | --- | --- |
| Fast delivery | RM 1,500 extra | Normal delivery |
| Overtime | RM 500 a day | No overtime |
| Buying | RM 150,000 a day | Only what open orders need |

The amounts are settings. A yes stays valid when the plan is redone, unless the amount grows by more than 10 percent. A day's purchases above RM 1.5 million are refused outright, whoever asks.

## Why the screens show what they show

**Materials.** A planner asks "do we have it, and if not, when?".

- *In stock* and *open orders need* side by side show a gap at once.
- *On the way* shows the day we really expect a delivery next to the day that was promised. A part that's two days late is the same as no part.
- *Short without buying* is the first day something goes wrong. That's the deadline for doing something.
- *Buying today* shows what the plan does about it.
- The small line shows the stock falling over the next ten days, so a shortage next week is visible today. The numbers are one click below it.

**Orders.** A planner asks "which customer do I have to call?".

- Sorted by due day, with the penalty, because a late order at RM 1,500 a day isn't the same as one at RM 150.
- Progress per station shows whether an order is stuck or just waiting its turn.
- *Expected* says late, on the due day, or on time. The reason next to it tells the planner whether to phone the supplier or maintenance.
- *To run today* is what the floor gets.

**Stations.** A planner asks "where is it stuck?".

- Up, degraded or down, with the reason and the day it's back.
- Planned minutes against capacity for ten days. Full days show the bottleneck, empty days show where work could go.
- The order of work for today, with the changeovers, because that's what a supervisor needs on paper.

**What changed.** Nobody trusts a plan that changes without a reason. This page shows the reason, the orders that moved, the purchases and the order of work, before and after, for any two plans.

**Today.** The five numbers a planner checks first, what needs a yes or no, and the plan in words.

**Messages.** The original text next to what was understood. A planner can only correct a misreading they can see.

Colours always come with a word and a sign, so nobody has to tell red from green. The pages update by themselves through one open connection, and fall back to every ten seconds without it.

## Data

Postgres keeps the runs, messages, facts, plans, decisions, daily costs, jobs, accounts and the log of actions. Each plan is stored whole, with what it was based on, so an old plan can always be explained. `src/replanner/db/migrations/001_start.sql` has the tables.

When the factory is restarted or given another scenario, the replanner notices that the day went back and starts a new run. Old runs stay.

## If something fails

| What | What happens |
| --- | --- |
| The AI is slow, down or out of credit | Rules read, code explains. The AI is skipped for a minute, then tried again |
| The AI writes nonsense | It's thrown away after one more try. The text written by code stays |
| The search fails or the plan doesn't pass | The simple due date plan, marked as a backup plan |
| The simulator doesn't answer | Three tries, then a warning on every page. The last plan stays visible |
| The worker stops | A warning on every page. After a restart it reads the factory and carries on |
| The database is down | Pages say so. Nothing is sent |
| Two planners press send | The first one counts. The second is told the plan was already sent or replaced |

## Assumptions

- One factory, one plan at a time.
- A working day is one day in the simulator. Weekends aren't counted.
- Purchases can't be cancelled.
- Demand in the coming weeks looks like the order history.
- A delay only touches purchases that were already open when it was announced. That's how the simulator treats it.
