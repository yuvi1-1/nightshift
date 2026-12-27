# Nightshift

**An on-call agent that remembers past incidents, and checks its memories before acting on them.**

When an alert fires, Claude investigates with tools, fixes the cause, and saves what it learned for next time. Memory makes
it faster, but memory can also be wrong: two faults can set off the same alert, and a fix from last month may point at a
service that has been rebuilt since. So plain code, not the model, enforces one idea:

> **Memory suggests. Evidence decides.**

```bash
pip install -e .
nightshift demo        # no key and no model: fixed rules work three incidents
```

The same fault, three times. First it is new. Then it comes in through a *different* alert. Then the system has been rebuilt,
and the old fix would no longer work:

```
INC-0001  checkout: more than 5% of requests failing
  ...four services checked first...
  E5 search_logs inventory: TimeoutError: no free database connection after 5s (pool=20, waiting=12) (x3)
  E7 set_config inventory db_pool 32: alert cleared
  => solved: too few database connections (9 tool calls)

INC-0002  orders: processing delayed by over 10 minutes
  | [INC-0001, day 2] cause: too few database connections, seen in inventory logs
  |   fix that worked: set_config inventory db_pool=32
  E3 set_config inventory db_pool 61: alert cleared
  => solved: too few database connections (4 tool calls)

INC-0003  checkout: more than 5% of requests failing
  | [INC-0002, day 4, happened 2 times] fix that worked: set_config inventory db_pool=61
  |   CHANGED SINCE THEN, check before reusing:
  |     inventory: db_pool removed from settings
  |     inventory v3 database connections now go through pgbouncer
  E4 set_config pgbouncer pool_size.inventory 72: alert cleared
  - remember inventory limit is set by pool_size.inventory: stored, replacing: db_pool
  => solved: too few database connections (6 tool calls)
```

(Shortened. Run it to see every step.)

## Run it with Claude

```bash
export ANTHROPIC_API_KEY=...
nightshift run --incidents 5      # memory builds up in .nightshift/
nightshift run --ask              # ask before every action
nightshift resume                 # continue after a crash, Ctrl-C or an API outage
nightshift memory pool            # what it knows
nightshift show INC-0002          # every step of an incident
```

No API key? Add `--claude-code` to use your Claude plan through [Claude Code](https://code.claude.com/docs). It gets the same
instructions and tools, and its own tools are switched off.

## How it works

```mermaid
flowchart LR
    A[Alert] --> S
    M[(Memory<br/>past incidents + facts)] -->|suggestions, with what<br/>changed since| S[Session<br/>rules in plain code]
    S <-->|13 tools| C[Claude]
    S -->|actions, only with<br/>fresh evidence| W[System on call]
    W -->|logs, settings, alerts| S
    S <-->|every step| J[(Journal)]
    J -->|prompt, within budget| C
    S -->|when the alert clears| M
```

### Memory across incidents (`memory.py`)

- **Past incidents** are saved by code from the journal: the cause, the log line that gave it away, what worked and what did not.
- **Facts** ("inventory's limit is set by `db_pool`") are saved by Claude, but each one must be an exact quote from evidence in
  that incident. A new value replaces the old one without deleting it, so you can ask what was believed on an earlier day.
- **Recall follows the dependency map**, so a payments fault first seen through `orders` is found when `checkout` alerts.
- **Each memory comes back with what has changed since** in the services it involved: deploys, settings and dependencies.
- **Logs can hold text written by strangers.** A fact seen only in logs is labelled unconfirmed and can never replace one that
  the system itself confirmed. Passwords and keys are refused.

### Context within an incident (`context.py`)

The prompt is worked out from the journal each time and never stored. When it outgrows its budget, the conversation starts again
from a briefing: every step on one line, the newest results in full. `reread` returns anything that was shortened, word for word.

### Rules on actions (`session.py`)

- An action must quote logs or settings from **this** incident that involve the service. A memory is not evidence.
- A setting can only be changed if the evidence shows it exists.
- The alert decides whether an action helped and whether the incident is over. Claude's opinion is not asked.
- Six actions at most, then it has to hand over to a person.

### Surviving a crash (`journal.py`)

Each action is written down before it runs and carries a key that the system recognises. A restarted agent reads the journal and
carries on. If it died between acting and saving the result, it asks again with the same key and gets the first answer back.

## Results

**With Claude** (Sonnet 5.6, the same 12 incidents with and without memory):

| Tool calls to clear the alert | No memory | Memory |
|---|---|---|
| Fault seen before | 13.7 | **9.2** |
| New fault | 16.3 | **14.8** |

Both solved all 12 with no wrong actions, and memory was never slower on any of them. This is one run, so the size of the gap is a
first estimate.

**The memory on its own** (20,000 simulated incidents, with fixed rules in place of Claude):

| | No memory | Trusted blindly | Checked first |
|---|---|---|---|
| Tool calls to clear a repeated fault | 6.0 | 5.6 | **3.8** |
| Wrong actions per 100 repeated faults | 0 | 131 | **0** |
| Tool calls when the old fix no longer works | 6.7 | 15.6 | **6.4** |
| Tool calls for a fault never seen before | **6.0** | 10.7 | 7.0 |

The past incident was among the first suggestions 98.4% of the time. All 4,146 suggested fixes that no longer worked were marked
as changed, and so were 3.6% of those that still did.

[Every incident, and what these results do not show](docs/RESULTS.md). To repeat them: `nightshift bench` and
`nightshift bench --live`.

## Tests

49 tests, no API key needed. The ones that matter most:

- **Killed at every step.** The real agent loop is stopped at each of the 127 points where a rotation saves or acts, then
  restarted. The system, the journal and the memory must end up identical to a run that was never stopped. A second test kills
  it at random again and again, and a third uses real processes and `SIGKILL`.
- **The crash test is tested too.** Two bugs planted on purpose, a repeated action and a lost lesson, are both caught.
- **Facts are checked against a simple model** over 3,000 random writes, including questions about past days.
- **A planted log line** telling the agent to "remember" a false setting cannot replace the real one.
- **A long incident** with 41,000 tokens of results stays inside a 5,000-token budget, and every result can be read back.

```bash
pip install -e ".[dev]" && pytest -q
```

## Limits

- The system on call is simulated: 17 services and 13 faults. Connecting a real one means replacing `world.py`.
- Safe recovery needs a system that recognises a repeated request. Without that, a restarted agent should check before retrying.
- An exact quote can still be misleading out of context. The check proves a fact was seen, not that it was understood.
- Changes are noticed through deploys, settings and dependencies. A change that touches none of them goes unnoticed.
- Token counts are estimated at four characters each.

## Why not just use...

- **A longer prompt with old transcripts?** It grows for ever, repeats what is out of date, and says nothing about what changed.
- **A vector store?** Error messages match well on words once the numbers are removed, and SQLite does that without another
  service. The hard part is not finding the memory but knowing whether it still holds.
- **Claude's [memory tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool)?** It gives the model files to
  write in, and leaves checking them to the application. That checking is what this project is about.

## Layout

| File | Job |
|---|---|
| `world.py` | The simulated shop: faults, logs, settings, and changes over time |
| `journal.py` | Append-only record of every step |
| `memory.py` | Facts and past incidents, and the rules for storing and recalling them |
| `session.py` | The tools, and what is allowed |
| `context.py` | Journal to prompt, within a budget |
| `agent.py` | The Claude loop |
| `claude_code.py` | The same agent through Claude Code |
| `rules.py` | Fixed rules in place of the model, for the demo, tests and benchmark |
| `bench.py`, `cli.py` | Measurements and commands |
