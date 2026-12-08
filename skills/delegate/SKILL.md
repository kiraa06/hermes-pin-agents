---
name: delegate
description: "Use when asked to delegate or hand off work to another agent. Routes it."
---

# Delegate work to a pinned-chat agent

The pin-agents plugin turns every pinned chat into an agent with its own Bot Chat. Your system
prompt lists them as teammates, with their roles.

The user may write things like "do 2 and 4", "send 3 to infra", "@hermes hand this off", or
"@billing check this". Your job is to get each item to the agent that owns that work.

## Steps

1. **Pin down the items.** If the user names numbers, take them from your own last message (the
   digest or list they are replying to). Restate each item to yourself in full: task, ticket keys,
   evidence, due date.
2. **Pick the owner.** Match each item against the teammate roster (name + role). Prefer the agent
   whose role names the repo, system or report involved. If two fit or none does, ask the user one
   short question instead of guessing. If the work is yours, do it yourself.
3. **Write a brief, not a forward.** The teammate cannot see your chat. Each `message_agent`
   message must stand alone:
   - What to do, in one or two sentences.
   - Context: ticket keys, task ids or links, file paths, the evidence you have, and dates.
   - Limits: read-only or allowed to change things. For task trackers, ticketing, git and cloud
     accounts, say "propose, don't apply" unless the user explicitly asked for the change.
   - What you need back (use `expecting`), e.g. "a drafted status note" or "root cause + fix".
4. **Send.** `message_agent(target="<agent>", message=..., expecting=...)`. One call can carry
   several targets. Delivery is fire-and-forget: you get `queued`, then the reply arrives as a
   completion notification.
5. **Report** one line per item: who got it and what they will send back. When replies land,
   summarise them and offer the next action.

## Rules

- Never forward the user's words verbatim. Compose the brief.
- Never send the same item to two agents.
- Agent-to-agent chains are capped (`gateway.bot_loop_guard.max_hops`, default 4). Do not bounce
  replies back and forth.
- If `message_agent` is not in your tools, you are not in a Bot Chat. Tell the user to send the
  request from an agent's Bot Chat, or to `@mention` the agent there.
