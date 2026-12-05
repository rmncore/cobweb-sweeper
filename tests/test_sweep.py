"""Runs sweep.py against a throwaway home folder with sample data."""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "skills" / "cobweb-sweeper" / "scripts" / "sweep.py"
tmp = Path(tempfile.mkdtemp())
cfg = tmp / ".claude"
now = dt.datetime.now(dt.timezone.utc)


def iso(days):
    return (now - dt.timedelta(days=days)).isoformat()


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def skill(name, body=""):
    write(cfg / "skills" / name / "SKILL.md", "---\nname: %s\ndescription: >\n  Sample | %s\n---\n%s\n" % (name, name, body))


def tool(uid, name, inp, days):
    return {"type": "assistant", "timestamp": iso(days), "uuid": uid,
            "message": {"content": [{"type": "tool_use", "id": uid, "name": name, "input": inp}]}}


skill("used-skill", "Run `/helper-skill` next.")
for n in ("helper-skill", "stale-skill", "slash-skill", "new-skill", "cobweb-sweeper"):
    skill(n)

# linked skill pointing outside the skills folder
write(tmp / "shared" / "linked-skill" / "SKILL.md", "---\nname: linked-skill\ndescription: linked\n---\n")
link = cfg / "skills" / "linked-skill"
if os.name == "nt":
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(tmp / "shared" / "linked-skill")],
                   check=True, capture_output=True)
else:
    link.symlink_to(tmp / "shared" / "linked-skill")

old = {n: {"installedAt": iso(90), "source": "someone/repo"}
       for n in ("used-skill", "helper-skill", "stale-skill", "slash-skill", "linked-skill")}
write(tmp / ".agents" / ".skill-lock.json", json.dumps({"skills": old}))

lines = [
    tool("a", "Skill", {"skill": "used-skill"}, 2),
    {"type": "user", "timestamp": iso(3), "uuid": "b",
     "message": {"content": "<command-message>slash-skill</command-message>\n<command-name>/slash-skill</command-name>"}},
    tool("c", "Skill", {"skill": "stale-skill"}, 45),
    tool("d", "mcp__busy__ping", {}, 1),
    tool("e", "Agent", {"subagent_type": "used-agent"}, 1),
]
history = cfg / "projects" / "p" / "s.jsonl"
# the duplicated line (resumed session) must be counted once
write(history, "\n".join(json.dumps(x) for x in lines + lines[:1]) + "\nnot json\n[1]\n")
write(cfg / ".claude.json", json.dumps({"firstStartTime": iso(100), "mcpServers": {
    "busy": {"command": "node"}, "idle": {"url": "https://user:SECRET@example.com/x?k=SECRET"}}}))

for n in ("used-agent", "stale-agent"):
    write(cfg / "agents" / "sub" / (n + ".md"), "---\nname: %s\ndescription: agent\n---\n" % n)
write(cfg / "agents" / "README.md", "notes")

plug = tmp / "plug"
write(plug / "agents" / "helper.md", "---\nname: helper\ndescription: h\n---\n")
write(plug / ".mcp.json", json.dumps({"mcpServers": {"srv": {"command": "x"}}}))
write(cfg / "plugins" / "installed_plugins.json", json.dumps({"plugins": {
    "kit@market": [{"scope": "user", "installPath": str(plug), "installedAt": iso(90)}]}}))

for base in (tmp / "appdata", tmp / "Library" / "Application Support", tmp / ".config"):
    write(base / "Claude" / "claude_desktop_config.json",
          json.dumps({"mcpServers": {"desk": {"command": "x", "env": {"K": "SECRET"}}}}))

env = dict(os.environ, CLAUDE_CONFIG_DIR=str(cfg), HOME=str(tmp), USERPROFILE=str(tmp),
           APPDATA=str(tmp / "appdata"), XDG_CONFIG_HOME=str(tmp / ".config"))


def run(*args):
    r = subprocess.run([sys.executable, str(SCRIPT)] + list(args), env=env, capture_output=True,
                       text=True, encoding="utf-8")
    return r.returncode, r.stdout + r.stderr


def row(out, name):
    return next(x for x in out.splitlines() if x.startswith("| %s " % name))


def batch_of(out):
    return out.split("Backup batch: ")[1].split()[0]


code, out = run("scan", "--session-skills", "used-skill,init", "--session-connectors", "Gmail")
assert code == 0, out
assert "| 1 | **Keep**" in row(out, "used-skill")
assert "**Keep**" in row(out, "slash-skill")
assert "**Remove**" in row(out, "stale-skill")
assert "**Remove**" in row(out, "linked-skill")
assert "referenced by used-skill" in row(out, "helper-skill")
assert "added recently" in row(out, "new-skill")
assert "this tool" in row(out, "cobweb-sweeper")
assert "Claude (built-in)" in row(out, "init")
assert "**Keep**" in row(out, "busy (mcp server)")
assert "**Review**" in row(out, "idle (mcp server)")
assert "desktop app settings" in row(out, "desk (mcp server)")
assert "**Keep**" in row(out, "used-agent (agent)")
assert "added recently" in row(out, "stale-agent (agent)")
assert "removed only with its plugin" in row(out, "kit:helper (agent)")
assert "removed only with its plugin" in row(out, "kit:srv (mcp server)")
assert "README" not in out
assert "SECRET" not in out

# file dates cannot be backdated portably, so judge an old unused agent directly
sys.dont_write_bytecode = True
sys.path.insert(0, str(SCRIPT.parent))
import sweep  # noqa: E402

old_agent = {"kind": "Agent", "name": "old", "match": {"old"}, "scope": "user",
             "added": now - dt.timedelta(days=90)}
sweep.judge([old_agent], {}, {}, now - dt.timedelta(days=30), True)
assert old_agent["verdict"] == "Remove"

code, out = run("remove", "skill:user:stale-skill", "nope")
assert code == 2 and (cfg / "skills" / "stale-skill").exists(), out
assert run("remove", "skill:user:cobweb-sweeper")[0] == 2
assert run("remove", "mcp:desktop:desk")[0] == 2

code, out = run("remove", "skill:user:stale-skill", "skill:user:linked-skill", "agent:user:sub/stale-agent.md")
assert code == 0 and "Removed 3, failed 0." in out, out
assert not os.path.lexists(cfg / "skills" / "stale-skill") and not os.path.lexists(link)
assert (tmp / "shared" / "linked-skill" / "SKILL.md").exists(), "link target must survive"
code, out = run("restore", batch_of(out))
assert code == 0, out
assert (cfg / "skills" / "stale-skill" / "SKILL.md").exists() and (link / "SKILL.md").exists()
assert (cfg / "agents" / "sub" / "stale-agent.md").exists()

# short history: nothing is marked Remove
write(cfg / ".claude.json", json.dumps({"firstStartTime": iso(3)}))
history.unlink()
code, out = run("scan")
assert "**Remove**" not in out and "WARNING" in out, out

os.rmdir(link) if os.name == "nt" else link.unlink()  # drop the link before deleting the tree
shutil.rmtree(tmp, ignore_errors=True)
print("ALL TESTS PASSED")
