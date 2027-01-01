# Hermes Lean

*A minimalist mode for Hermes Agent, enabled per chat.*

**Keep the infrastructure. Loosen the harness.**

Lean lets the model decide which skills to read. Your full skill catalog, tools and permissions stay in place.

Try Lean when you trust a frontier model to plan the work and check its own results. Smaller models built for speed may do better with Hermes' default guidance.

```sh
hermes plugins install m33r13/lean-for-hermes --enable
```

Restart Hermes Desktop. In a new local chat, send `/lean` and wait for `Lean activated.` before your first task. Other chats keep their usual settings.

![Rendered example: /lean returns “Lean activated.” and the optional Lean button turns blue before the first task.](docs/lean.png)

[Install & compatibility](docs/setup.md) · [Experiment notes](docs/experiments.md) · [MIT](LICENSE)

Did Lean help, or did you miss a skill? Tell us in a GitHub issue.
