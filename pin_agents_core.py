"""pin-agents core: keep one Hermes agent per pinned chat in the default profile.

Everything here runs as plain functions so the CLI (`hermes pin-agents ...`), the slash command
and the cron script share one code path. Only the default (root) profile manages agents; a cloned
agent that happens to carry this plugin is a no-op.
"""
from __future__ import annotations

import datetime as _dt
import fcntl
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import time
from contextlib import contextmanager
from pathlib import Path

PLUGIN = "pin-agents"
SECTION_ID = "pin-agents"
SECTION_NAME = "Pinned"
SOUL_MARK_BEGIN = "<!-- pin-agents:begin -->"
SOUL_MARK_END = "<!-- pin-agents:end -->"
RESERVED = {"default", "hermes", "all", "everyone"}
UNPIN_CONFIRM_RUNS = 2  # a chat must be seen unpinned this many syncs in a row before its agent goes


# ── paths ──────────────────────────────────────────────────────────────────────────────────────────

def root_home() -> Path:
    try:
        from hermes_constants import get_default_hermes_root
        return Path(get_default_hermes_root())
    except Exception:
        return Path(os.path.expanduser("~/.hermes"))


def active_home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes"))


def is_root() -> bool:
    try:
        return active_home().resolve() == root_home().resolve()
    except Exception:
        return False


def data_dir() -> Path:
    d = root_home() / "plugin-data" / PLUGIN
    d.mkdir(parents=True, exist_ok=True)
    return d


def profile_dir(name: str) -> Path:
    return root_home() / "profiles" / name


def hermes_bin() -> str:
    cand = Path(sys.executable).parent / "hermes"
    if cand.exists():
        return str(cand)
    return shutil.which("hermes") or "hermes"


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def log(msg: str) -> None:
    with open(data_dir() / "sync.log", "a") as fh:
        fh.write(f"{now_iso()} {msg}\n")


# ── registry ───────────────────────────────────────────────────────────────────────────────────────

def registry_path() -> Path:
    return data_dir() / "registry.json"


def load_registry() -> dict:
    p = registry_path()
    if p.exists():
        try:
            return json.loads(p.read_text())
        except Exception:
            pass
    return {"agents": {}}


def save_registry(reg: dict) -> None:
    p = registry_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(reg, indent=2, sort_keys=True))
    tmp.replace(p)


@contextmanager
def registry_txn():
    """Locked load-modify-save. Every registry write goes through here, because detached seed
    processes and the sync run update it concurrently (a stale in-memory copy loses updates)."""
    fh = open(data_dir() / "registry.lock", "w")
    fcntl.flock(fh, fcntl.LOCK_EX)
    try:
        reg = load_registry()
        yield reg
        save_registry(reg)
    finally:
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


@contextmanager
def sync_lock():
    fh = open(data_dir() / "sync.lock", "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        yield False
        return
    try:
        yield True
    finally:
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


# ── pinned sessions ────────────────────────────────────────────────────────────────────────────────

def pinned_sessions() -> list[dict]:
    """Pinned, live, user-facing sessions of the default profile (read-only)."""
    db = root_home() / "state.db"
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(sessions)")}
        where = ["pinned = 1"]
        if "archived" in cols:
            where.append("coalesce(archived,0) = 0")
        if "hidden" in cols:
            where.append("coalesce(hidden,0) = 0")
        rows = con.execute(
            f"select id, coalesce(title,''), coalesce(message_count,0) from sessions where {' and '.join(where)}"
        ).fetchall()
    finally:
        con.close()
    return [{"id": r[0], "title": r[1].strip() or r[0][:12], "messages": r[2]} for r in rows]


# ── naming ─────────────────────────────────────────────────────────────────────────────────────────

def slugify(title: str) -> str:
    import unicodedata
    title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    s = re.sub(r"-{2,}", "-", s)[:40].strip("-")
    if not s or not s[0].isalnum():
        s = f"pin-{s}" if s else "pin-agent"
    if s in RESERVED:
        s = f"{s}-agent"
    return s


def pick_name(title: str, taken: set[str]) -> str:
    base = slugify(title)
    name, i = base, 2
    while name in taken or profile_dir(name).exists():
        name = f"{base}-{i}"
        i += 1
    return name


# ── shelling out to hermes ─────────────────────────────────────────────────────────────────────────

def run(args: list[str], *, timeout: int = 300, env: dict | None = None) -> subprocess.CompletedProcess:
    full_env = dict(os.environ)
    full_env.pop("HERMES_HOME", None)  # always act from the root install
    if env:
        full_env.update(env)
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, cwd="/", env=full_env)


# ── profile.yaml ui_meta ───────────────────────────────────────────────────────────────────────────

def write_ui_meta(name: str, title: str, description: str) -> None:
    import yaml

    path = profile_dir(name) / "profile.yaml"
    data = {}
    if path.exists():
        data = yaml.safe_load(path.read_text()) or {}
    ui = data.get("ui_meta") if isinstance(data.get("ui_meta"), dict) else {}
    bots = ui.get("hermes-bots") if isinstance(ui.get("hermes-bots"), dict) else {}
    bots.update({
        "title": title,
        "description": description,
        "sectionId": SECTION_ID,
        "sectionName": SECTION_NAME,
    })
    bots.setdefault("created", int(time.time() * 1000))
    ui["hermes-bots"] = bots
    data["ui_meta"] = ui
    revs = data.get("_ui_meta_revisions") if isinstance(data.get("_ui_meta_revisions"), dict) else {}
    revs["hermes-bots"] = int(revs.get("hermes-bots", 0) or 0) + 1
    data["_ui_meta_revisions"] = revs
    data["description"] = description
    data["description_auto"] = False
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
    tmp.replace(path)


# ── SOUL addendum ──────────────────────────────────────────────────────────────────────────────────

def soul_block(title: str, session_id: str, context_dir: Path) -> str:
    return f"""{SOUL_MARK_BEGIN}
## Your role: the "{title}" agent

You are the agent for the user's pinned chat "{title}". You were created from that chat
(session {session_id} in the default profile) so other agents can hand you work in this area.

- Your history before you became an agent is in `{context_dir}/origin.md` (an export of the
  pinned chat). If `{context_dir}/previous-botchat/` exists, it holds your Bot Chat from an
  earlier time this chat was pinned. Read the relevant part with read_file before acting on anything that depends on
  past decisions. Do not assume; check it.
- Teammates (other pinned-chat agents) may message you. Do the work in your area, then reply
  with the outcome: what you did, what is verified, what is left. If the ask belongs to another
  area, say so and name the teammate.
- When the user asks you to delegate, hand off or "send N to <someone>", load the skill
  `pin-agents:delegate` and follow it.
{SOUL_MARK_END}
"""


def write_soul_block(name: str, block: str) -> None:
    soul = profile_dir(name) / "SOUL.md"
    text = soul.read_text() if soul.exists() else ""
    pat = re.compile(re.escape(SOUL_MARK_BEGIN) + r".*?" + re.escape(SOUL_MARK_END) + r"\n?", re.S)
    text = pat.sub("", text).rstrip() + "\n\n" + block
    soul.write_text(text)


# ── context export ─────────────────────────────────────────────────────────────────────────────────

def export_session_md(session_id: str, dest: Path) -> Path | None:
    """Export one default-profile session to dest/origin.md. Returns the path or None."""
    dest.mkdir(parents=True, exist_ok=True)
    tmpdir = dest / "_export"
    shutil.rmtree(tmpdir, ignore_errors=True)
    tmpdir.mkdir()
    r = run([hermes_bin(), "sessions", "export", "--format", "md", "--session-id", session_id,
             "--lineage", "logical", "--yes", str(tmpdir)], timeout=300)
    files = sorted(tmpdir.glob("*.md"))
    if r.returncode != 0 or not files:
        log(f"export {session_id} failed rc={r.returncode}: {(r.stderr or r.stdout)[-400:]}")
        shutil.rmtree(tmpdir, ignore_errors=True)
        return None
    out = dest / "origin.md"
    with open(out, "w") as fh:
        for f in files:
            fh.write(f.read_text())
            fh.write("\n")
    shutil.rmtree(tmpdir, ignore_errors=True)
    return out


# ── create / seed / retire ─────────────────────────────────────────────────────────────────────────

def create_agent(session: dict, name: str) -> dict:
    title = session["title"]
    desc = f"Agent for the pinned chat \"{title}\"."
    r = run([hermes_bin(), "profile", "create", name, "--clone", "--description", desc], timeout=300)
    if r.returncode != 0 or not profile_dir(name).exists():
        raise RuntimeError(f"profile create {name} failed: {(r.stderr or r.stdout)[-600:]}")
    ctx_dir = profile_dir(name) / "pin-agent"
    # shell hooks (e.g. a memory layer) are allowlisted per profile; carry the root's consent over
    allow = root_home() / "shell-hooks-allowlist.json"
    if allow.exists():
        shutil.copy2(allow, profile_dir(name) / "shell-hooks-allowlist.json")
    export_session_md(session["id"], ctx_dir)
    write_soul_block(name, soul_block(title, session["id"], ctx_dir))
    write_ui_meta(name, title, desc)
    return {"profile": name, "title": title, "session_id": session["id"],
            "created_at": now_iso(), "status": "seeding", "description": desc}


SEED_PROMPT = """You have just been created as the agent for the user's pinned chat "{title}".
Your earlier history is exported at {origin}. Read it (use read_file with offset/limit; it can be long,
so skim the start, then focus on the last third where the current state is).

Then reply with exactly this shape, nothing before it:

ROLE: <one sentence, max 25 words, saying what work you own, concrete nouns (repos, systems, reports)>

Where things stand
- 4 to 8 bullets: what was built or decided, what is in flight, open questions, next steps. Cite file
  paths, ticket keys or commands from the transcript where they exist. Only state what the transcript shows.

Write in the user's preferred style: plain short sentences, no filler."""


def seed_agent(name: str) -> None:
    """Run the first Bot Chat turn (blocking). Called in a detached child by `sync`."""
    reg = load_registry()
    entry = next((e for e in reg["agents"].values() if e.get("profile") == name), None)
    if not entry:
        return
    origin = profile_dir(name) / "pin-agent" / "origin.md"
    prompt = SEED_PROMPT.format(title=entry["title"], origin=origin)
    r = run([hermes_bin(), "-p", name, "chat", "-c", "Bot Chat", "--create-if-missing", "--in",
             os.path.expanduser("~"), "--format", "stream-json", "-q", prompt], timeout=1500)
    text = ""
    for line in (r.stdout or "").splitlines():
        try:
            ev = json.loads(line)
        except Exception:
            continue
        if ev.get("type") == "result":
            text = ev.get("text") or ""
    m = re.search(r"^ROLE:\s*(.+)$", text, re.M)
    with registry_txn() as reg:
        for e in reg["agents"].values():
            if e.get("profile") == name and e.get("status") != "retired":
                if m:
                    e["description"] = m.group(1).strip()[:300]
                    write_ui_meta(name, e["title"], e["description"])
                e["status"] = "ready" if r.returncode == 0 else "seed-failed"
                e["seeded_at"] = now_iso()
    log(f"seeded {name} rc={r.returncode} role={'yes' if m else 'no'}")


def spawn_seed(name: str) -> None:
    logf = open(data_dir() / f"seed-{name}.log", "w")
    env = dict(os.environ)
    env.pop("HERMES_HOME", None)
    subprocess.Popen([hermes_bin(), "pin-agents", "seed", name], stdout=logf, stderr=subprocess.STDOUT,
                     cwd="/", env=env, start_new_session=True)


def _changed_skill_dirs(pdir: Path) -> list[Path]:
    """Skill dirs in the agent that are new or edited compared with the root profile's copy.
    Untouched clones are skipped: they are 100+ MB and the root still has them."""
    out: list[Path] = []
    pskills, rskills = pdir / "skills", root_home() / "skills"
    if not pskills.is_dir():
        return out
    for md in pskills.rglob("SKILL.md"):
        rel = md.relative_to(pskills)
        twin = rskills / rel
        try:
            same = twin.is_file() and twin.read_bytes() == md.read_bytes()
        except Exception:
            same = False
        if not same:
            out.append(md.parent)
    return out


def _bot_chat_id(pdir: Path) -> str | None:
    db = pdir / "state.db"
    if not db.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
        row = con.execute("select id from sessions where title = 'Bot Chat' order by started_at desc limit 1").fetchone()
        con.close()
        return row[0] if row else None
    except Exception:
        return None


def retire_agent(entry: dict) -> str:
    """Back up what is unique to the agent, then delete the profile."""
    name = entry["profile"]
    pdir = profile_dir(name)
    backups = data_dir() / "retired"
    backups.mkdir(exist_ok=True)
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    archive = backups / f"{name}-{stamp}.tar.gz"
    if pdir.exists():
        # readable copy of the Bot Chat, for a later re-pin of the same chat
        sid = _bot_chat_id(pdir)
        chat_dir = backups / f"{name}-{stamp}-botchat"
        if sid:
            r = run([hermes_bin(), "-p", name, "sessions", "export", "--format", "md", "--session-id", sid,
                     "--lineage", "logical", "--yes", str(chat_dir)], timeout=300)
            if r.returncode != 0 or not any(chat_dir.glob("*.md")):
                log(f"botchat export {name} failed rc={r.returncode}: {(r.stderr or r.stdout)[-300:]}")
        # consistent single-file copy of the session db (no -wal/-shm juggling)
        snap = backups / f".{name}-{stamp}-state.db"
        try:
            src = sqlite3.connect(f"file:{pdir / 'state.db'}?mode=ro", uri=True, timeout=30)
            dst = sqlite3.connect(snap)
            src.backup(dst)
            dst.close()
            src.close()
        except Exception as exc:
            log(f"state.db snapshot {name} failed: {exc}")
        skip = {"cache", "audio_cache", "image_cache", "logs", "home", "workspace", "plugins", "skills",
                "state.db", "state.db-wal", "state.db-shm"}
        with tarfile.open(archive, "w:gz") as tar:
            for child in pdir.iterdir():
                if child.name in skip or child.name.endswith((".lock", ".pid", ".sock")):
                    continue
                tar.add(child, arcname=f"{name}/{child.name}")
            for sk in _changed_skill_dirs(pdir):
                tar.add(sk, arcname=f"{name}/{sk.relative_to(pdir)}")
            if snap.exists():
                tar.add(snap, arcname=f"{name}/state.db")
        snap.unlink(missing_ok=True)
        r = run([hermes_bin(), "profile", "delete", name, "--yes"], timeout=300)
        if r.returncode != 0:
            raise RuntimeError(f"profile delete {name} failed: {(r.stderr or r.stdout)[-600:]}")
    return str(archive)


# ── sync ───────────────────────────────────────────────────────────────────────────────────────────

def plan(reg: dict, pinned: list[dict]) -> tuple[list[dict], list[dict]]:
    """(sessions needing an agent, registry entries whose chat is no longer pinned)."""
    live = {e["session_id"] for e in reg["agents"].values() if e.get("status") != "retired"}
    pinned_ids = {s["id"] for s in pinned}
    to_create = [s for s in pinned if s["id"] not in live]
    to_retire = [e for e in reg["agents"].values()
                 if e.get("status") != "retired" and e["session_id"] not in pinned_ids]
    return to_create, to_retire


def sync(*, dry_run: bool = False, quiet: bool = False, only: str | None = None) -> list[str]:
    if not is_root():
        return []
    out: list[str] = []
    with sync_lock() as got:
        if not got:
            return ["another sync is running"] if not quiet else []
        reg = load_registry()
        pinned = pinned_sessions()
        to_create, to_retire = plan(reg, pinned)
        if only:  # testing aid: act on one session id only
            to_create = [s for s in to_create if s["id"] == only]
            to_retire = [e for e in to_retire if e["session_id"] == only]
        pinned_ids = {s["id"] for s in pinned}

        if not dry_run:
            # pinned again before the confirm window ran out: reset the counter
            with registry_txn() as live:
                for e in live["agents"].values():
                    if e.get("status") != "retired" and e["session_id"] in pinned_ids and e.get("unpinned_seen"):
                        e["unpinned_seen"] = 0

        taken = {e["profile"] for e in reg["agents"].values() if e.get("status") != "retired"}
        for s in to_create:
            name = pick_name(s["title"], taken)
            if dry_run:
                out.append(f"would create @{name} for pinned chat \"{s['title']}\"")
                continue
            try:
                prev = reg["agents"].get(s["id"])
                entry = create_agent(s, name)
                if prev and prev.get("status") == "retired" and prev.get("backup"):
                    entry["previous_backup"] = prev["backup"]
                    old_chat = Path(prev["backup"].replace(".tar.gz", "-botchat"))
                    if old_chat.is_dir():
                        shutil.copytree(old_chat, profile_dir(name) / "pin-agent" / "previous-botchat",
                                        dirs_exist_ok=True)
                with registry_txn() as live:
                    live["agents"][s["id"]] = entry
                taken.add(name)
                spawn_seed(name)
                out.append(f"created @{name} for pinned chat \"{s['title']}\" (seeding its Bot Chat)")
                log(f"created {name} for {s['id']}")
            except Exception as exc:
                out.append(f"failed to create agent for \"{s['title']}\": {exc}")
                log(f"create failed {s['id']}: {exc}")

        for e in to_retire:
            seen = int(e.get("unpinned_seen", 0)) + 1
            if dry_run:
                out.append(f"would retire @{e['profile']} (\"{e['title']}\" unpinned, seen {seen}/{UNPIN_CONFIRM_RUNS})")
                continue
            with registry_txn() as live:
                live["agents"][e["session_id"]]["unpinned_seen"] = seen
            if seen < UNPIN_CONFIRM_RUNS:
                continue
            try:
                archive = retire_agent(e)
                with registry_txn() as live:
                    live["agents"][e["session_id"]].update(status="retired", retired_at=now_iso(), backup=archive)
                out.append(f"retired @{e['profile']} (\"{e['title']}\" was unpinned). Backup: {archive}")
                log(f"retired {e['profile']} backup={archive}")
            except Exception as exc:
                out.append(f"failed to retire @{e['profile']}: {exc}")
                log(f"retire failed {e['profile']}: {exc}")
    return out


def status() -> str:
    reg = load_registry()
    rows = sorted(reg["agents"].values(), key=lambda e: (e.get("status") == "retired", e["profile"]))
    if not rows:
        return "No pinned-chat agents yet. Pin a chat and run `hermes pin-agents sync` (or wait for the cron)."
    lines = ["| Agent | Pinned chat | Status | Role |", "|---|---|---|---|"]
    for e in rows:
        lines.append(f"| @{e['profile']} | {e['title']} | {e.get('status','?')} | {e.get('description','')} |")
    return "\n".join(lines)


# ── roster cache workaround ────────────────────────────────────────────────────────────────────────

def refresh_roster_cache(**_kwargs) -> None:
    """Hermes caches each Bot Chat's teammate section per gateway process, so agents created after
    the gateway started never show up in older agents' rosters (the capability epoch changes and the
    prompt rebuilds, but from the stale cached section). Clear that cache after each turn
    so the next prompt build sees the current roster. Cheap: one directory walk per profile on the
    next build."""
    try:
        from bots import roster_probe
    except Exception:
        return
    # Drop the per-process cache so the NEXT build re-probes (a refresh now would just cache the
    # current roster and go stale again when an agent is created before that build).
    reset = getattr(roster_probe, "_reset_cache_for_tests", None)
    if callable(reset):
        try:
            reset()
            return
        except Exception:
            pass
    root = root_home()
    homes = [root] + [d for d in sorted((root / "profiles").glob("*")) if d.is_dir()]
    for home in homes:
        try:
            roster_probe.get_bot_mode_protocol_section(str(home), force_refresh=True)
        except Exception:
            pass


# ── cron wiring ────────────────────────────────────────────────────────────────────────────────────

CRON_NAME = "pin-agents sync"
SCRIPT_NAME = "pin_agents_sync.sh"


def install_cron(schedule: str = "every 2m") -> str:
    scripts = root_home() / "scripts"
    scripts.mkdir(exist_ok=True)
    script = scripts / SCRIPT_NAME
    script.write_text(f"#!/bin/bash\n# installed by the pin-agents plugin\nunset HERMES_HOME\n"
                      f"exec \"{hermes_bin()}\" pin-agents sync --quiet\n")
    script.chmod(0o755)
    r = run([hermes_bin(), "cron", "list"], timeout=60)
    if CRON_NAME in (r.stdout or ""):
        return f"cron job '{CRON_NAME}' already exists; script refreshed at {script}"
    r = run([hermes_bin(), "cron", "create", schedule, "--name", CRON_NAME, "--script", SCRIPT_NAME,
             "--no-agent", "--deliver", "local", "--catch-up", "off"], timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f"cron create failed: {(r.stderr or r.stdout)[-600:]}")
    return f"created cron job '{CRON_NAME}' ({schedule}) running {script}"


def remove_cron() -> str:
    r = run([hermes_bin(), "cron", "remove", CRON_NAME], timeout=60)
    script = root_home() / "scripts" / SCRIPT_NAME
    script.unlink(missing_ok=True)
    return (r.stdout or r.stderr).strip() or "removed"
