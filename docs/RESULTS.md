# Memory benchmark, 27 December 2026

Made with `nightshift bench`. It uses no model, and gives the same numbers every time.

A fixed set of rules (`rules.py`) works the incidents instead of Claude. The rules recognise a fault when they read the
right log, but do not know where to look, so memory is the only thing that can make them faster. **These numbers describe
the memory, not how well a model does.** `nightshift bench --live` measures a real model with and without memory. No live
results are published here yet.

1,000 simulated rotations of 20 incidents. All three agents face the same 20,000 incidents.

**What memory returns**

| Question | Result |
|---|---|
| The same problem was solved before. Is it among the suggestions for the alert? | 98.4% (8,847 of 8,988) |
| After reading the error, is it the first result? | 100.0% (8,988 of 8,988) |
| A remembered fix no longer works. Is it marked as changed? | 100.0% (4,146 of 4,146) |
| A remembered fix still works. Is it marked as changed by mistake? | 3.6% (1,849 of 51,793) |

**What that does for a fixed set of rules**

| Incident | Agent | Incidents | Solved | Tool calls to clear the alert, average | Wrong actions per 100 |
|---|---|---|---|---|---|
| first time | no memory | 10,313 | 100.0% (10,313 of 10,313) | 6.0 | 0.0 |
| first time | memory, trusted blindly | 10,313 | 100.0% (10,313 of 10,313) | 10.7 | 186.5 |
| first time | memory, checked first | 10,313 | 100.0% (10,313 of 10,313) | 7.0 | 0.0 |
| repeat | no memory | 8,988 | 100.0% (8,988 of 8,988) | 6.0 | 0.0 |
| repeat | memory, trusted blindly | 8,988 | 100.0% (8,988 of 8,988) | 5.6 | 130.9 |
| repeat | memory, checked first | 8,988 | 100.0% (8,988 of 8,988) | 3.8 | 0.0 |
| repeat, but the old fix no longer works | no memory | 699 | 100.0% (699 of 699) | 6.7 | 0.0 |
| repeat, but the old fix no longer works | memory, trusted blindly | 699 | 100.0% (699 of 699) | 15.6 | 311.0 |
| repeat, but the old fix no longer works | memory, checked first | 699 | 100.0% (699 of 699) | 6.4 | 0.0 |

## Reading it

- **Memory pays off on repeats and costs a little on new faults.** Repeats take 3.8 calls instead of 6.0. Faults never seen
  before take 7.0 instead of 6.0, because the agent rules out what it remembers first.
- **Trusting memory blindly is worse than having none.** Several faults set off the same alert, so repeating the last fix is
  often a wrong action on a live system. It is slower too, except on plain repeats.
- **1.6% of past incidents are not suggested at first.** Only five suggestions are shown for an alert, and some alerts have
  more possible causes than that. Searching for the error text finds them.
- **3.6% of working fixes are marked as changed.** The service really was rebuilt, but not in a way that broke that fix. The
  agent is told to look again, which costs a call.
- **100% of broken fixes are marked** because every rebuild in this simulation changes a setting or a dependency. A change
  in behaviour with no deploy, setting or dependency change would be missed.
