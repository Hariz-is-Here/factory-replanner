# What the AI costs

The default model runs on our own PC through Ollama, so there's no bill per message. These are the numbers for a cloud model.

## Tokens per call

Measured on `qwen3.5:4b` while I was testing. A cloud model counts a little differently, and it also bills for thinking it doesn't show, so I plan with more output than I measured.

| Call | Input | Output measured | Output I plan with |
| --- | --- | --- | --- |
| Read one message | 1,641 | 94 | 500 |
| Explain one plan | 938 | 168 | 600 |
| Answer a question (one step, usually two) | 812 | 36 | 200 |

Measured with `gpt-6-luna` while recording the demo, 24 calls:

| Call | Input | Output | Seconds |
| --- | --- | --- | --- |
| Read one message | 1,741 | 158 | 2 |
| Explain one plan | 795 | 383 | 3 |
| One step of a question | 600 | 50 | 1 |

That's below what I plan with. The 24 calls cost USD 0.0049 together.

## Price

USD per million tokens, checked on 7 December 2026 for Capstone 2.

| Model | Input | Output |
| --- | --- | --- |
| `gpt-6-luna` | 0.10 | 0.50 |
| `gpt-5.6-luna` | 0.20 | 1.20 |

That makes about USD 0.0004 to read a message and USD 0.0004 to explain a plan with `gpt-6-luna`. With `gpt-5.6-luna` both are about USD 0.0009.

## Per day, per scenario, per month

practice2 is the busiest practice scenario, with 19 messages in 25 days. Each message also means one more plan to explain, so that's 19 messages and 44 explanations. A month is 22 working days. For questions I count 20 a day from all planners together, which is 40 steps.

| | `gpt-6-luna` | `gpt-5.6-luna` |
| --- | --- | --- |
| One day, planning only | USD 0.001 | USD 0.002 |
| 25 day scenario, planning only | USD 0.025 | USD 0.058 |
| One month, planning only | USD 0.02 | USD 0.05 |
| One month with 20 questions a day | USD 0.18 | USD 0.40 |

Ten times as many messages would still be a few US dollars a month. The AI isn't what costs money here. One late day on a rush order costs RM 1,000 or more.

## What keeps it low

- One call per message. The same text is never sent twice, because the answer is stored.
- Small talk is sent too. Filtering it out first would save almost nothing and could drop a real message.
- A change that arrives while the AI is busy means nobody waits for the old explanation. The call that was already on its way is still paid for.
- The plan itself uses no AI at all.

Every call is written to `logs/runs.jsonl` with its tokens, seconds and cost, and to Langfuse if it's set up. So the real figure can be read from there after a live run.

**Not checked yet:** a real bill for a whole scenario. So far there's only the demo run above.
