"""pin-agents: one Hermes agent per pinned chat.

`hermes pin-agents setup`   install the 2-minute sync cron job (script-only, no LLM)
`hermes pin-agents sync`    reconcile pinned chats with agents now (--dry-run to preview)
`hermes pin-agents status`  list managed agents
`hermes pin-agents seed X`  (internal) run agent X's first Bot Chat turn
`hermes pin-agents teardown` remove the cron job (agents stay)
`/pin-agents`               slash command: status, or `/pin-agents sync`
"""
from __future__ import annotations

from pathlib import Path

try:
    from . import pin_agents_core as core
except ImportError:  # imported outside a package (e.g. pytest collecting the repo root)
    import pin_agents_core as core  # type: ignore[no-redef]


def _cli(args) -> int:
    sub = getattr(args, "pin_agents_cmd", None)
    if sub == "sync":
        lines = core.sync(dry_run=getattr(args, "dry_run", False), quiet=getattr(args, "quiet", False),
                          only=getattr(args, "only", None))
        if not core.is_root() and not getattr(args, "quiet", False):
            print("pin-agents only runs from the default profile; nothing to do here.")
        for line in lines:
            print(line)
        return 0
    if sub == "status":
        print(core.status())
        return 0
    if sub == "seed":
        core.seed_agent(args.name)
        return 0
    if sub == "setup":
        print(core.install_cron(getattr(args, "schedule", "every 2m")))
        return 0
    if sub == "teardown":
        print(core.remove_cron())
        return 0
    print("usage: hermes pin-agents {setup,sync,status,teardown}")
    return 1


def _argparse(sp) -> None:
    subs = sp.add_subparsers(dest="pin_agents_cmd")
    p = subs.add_parser("sync", help="Create agents for newly pinned chats, retire unpinned ones")
    p.add_argument("--dry-run", action="store_true", help="Only print what would change")
    p.add_argument("--quiet", action="store_true", help="No output unless something changed")
    p.add_argument("--only", metavar="SESSION_ID", help="Act on one pinned session only (testing)")
    subs.add_parser("status", help="List pinned-chat agents")
    p = subs.add_parser("seed", help="(internal) run an agent's first Bot Chat turn")
    p.add_argument("name")
    p = subs.add_parser("setup", help="Install the sync cron job")
    p.add_argument("--schedule", default="every 2m")
    subs.add_parser("teardown", help="Remove the sync cron job (agents are kept)")
    sp.set_defaults(func=_cli)


def _slash(raw_args: str) -> str:
    arg = (raw_args or "").strip().lower()
    if arg == "sync":
        lines = core.sync()
        return "\n".join(lines) or "Nothing to change. Every pinned chat already has its agent."
    if arg in ("dry-run", "plan"):
        return "\n".join(core.sync(dry_run=True)) or "Nothing would change."
    return core.status()


def register(ctx) -> None:
    ctx.register_cli_command(name="pin-agents", help="One agent per pinned chat",
                             setup_fn=_argparse, handler_fn=_cli)
    ctx.register_hook("on_session_end", core.refresh_roster_cache)
    ctx.register_command("pin-agents", handler=_slash,
                         description="Pinned-chat agents: status | sync | plan")
    skills = Path(__file__).parent / "skills"
    if skills.is_dir():
        for child in sorted(skills.iterdir()):
            if (child / "SKILL.md").exists():
                ctx.register_skill(child.name, child / "SKILL.md")
