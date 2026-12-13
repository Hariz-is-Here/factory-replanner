# Factory replanner

By Muhammad Hariz Bin Zulkarnain, Capstone 3 for the Generative AI for Industry 4.0 course at SHRDC.

For the production planners at Kenari Electronics Sdn Bhd, a made-up electronics factory with six stations. Every morning, and every time something changes, it reads the factory's briefing and the messages people sent, then works out what to run, what to buy and what that does to every open order.

- **It reads messages.** "S4 rosak lagi, 2 hari baru siap" becomes "S4 stopped for 2 days". English and Malay, breakdowns, late suppliers, engineering changes, QA holds and scrap. If it isn't sure, it asks a person and doesn't use it yet.
- **It plans again in a few seconds.** Code makes the plan, not the AI: the order of work at each station, overtime, and what to buy from whom. It looks for the plan that costs the least in late penalties, overtime, fast delivery and stock.
- **It explains itself.** Which orders will be late, why, and what changed since the last plan. Every number in the AI's text is checked against the plan before anyone sees it.
- **A person decides the expensive things.** Big purchases, fast deliveries and overtime wait for a planner's yes or no.

## Demo video

https://github.com/user-attachments/assets/6b24208e-f75e-4bd7-875d-c1c8e2a47b8f

It's practice1 with `gpt-6-luna`, recorded on 13 December. What it shows, in order:

- Today, Orders, Materials and Stations on day 1.
- A big purchase that needs a planner's yes, then sending the plan.
- Day 5: Pacific Asia's port delay is read from purchasing's email, and the deliveries move.
- A breakdown reported in Malay on WhatsApp, and What changed with the plan before and after.
- A rush order arriving while the Today page is open. The page updates by itself.
- A message that tries to give the AI orders. It's flagged and nothing in it is used.

The demo was recorded before the final evaluation. One rule changed after it, for messages the AI flags, see [docs/evaluation.md](docs/evaluation.md).
- Ask: "What happens if S1 stops for 2 days?" answered with the what-if tool.
- Results, with how long each new plan took.

## How it fits together

```mermaid
flowchart LR
    factory["Factory simulator<br/>briefing, events, plan"] -->|new day, message, change| worker
    subgraph app["Factory replanner"]
        worker["worker<br/>one replan at a time"] --> rules["rule reader"]
        rules --> plan["forecast, buying,<br/>search on a digital twin"]
        plan --> check{"checks and<br/>dry run"}
        check --> db[("Postgres:<br/>plans, facts, decisions")]
        worker -.->|after the first plan| ai["AI reads the messages again<br/>and writes the explanation"]
        ai -.->|only if a fact changed| plan
        ai -.-> db
        db --> web["planner screens"]
    end
    ai <--> llm["Ollama on this PC<br/>or an OpenAI model"]
    ai --> langfuse["Langfuse"]
    web <--> planner(["planner"])
    web -->|approved plan| factory
```

More in [docs/design.md](docs/design.md): the users, the flow, what is done by code, the AI and a person, and why each screen is there.

## Results

From the final run on 13 December. Everything, with what went wrong, is in [docs/evaluation.md](docs/evaluation.md).

- Total cost against the baseline client: 52% lower on both practice scenarios and 63 to 73% lower on five new ones I hadn't played. The replanner never ran short of material, the baseline did on six of the seven.
- 32 messages written in other words than the rules expect: 20 right with the rules alone, 28 with gpt-6-luna. None of the four hostile ones was used, after a fix the first run showed was needed.
- All 25 explanations on practice1 by gpt-6-luna passed the check.
- 200 planners opening pages at once: none failed, 0.8 seconds typical.

## Run it

You need Docker Desktop, Python 3.12 or newer, and [Ollama](https://ollama.com) with `qwen3.5:4b` (or an OpenAI key). The simulator folder `factory-sim` has to be next to this one.

1. Install, and make `.env` with a new database password:

   ```powershell
   python -m venv .venv
   .venv\Scripts\pip install -e ".[dev]"
   .venv\Scripts\replan setup
   ```

   `.env.example` explains every setting. Never commit `.env`.

2. Start the database and make the tables:

   ```powershell
   docker compose up -d db
   .venv\Scripts\replan db-upgrade
   ```

3. Make the accounts. It asks for each password twice (12 characters or more). There are no default accounts. For testing I use these three, all with the password `hariz123456789`:

   ```powershell
   .venv\Scripts\replan add-staff hariz.planner --role planner --name "Hariz Planner"
   .venv\Scripts\replan add-staff hariz.admin --role admin --name "Hariz Admin"
   .venv\Scripts\replan add-staff hariz.viewer --role viewer --name "Hariz Viewer"
   ```

   That password is only for trying it out on your own machine. Use your own for anything real.

4. Start the simulator from its own folder. It uses port 8090. My Capstone 2 app uses the same port, so stop that one first.

   ```powershell
   docker compose -f ..\factory-sim\docker-compose.yml up -d --build
   ```

5. Start the replanner and open http://127.0.0.1:8095:

   ```powershell
   .venv\Scripts\replan start
   ```

   Or run it in Docker with `docker compose up -d --build`. That starts the database and the app together.

If port 8090 is taken, run the simulator on another port and put that address in `SIM_URL` in `.env`.

| Command | What it does |
| --- | --- |
| `replan evaluate reading` | How well the messages in `eval/messages` are understood, with and without the AI |
| `replan evaluate costs` | Total cost against the baseline client on the practice and made-up scenarios |
| `replan evaluate explanations` | Plays a scenario with the AI and counts the explanations that were rejected |
| `replan load-test hariz.planner` | Opens the pages as 50 planners at once. The app has to be running |
| `pytest` | Tests. They use their own database, so your data is safe |

## Using it

**Today** shows what needs a decision, the plan in words and the orders to watch. Approve or decline each item, then send the plan. "Send without the undecided items" makes a new plan that leaves them out, checks it, and sends that one.

**Messages** shows what was understood from each message. "Used, please confirm" means it's already in the plan, because waiting could cost a day. "Not used until someone confirms" means it looked wrong, came from an odd sender or tried to give orders.

**What changed** puts any two plans side by side: the reason for the new plan, the orders that moved, the purchases and the order of work.

**Orders, Materials, Stations** and **Results** are the detail behind the plan. **Ask** answers questions such as "what if S2 stops for 2 days". A stop is tried from tomorrow, because the factory itself tells us today's capacity. It only reads and can't send or approve anything.

The pages update by themselves when a new plan is ready.

With the automatic clock, `SEND_MODE=auto` sends the plan 20 seconds before the day ends if nobody did. Anything that's still undecided is left out. With `SEND_MODE=person` a planner sends every plan, and a day without a plan is marked as never sent.

## When not to trust it

- **A vague message.** "Maybe two days" is planned as two and a half. The real repair can take longer.
- **Materials that only come from overseas.** IC-WIFI, IC-WIFI2 and DISPLAY take 14 to 15 working days. When those run out, the plan can only choose which order is late.
- **Late penalties near the end.** The plan looks to the last day of the scenario and no further.
- **A message that's fixed already.** The AI once read "fixed already, no action needed" as a breakdown of 0 days. It does nothing to the plan, but it shows up on Messages as used.
- **The AI's wording.** Numbers and names are checked, the sentence around them isn't. In testing the small local model wrote "each day" about a total. The tables are the truth.
- **The cost doesn't include what materials cost.** The simulator doesn't count the purchase price, so a dearer local supplier looks free in the score. The page shows the spend next to it.

## Built, and only designed

Built: everything above. Only designed:

- several web processes at once. The rate limits and the page cache live in memory, so this runs as one web process. One worker is enough because only one plan counts at a time.
- sign-in with the company's own accounts
- emails or Telegram messages when something needs a decision

## How this was built

I used Claude Code for most of the code, the tests and the first version of these documents, working from the assignment's README. [What has been measured and what hasn't](docs/evaluation.md) is kept apart on purpose.

## Documents

- [Design](docs/design.md)
- [Security, load and AI harness](docs/security-load-harness.md)
- [Evaluation](docs/evaluation.md)
- [Cost](docs/cost.md)

MIT licence, see [LICENSE](LICENSE). The simulator belongs to the course and isn't part of this repository.
