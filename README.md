# pin-agents

A [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin. Pin a chat and you get an agent for it. Unpin it and the agent is backed up and removed.

Each agent is a real Hermes agent (profile) with its own Bot Chat, so you can `@mention` them and they can hand work to each other with `message_agent`. Say you have a morning digest landing in one agent's chat. You type "send 2 to infra-cost", and that agent writes a brief and sends it to the right teammate. The reply comes back to the digest chat.

## What happens when you pin a chat

Every 2 minutes a script-only cron job (no LLM call) compares pinned chats in the default profile with the agents it manages. For a newly pinned chat called "Infra Cost" it:

1. Runs `hermes profile create infra-cost --clone`. Config, SOUL, skills, memory and plugins come from your default profile. Logins are shared, not copied.
2. Exports the pinned chat to `~/.hermes/profiles/infra-cost/pin-agent/origin.md`.
3. Adds a marked block to the agent's `SOUL.md` that says what the agent owns and where its history lives.
4. Writes the Agents-view metadata (`ui_meta.hermes-bots` in `profile.yaml`: title, role, a "Pinned" section). The agent then appears in the Desktop Agents sidebar and in every teammate roster.
5. Copies the root `shell-hooks-allowlist.json`, so shell hooks you already approved (a memory layer, say) keep working in the agent.
6. Starts the agent's first Bot Chat turn in the background. The agent reads its origin chat and posts a "where things stand" brief. Its `ROLE:` line becomes the role teammates see.

## What happens when you unpin

The chat has to stay unpinned for two sync runs in a row, so a misclick does nothing. After that the plugin:

1. Exports the agent's Bot Chat to markdown.
2. Archives what is unique to the agent: memories, SOUL, cron jobs, a consistent `state.db` snapshot, and any skills it created or edited. Untouched cloned skills and plugins are left out, because the root still has them.
3. Runs `hermes profile delete <agent> --yes`.

Backups go to `~/.hermes/plugin-data/pin-agents/retired/`. If you pin the same chat again, the new agent gets its earlier Bot Chat as context in `pin-agent/previous-botchat/`.

The plugin only deletes agents it created itself. These are tracked in `~/.hermes/plugin-data/pin-agents/registry.json`.

## Install

```bash
cd / && hermes plugins install kiraa06/hermes-pin-agents --enable
hermes pin-agents setup          # creates the "pin-agents sync" cron job (every 2m)
hermes pin-agents sync --dry-run # preview
hermes pin-agents sync           # or wait for the cron
hermes gateway restart           # once, so the gateway loads the roster hook (see below)
```

## Commands

| Command | What it does |
|---|---|
| `hermes pin-agents setup [--schedule "every 2m"]` | Installs the sync cron job and its script in `~/.hermes/scripts/` |
| `hermes pin-agents sync [--dry-run] [--only SESSION_ID]` | Reconciles now |
| `hermes pin-agents status` | Lists managed agents, their status and role |
| `hermes pin-agents teardown` | Removes the cron job. Agents stay. |
| `/pin-agents` · `/pin-agents sync` · `/pin-agents plan` | The same, from inside a chat |

The plugin also ships the `pin-agents:delegate` skill. It tells an agent how to route "do 2 and 4" style requests: pick the teammate by role, write a self-contained brief, send it with `message_agent`, and report who got what.

## Roster cache workaround

Bot Chat turns run inside the long-lived gateway. Hermes caches each agent's teammate section once per gateway process. When an agent is added later, older agents' prompts do rebuild (the capability epoch changes), but the rebuild reads the stale cached section, so they never see the new teammate. The plugin registers an `on_session_end` hook that clears that cache after every turn, so the next prompt build re-probes the roster. That is why the install steps restart the gateway once. The hook only helps with `plugins.isolation: in_process` (the default). Under `host` isolation, hooks run in a separate process and new agents only show up after a gateway restart.

## Notes

- Only the default profile manages agents. If a cloned agent carries this plugin, the plugin does nothing there.
- Seeding costs one LLM turn per new agent, and it reads the whole exported chat. Long chats take a few minutes.
- `message_agent` exists only in Bot Chats. Delegate from an agent's Bot Chat, not from an ordinary session.
- Agent names are slugs of the chat title (`MIS Verse` → `mis-verse`). Renaming a pinned chat later does not rename its agent.

## Tests

```bash
python -m pytest tests -q
```

MIT licensed.
