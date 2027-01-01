# When did Lean help?

In one trial we asked Hermes to announce a meeting time change. Standard Hermes read five skills. Lean read none. Both wrote the same sentence. The five reads ran together, so they didn't cost five extra model round trips.

## Same catalog, different guidance

These experiments used an early internal build, not the public release. We used 67 synthetic skills and ran each condition once: one ten-turn handoff and three separate chats. All 13 final replies matched across conditions.

| Across 13 turns | Standard | Lean | Lean with 12 descriptions removed |
| --- | ---: | ---: | ---: |
| Skill reads | 34 | 9 | 8 |
| Model requests | 31 | 29 | 29 |
| Total input tokens | 227,974 | 148,165 | 144,007 |
| Uncached input tokens | 24,611 | 19,725 | 21,027 |

Removing descriptions sometimes made a skill harder to find. In one case the model fetched the whole catalog to identify a skill by its method. Lean keeps the descriptions.

## What did we lose?

In a separate SQL exercise, both modes fixed the query and passed all ten hidden tests. Only standard Hermes reproduced the original bug first. If you need that evidence, ask for it explicitly.

These small trials don't establish equal quality, faster responses or lower bills. Input totals count repeated history. Uncached input subtracts reported cache hits. The ten handoff turns shared context.

If you try both modes, tell us which step Lean saved you, or which step you wish it had taken. A short, anonymized example is enough.
