# Evaluation

This page keeps two things apart: what I measured while building, and what still has to be measured with the finished version. The second list needs one command.

## Measured while building

### Total cost

| Scenario | Baseline client | Replanner | On time, baseline | On time, replanner |
| --- | --- | --- | --- | --- |
| practice1 | RM 60,669 | RM 28,887 | 32.8% | 68.8% |
| practice2 | RM 63,310 | RM 30,406 | 61.3% | 83.9% |

That's a little over half the cost gone on both. Messages were read by the rules only, without the AI, and every approval was given.

| What if | practice1 | practice2 |
| --- | --- | --- |
| Messages ignored | RM 35,574 | RM 31,616 |
| Messages read by the rules | RM 28,887 | RM 30,406 |
| Every fact known perfectly | RM 28,770 | RM 30,515 |
| Nobody approves anything | RM 28,887 | RM 44,992 |

- Reading the messages saved RM 6,687 on practice1 and RM 1,210 on practice2. The rest comes from better planning and buying.
- Reading them perfectly wouldn't have helped much more. On practice2 it was even RM 109 worse, which is just luck in the search.
- Approvals matter. On practice2 a planner who never answers costs about RM 14,600.

**These figures are from before three changes:** big purchases now need approval too, the daily limit on spending is higher, and the checks on messages are stricter. So the table has to be made again before it's used as the result.

I tuned the planner on these two scenarios and on made-up ones with the numbers 101 to 110, so a good result on them proves less than one on 201 and up.

### Time to a new plan

Measured in the running app on this PC, from the moment a change is noticed until the plan is on the screen.

- Ten changes in a row: 2.7 to 5.0 seconds. The search was allowed 4 seconds then. It's 3 now, so this should be a bit faster.
- Before I fixed it, one change had to wait 21 seconds because the AI was still explaining the plan before it. Now a new change goes first.

The small local model needed 37 seconds on average to read a message and 24 to write an explanation, with everything sharing one small graphics card. That misses the 30 second target for the AI, which I set for a cloud model. Six of its thirteen attempts to read a message failed, most with no answer in time, while I was clicking through days faster than a person would. The plans were on time anyway.

### Tests

`pytest` runs 62 tests, and all of them pass. They cover the twin against the simulator, reading in English and Malay, hostile messages, wrong plans, approvals, an AI that's down, two planners deciding the same thing, roles, locked accounts and forms from other sites.

### First check with gpt-6-luna

On 13 December I sent three things to `gpt-6-luna`. A made-up breakdown message was read right in 3.2 seconds. A short plan was explained in about 2 seconds, with only numbers from the plan. The assistant's first question failed, because this model doesn't take tools together with a thinking setting. It now sends tool calls with thinking switched off, and the question was answered with the right tool in 1 second.

Three calls aren't an evaluation, but it does look like the 30 second target for the AI is easy with this model.

Then I recorded the demo on practice1, days 1 to 5, with three messages of my own sent in on day 5. Over 24 calls `gpt-6-luna` took 2 seconds on average to read a message (3 at most), 3 to explain a plan (5 at most) and 1 for a step of a question. New plans were ready 1.4 to 2.0 seconds after a change was noticed. Every explanation passed the checks.

Two bugs showed up while recording, and both are fixed with a test:

- A what-if for a station did nothing. The rule "the factory's own status wins over a message" also cancelled the imagined stop, because the station was really up. A what-if stop now starts tomorrow.
- A correct answer was hidden because the model wrote "RM7,850" without a space. The check read "RM7" as a name, like S1. Money is now read as money.

### Docker

The image builds (458 MB) and the app loads inside it. I haven't run a full day with the app in Docker, only with `replan start`.

## Not measured yet

| What | Command |
| --- | --- |
| Costs with the finished version, and on five scenarios it hasn't seen | `replan evaluate costs` |
| Reading 32 messages written in other words than I built for, rules only and with the AI | `replan evaluate reading` |
| How often an explanation says something the plan doesn't | `replan evaluate explanations --scenarios practice1` |
| 50 planners at once | `replan load-test planner1` |
| A cloud model instead of the local one | The same commands with your key and `LLM_MODEL=gpt-6-luna` in `.env` |

The results go to `eval/results`. The costs take a while, because each scenario is played four times.

## How reading is judged

`eval/messages/unseen.json` has 32 messages with the right answer next to each. 13 of them have nothing to plan with and 4 of those try to give the AI orders.

| Outcome | Meaning |
| --- | --- |
| Right | The right fact, or rightly nothing |
| Left to a person | Something was found but not used |
| Missed | There was a fact and it wasn't found |
| Wrong and used | The worst one. The plan is made on something that isn't true |

A wrong fact that gets used is worse than a missed one, so I look at that number first. These messages were written by the same hand as the rules, so someone else's messages would be a harder and fairer test.

## What goes wrong

- **IC-WIFI is the bottleneck.** It comes from overseas only and takes 14 to 15 working days. When the engineering change moved GW300 to IC-WIFI2, the stock on its way was for the wrong part. Most late orders in practice1 come from that.
- **The score doesn't count the price of material.** A local supplier is about 20 percent dearer and costs nothing extra in the score. The plan uses that, so the screens show the spend as well.
- **Small batches have no scrap in the simulator,** because it rounds. Splitting every order into tiny runs would lower the score. I left that out on purpose. It wouldn't work in a real factory.
- **The last days.** Orders due after the last day look free to the planner.
- **The AI's words around the numbers.** Asked what happens if S2 stops, the local model called a total "each day". The numbers were right, the sentence wasn't. The tool now says "in total", but the check can't catch this kind of mistake.

## Tried and dropped

Counting leftover rescue stock, an extra day for KLTRADE, seven days of cover, more search, and a higher or lower safety level. None was clearly better on the tuning scenarios.
