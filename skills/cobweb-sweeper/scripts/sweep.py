#!/usr/bin/env python3
"""Cobweb Sweeper: find Claude Code skills, agents, plugins and MCP servers unused for N days.

Commands:
  scan     report only, changes nothing
  remove   remove the given keys (reversible, a backup is written first)
  restore  undo a removal batch

Standard library only. Python 3.8+.
"""
import argparse
import datetime as dt
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

SELF = "cobweb-sweeper"
HOME = Path.home()
CONFIG = Path(os.environ.get("CLAUDE_CONFIG_DIR") or HOME / ".claude")
STATE_FILE = (CONFIG / ".claude.json") if os.environ.get("CLAUDE_CONFIG_DIR") else HOME / ".claude.json"
TRASH = CONFIG / "cobweb-sweeper-trash"
NOW = dt.datetime.now(dt.timezone.utc)
OFFICIAL_MARKETPLACES = {"claude-plugins-official", "claude-code-plugins", "anthropic-agent-skills",
                         "knowledge-work-plugins"}


# ---------- small helpers ----------

def read_json(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def parse_time(value):
    """Accept ISO strings or epoch milliseconds."""
    try:
        if isinstance(value, (int, float)):
            return dt.datetime.fromtimestamp(value / 1000, dt.timezone.utc)
        t = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)
    except (ValueError, OSError, OverflowError, TypeError):
        return None


def created_time(path):
    try:
        s = os.lstat(path)
    except OSError:
        return None
    ts = getattr(s, "st_birthtime", None)
    if ts is None:
        # st_ctime is creation time on Windows; on Linux mtime is the better guess.
        ts = s.st_ctime if os.name == "nt" else s.st_mtime
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc)


def is_link(path):
    if os.path.islink(path):
        return True
    try:
        attrs = getattr(os.lstat(path), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def frontmatter(path):
    try:
        text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return {}
    m = re.match(r"---\s*\n(.*?)\n---", text, re.S)
    if not m:
        return {}
    out, key = {}, None
    for line in m.group(1).splitlines():
        kv = re.match(r"([A-Za-z_-]+):\s*(.*)$", line)
        if kv:
            key, val = kv.group(1), kv.group(2).strip()
            out[key] = "" if re.fullmatch(r"[>|][+-]?", val) else val
        elif key and line.startswith((" ", "\t")):
            out[key] = (out[key] + " " + line.strip()).strip()
    return {k: v.strip().strip("\"'") for k, v in out.items()}


def mcp_slug(name):
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)


# ---------- usage history ----------

def collect_usage(since):
    """Return (events, earliest_timestamp, transcript_count). events: {(kind, name): count}."""
    events, seen, earliest, files = {}, set(), None, 0

    def hit(kind, name, uid):
        if not name or (kind, uid) in seen:
            return
        seen.add((kind, uid))
        events[(kind, name)] = events.get((kind, name), 0) + 1

    for path in (CONFIG / "projects").glob("**/*.jsonl"):
        files += 1
        try:
            handle = open(path, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                try:
                    obj = json.loads(line)
                    when = parse_time(obj.get("timestamp")) if obj.get("timestamp") else None
                except (ValueError, AttributeError):
                    continue
                if when is None:
                    continue
                if earliest is None or when < earliest:
                    earliest = when
                if when < since:
                    continue
                msg = obj.get("message")
                content = msg.get("content") if isinstance(msg, dict) else None
                uid = obj.get("uuid") or line
                if obj.get("type") == "user":
                    texts = [content] if isinstance(content, str) else [
                        b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text"]
                    for text in texts:
                        if text.lstrip().startswith("<command-"):
                            m = re.search(r"<command-name>/?([^<\s]+)</command-name>", text)
                            if m:
                                hit("skill", m.group(1), uid)
                elif obj.get("type") == "assistant" and isinstance(content, list):
                    for block in content:
                        if not isinstance(block, dict) or block.get("type") != "tool_use":
                            continue
                        name, inp, bid = block.get("name", ""), block.get("input") or {}, block.get("id") or uid
                        if name == "Skill":
                            hit("skill", str(inp.get("skill") or inp.get("command") or "").lstrip("/"), bid)
                        elif name in ("Agent", "Task"):
                            hit("agent", str(inp.get("subagent_type") or ""), bid)
                        elif name == "Read":
                            m = re.search(r"[\\/]skills[\\/]([^\\/]+)[\\/]SKILL\.md$", str(inp.get("file_path", "")))
                            if m:
                                hit("read", m.group(1), bid)
                        elif name.startswith("mcp__"):
                            parts = name.split("__")
                            if len(parts) >= 3:
                                hit("mcp", parts[1], bid)
    return events, earliest, files


# ---------- inventory ----------

def lock_dates():
    skills = read_json(HOME / ".agents" / ".skill-lock.json").get("skills") or {}
    return {k: v for k, v in skills.items() if isinstance(v, dict)}


def skill_dirs(root):
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if (p / "SKILL.md").is_file())


def find_skills(project):
    locks, items, roots = lock_dates(), [], [("user", CONFIG / "skills")]
    if project and (project / ".claude").resolve() != CONFIG.resolve():
        roots.append(("project", project / ".claude" / "skills"))
    for scope, root in roots:
        for path in skill_dirs(root):
            meta = frontmatter(path / "SKILL.md")
            lock = locks.get(path.name) if scope == "user" else None
            source = "Personal" if scope == "user" else "Personal (project)"
            if lock and lock.get("source"):
                source = "Personal (installed from %s)" % lock["source"]
                if str(lock["source"]).lower().startswith("anthropics/"):
                    source = "Claude (Anthropic repo)"
            names = {path.name, meta.get("name") or path.name}
            items.append({
                "key": "skill:%s:%s" % (scope, path.name), "kind": "Skill", "scope": scope,
                "name": path.name, "match": names, "path": str(path),
                "description": meta.get("description", ""), "source": source,
                "added": parse_time((lock or {}).get("installedAt")) or created_time(path),
            })
    return items


def find_agents(project):
    items, roots = [], [("user", CONFIG / "agents")]
    if project and (project / ".claude").resolve() != CONFIG.resolve():
        roots.append(("project", project / ".claude" / "agents"))
    for scope, root in roots:
        for path in sorted(root.glob("**/*.md")):
            meta = frontmatter(path)
            if not (meta.get("name") or meta.get("description")):
                continue  # a README or note, not an agent definition
            name = meta.get("name") or path.stem
            items.append({
                "key": "agent:%s:%s" % (scope, path.relative_to(root).as_posix()), "kind": "Agent",
                "scope": scope, "name": name, "match": {name}, "path": str(path),
                "description": meta.get("description", ""),
                "source": "Personal" if scope == "user" else "Personal (project)",
                "added": created_time(path),
            })
    return items


def desktop_config():
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or HOME / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = HOME / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config")
    return base / "Claude" / "claude_desktop_config.json"


def find_plugins():
    items = []
    installed = read_json(CONFIG / "plugins" / "installed_plugins.json").get("plugins") or {}
    for pid, entries in installed.items():
        name, _, market = pid.partition("@")
        for entry in entries if isinstance(entries, list) else [entries]:
            root = Path(entry.get("installPath") or "")
            known = bool(entry.get("installPath")) and root.is_dir()
            manifest = read_json(root / ".claude-plugin" / "plugin.json") if known else {}
            parts, servers, agents, has_hooks = set(), set(), {}, False
            if known:
                parts.update(p.name for p in skill_dirs(root / "skills"))
                parts.update(p.stem for p in (root / "commands").glob("*.md"))
                for p in (root / "agents").glob("**/*.md"):
                    meta = frontmatter(p)
                    agents[meta.get("name") or p.stem] = meta.get("description", "")
                parts.update(agents)
                mcp = read_json(root / ".mcp.json")
                servers.update((mcp.get("mcpServers") or mcp).keys())
                if isinstance(manifest.get("mcpServers"), dict):
                    servers.update(manifest["mcpServers"])
                has_hooks = (root / "hooks").is_dir() or "hooks" in manifest
            scope = entry.get("scope") or "user"
            items.append({
                "key": "plugin:%s:%s" % (scope, pid), "kind": "Plugin", "scope": scope,
                "name": name, "id": pid, "parts": parts, "servers": servers, "agents": agents, "hooks": has_hooks,
                "project": entry.get("projectPath"),
                "description": manifest.get("description", ""),
                "source": "Claude (official plugin)" if market in OFFICIAL_MARKETPLACES
                          else "Third-party plugin (%s)" % market,
                "added": parse_time(entry.get("installedAt")),
            })
    return items


def find_connectors(state, project):
    found = []
    for name, cfg in (state.get("mcpServers") or {}).items():
        found.append((name, "user", cfg, None))
    for proj, pdata in (state.get("projects") or {}).items():
        for name, cfg in (pdata.get("mcpServers") or {}).items():
            found.append((name, "local", cfg, proj))
    if project:
        for name, cfg in (read_json(project / ".mcp.json").get("mcpServers") or {}).items():
            found.append((name, "project", cfg, str(project)))
    for name, cfg in (read_json(desktop_config()).get("mcpServers") or {}).items():
        found.append((name, "desktop", cfg, None))
    items = []
    for name, scope, cfg, proj in found:
        cfg = cfg if isinstance(cfg, dict) else {}
        # Describe by transport and program/host only: args, headers and env can hold secrets.
        if cfg.get("url"):
            host = re.sub(r"^\w+://(?:[^@/]*@)?([^/?#]+).*$", r"\1", str(cfg["url"]))
            about = "Remote MCP server at %s" % host
        else:
            about = "Local MCP server (%s)" % re.split(r"[\\/]", str(cfg.get("command", "unknown")))[-1]
        items.append({
            "key": "mcp:%s:%s%s" % (scope, name, ":" + proj if scope == "local" else ""),
            "kind": "MCP server", "scope": scope, "name": name, "project": proj, "config": cfg,
            "description": about, "added": None,
            "source": "Personal (Claude desktop app)" if scope == "desktop" else "Personal (%s scope)" % scope,
        })
    return items


# ---------- verdicts ----------

def judge(items, events, state, since, coverage_ok):
    skill_state = state.get("skillUsage") or {}
    plugin_state = state.get("pluginUsage") or {}

    def count(kind, names):
        return sum(n for (k, name), n in events.items() if k == kind and name in names)

    for it in items:
        recent_flag = False
        if it["kind"] == "Skill":
            names = it["match"]
            used = count("skill", names) or count("read", names)
            recent_flag = any((parse_time((skill_state.get(n) or {}).get("lastUsedAt")) or since) > since
                              for n in names)
        elif it["kind"] == "Plugin":
            prefix = it["name"] + ":"
            tool_prefix = "plugin_%s_" % mcp_slug(it["name"])
            used = 0
            for (kind, name), n in events.items():
                if kind in ("skill", "agent") and (name.startswith(prefix) or name in it["parts"]):
                    used += n
                elif kind == "mcp" and (name.startswith(tool_prefix) or name in {mcp_slug(s) for s in it["servers"]}):
                    used += n
            rec = plugin_state.get(it["id"]) or {}
            skill_recent = any(k.startswith(prefix) and (parse_time(v.get("lastUsedAt")) or since) > since
                               for k, v in skill_state.items())
            # A zero usageCount record only means the plugin was registered, not used.
            recent_flag = skill_recent or bool(rec.get("usageCount")) and \
                (parse_time(rec.get("lastUsedAt")) or since) > since
        elif it["kind"] == "Agent":
            used = count("agent", it["match"])
        else:
            used = count("mcp", {mcp_slug(it["name"])})

        it["used"] = str(used) if used else ("1+" if recent_flag else "0")

        if it["name"] == SELF:
            verdict, why = "Keep", "this tool"
        elif used or recent_flag:
            verdict, why = "Keep", "used recently"
        elif it["added"] and it["added"] > since:
            verdict, why = "Keep", "added recently"
        elif not coverage_ok:
            verdict, why = "Review", "history too short to judge"
        elif it["scope"] == "desktop":
            verdict, why = "Review", "remove it in the desktop app settings"
        elif it["scope"] == "project":
            verdict, why = "Review", "shared with the project"
        elif it["kind"] == "Plugin" and it["hooks"]:
            verdict, why = "Review", "runs hooks in the background"
        elif it["added"] is None:
            verdict, why = "Review", "add date unknown"
        else:
            verdict, why = "Remove", "unused"
        it["verdict"], it["why"] = verdict, why
    protect_companions(items)


def protect_companions(items):
    """An unused skill that a recently used skill points to may be a dependency: ask first."""
    users = []
    for it in items:
        if it["kind"] == "Skill" and it["why"] == "used recently":
            try:
                text = Path(it["path"], "SKILL.md").read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                continue
            users.append((it["name"], text))
    for it in items:
        if it["kind"] not in ("Skill", "Agent") or it["verdict"] != "Remove":
            continue
        # Match `/name` or `name` in backticks, not ordinary words such as "migration".
        pattern = r"(?:`/?|(?<![\w./-])/)(?:%s)(?![\w/-])" % "|".join(map(re.escape, it["match"]))
        for user, text in users:
            if re.search(pattern, text):
                it["verdict"], it["why"] = "Review", "referenced by %s, which you use" % user
                break


def plugin_rows(items, events):
    """Agents and MCP servers that come with a plugin: listed, removed only with the plugin."""
    rows = []
    for it in items:
        if it["kind"] != "Plugin":
            continue
        found = [("Agent", n, d, events.get(("agent", "%s:%s" % (it["name"], n)), 0) + events.get(("agent", n), 0))
                 for n, d in it["agents"].items()]
        for server in it["servers"]:
            slug = "plugin_%s_%s" % (mcp_slug(it["name"]), mcp_slug(server))
            found.append(("MCP server", server, "Comes with the %s plugin" % it["name"],
                          events.get(("mcp", slug), 0) + events.get(("mcp", mcp_slug(server)), 0)))
        for kind, name, about, used in found:
            rows.append({"kind": kind, "name": "%s:%s" % (it["name"], name), "description": about,
                         "source": it["source"], "added": it["added"], "used": str(used),
                         "verdict": "Keep" if used else "Review",
                         "why": "used recently" if used else "removed only with its plugin"})
    return rows


def external_rows(session_skills, session_connectors, items, events, session_agents=()):
    """Things Claude can see in a session but this script cannot (and must not) remove."""
    rows = []
    local = set()
    for it in items:
        local.add(it["name"])
        local.update(it.get("match", ()))
        for part in set(it.get("parts", ())) | set(it.get("servers", ())):
            local.add("%s:%s" % (it["name"], part))
    for name in session_skills:
        if name in local:
            continue
        used = events.get(("skill", name), 0)
        source = "Claude app or plugin" if ":" in name else "Claude (built-in)"
        rows.append({"kind": "Skill", "name": name, "description": "Not stored in your skills folder",
                     "source": source, "added": None, "used": str(used), "verdict": "Keep",
                     "why": "managed by Claude"})
    for name in session_agents:
        if name in local:
            continue
        rows.append({"kind": "Agent", "name": name, "description": "Not stored in your agents folder",
                     "source": "Claude app or plugin" if ":" in name else "Claude (built-in)",
                     "added": None, "used": str(events.get(("agent", name), 0)), "verdict": "Keep",
                     "why": "managed by Claude"})
    for name in session_connectors:
        if name in local:
            continue
        slug = mcp_slug(name)
        used = events.get(("mcp", "claude_ai_" + slug), 0) + events.get(("mcp", slug), 0)
        rows.append({"kind": "Connector", "name": name, "description": "Account or app connector",
                     "source": "Claude (claude.ai)", "added": None, "used": str(used) if used else "Unknown",
                     "verdict": "Keep" if used else "Review",
                     "why": "used recently" if used else "disconnect it yourself in Claude settings"})
    return rows


# ---------- output ----------

def cell(text, limit=0):
    text = " ".join(str(text).split())
    if limit and len(text) > limit:
        text = text[:limit - 1].rstrip() + "…"
    return text.replace("|", "\\|")


def table(rows, days):
    out = ["| Skill name | Description | Source (Claude / Personal) | Date added | Times used (%dd) | Keep / Remove |" % days,
           "|---|---|---|---|---|---|"]
    order = {"Removed": 0, "Failed": 0, "Remove": 1, "Review": 2, "Keep": 3}
    for r in sorted(rows, key=lambda r: (order.get(r["verdict"], 9), r["kind"], r["name"].lower())):
        name = r["name"] if r["kind"] == "Skill" else "%s (%s)" % (r["name"], r["kind"].lower())
        added = r["added"].astimezone().strftime("%Y-%m-%d") if r["added"] else "Unknown"
        out.append("| %s | %s | %s | %s | %s | **%s** (%s) |" % (
            cell(name), cell(r["description"] or "No description", 80), cell(r["source"]),
            added, r["used"], r["verdict"], cell(r["why"])))
    return "\n".join(out)


def split_list(value):
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def inventory(args):
    since = NOW - dt.timedelta(days=args.days)
    state = read_json(STATE_FILE)
    project = Path(args.project).resolve() if args.project else None
    events, earliest, files = collect_usage(since)
    starts = [t for t in (earliest, parse_time(state.get("firstStartTime"))) if t]
    history = (NOW - min(starts)).days if starts else 0
    items = find_skills(project) + find_agents(project) + find_plugins() + find_connectors(state, project)
    judge(items, events, state, since, history >= args.days)
    return items, events, history, files


def cmd_scan(args):
    items, events, history, files = inventory(args)
    rows = items + plugin_rows(items, events) + external_rows(
        split_list(args.session_skills), split_list(args.session_connectors), items, events,
        split_list(args.session_agents))
    if not rows:
        print("No skills, agents, plugins or MCP servers found under %s." % CONFIG)
        return 0
    print(table(rows, args.days))
    tally = {v: sum(r["verdict"] == v for r in rows) for v in ("Remove", "Review", "Keep")}
    print("\nSummary: %(Remove)d to remove, %(Review)d to review, %(Keep)d to keep." % tally)
    print("History available: %d day(s) from %d transcript file(s)." % (history, files))
    if history < args.days:
        print("WARNING: history is shorter than %d days, so nothing is marked Remove automatically." % args.days)
    for label in ("Remove", "Review"):
        keys = [r["key"] for r in items if r["verdict"] == label]
        if keys:
            print("\nKeys marked %s:" % label)
            print("\n".join("  " + k for k in keys))
    print("\nNothing has been changed.")
    return 0


# ---------- remove / restore ----------

def run_claude(arguments, cwd=None):
    exe = shutil.which("claude")
    if not exe:
        raise RuntimeError("the `claude` command is not on PATH")
    if cwd and not os.path.isdir(cwd):
        raise RuntimeError("project folder no longer exists: %s" % cwd)
    result = subprocess.run([exe] + arguments, cwd=cwd, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=120)
    if result.returncode:
        # Do not echo the arguments: connector configs can contain secrets.
        raise RuntimeError((result.stderr or result.stdout).strip()[:200] or "claude command failed")


def move(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(src, dst)  # moves a link itself, never the folder it points to
    except OSError:
        if is_link(src):
            raise
        shutil.move(str(src), str(dst))


def save_manifest(batch, records):
    target = batch / "manifest.json"
    with open(target, "w", encoding="utf-8") as f:
        json.dump(records, f, indent=2)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass


def cmd_remove(args):
    items, _, _, _ = inventory(args)
    by_key = {it["key"]: it for it in items}
    unknown = [k for k in args.keys if k not in by_key]
    if unknown:
        print("Unknown key(s), nothing removed: %s" % ", ".join(unknown))
        return 2
    chosen = [by_key[k] for k in dict.fromkeys(args.keys)]
    if any(it["name"] == SELF for it in chosen):
        print("Refusing to remove %s itself. Nothing removed." % SELF)
        return 2
    if any(it["scope"] == "desktop" for it in chosen):
        print("Desktop app MCP servers must be removed in the app's settings. Nothing removed.")
        return 2
    batch_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    batch = TRASH / batch_id
    batch.mkdir(parents=True)
    records, failed = [], 0
    for index, it in enumerate(chosen):
        record = {k: it.get(k) for k in ("key", "kind", "name", "scope", "id", "project", "path", "config")}
        try:
            if it["kind"] in ("Skill", "Agent"):
                record["backup"] = str(batch / ("%d-%s" % (index, Path(it["path"]).name)))
                move(Path(it["path"]), Path(record["backup"]))
            else:
                save_manifest(batch, records + [record])  # back up before changing anything
                if it["kind"] == "Plugin":
                    run_claude(["plugin", "uninstall", it["id"], "--scope", it["scope"], "--keep-data"],
                               it.get("project"))
                else:
                    run_claude(["mcp", "remove", it["name"], "--scope", it["scope"]], it.get("project"))
            records.append(record)
            it["verdict"], it["why"] = "Removed", "backed up"
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            failed += 1
            it["verdict"], it["why"] = "Failed", str(error)[:120]
        save_manifest(batch, records)
    print(table(chosen, args.days))
    print("\nRemoved %d, failed %d." % (len(records), failed))
    if records:
        print("Backup batch: %s\nUndo with: restore %s" % (batch_id, batch_id))
    return 1 if failed else 0


def cmd_restore(args):
    if not args.batch:
        batches = sorted(p.name for p in TRASH.iterdir() if p.is_dir()) if TRASH.is_dir() else []
        print("\n".join(batches) or "No removal batches found.")
        return 0
    batch = TRASH / args.batch
    try:
        records = json.loads((batch / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print("No readable manifest for batch %s." % args.batch)
        return 2
    remaining = []
    for record in records:
        try:
            if record["kind"] in ("Skill", "Agent"):
                if os.path.lexists(record["path"]):
                    raise RuntimeError("something already exists at %s" % record["path"])
                move(Path(record["backup"]), Path(record["path"]))  # recreates parent folders
            elif record["kind"] == "Plugin":
                run_claude(["plugin", "install", record["id"], "--scope", record["scope"]], record.get("project"))
            else:
                run_claude(["mcp", "add-json", record["name"], json.dumps(record["config"]),
                            "--scope", record["scope"]], record.get("project"))
            print("Restored %s" % record["name"])
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            remaining.append(record)
            print("Could not restore %s: %s" % (record["name"], error))
    save_manifest(batch, remaining)
    return 1 if remaining else 0


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--days", type=int, default=30)
    common.add_argument("--project", help="project folder to include (its .claude/skills, .claude/agents and .mcp.json)")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    scan = sub.add_parser("scan", parents=[common])
    scan.add_argument("--session-skills", help="comma-separated skill names visible in the session")
    scan.add_argument("--session-agents", help="comma-separated agent types available in the session")
    scan.add_argument("--session-connectors", help="comma-separated connector names visible in the session")
    remove = sub.add_parser("remove", parents=[common])
    remove.add_argument("keys", nargs="+")
    restore = sub.add_parser("restore")
    restore.add_argument("batch", nargs="?")
    args = parser.parse_args(argv)
    if getattr(args, "days", 1) < 1:
        parser.error("--days must be at least 1")
    return {"scan": cmd_scan, "remove": cmd_remove, "restore": cmd_restore}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
