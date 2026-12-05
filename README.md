# Cobweb Sweeper

A [Claude Code](https://claude.com/claude-code) skill that finds skills, custom agents, plugins and MCP servers you haven't used in the past 30 days, shows them in a table, and removes the ones you approve.

> Early version. Tested on Windows only. Plugin and MCP server removal have not yet been run against real installs.

## Requirements

- Claude Code
- Python 3.8 or newer (no extra packages)

## Install

With [Node.js](https://nodejs.org):

```sh
npx skills add rmncore/cobweb-sweeper -g
```

Or by hand on macOS or Linux:

```sh
git clone https://github.com/rmncore/cobweb-sweeper.git
mkdir -p ~/.claude/skills && cp -r cobweb-sweeper/skills/cobweb-sweeper ~/.claude/skills/
```

On Windows (PowerShell):

```powershell
git clone https://github.com/rmncore/cobweb-sweeper.git
New-Item -ItemType Directory -Force "$HOME\.claude\skills"
Copy-Item -Recurse cobweb-sweeper\skills\cobweb-sweeper "$HOME\.claude\skills\"
```

Start a new Claude Code session afterwards.

## Use

| Command | What it does |
|---|---|
| `/cobweb-sweeper` | Scan the last 30 days, show the table, ask what to remove |
| `/cobweb-sweeper 60` | Use a 60-day window |
| `/cobweb-sweeper auto` | Remove everything marked Remove without asking again |

## Example output

| Skill name | Description | Source (Claude / Personal) | Date added | Times used (30d) | Keep / Remove |
|---|---|---|---|---|---|
| old-helper | Sample skill | Personal | 2026-08-31 | 0 | **Remove** (unused) |
| my-server (mcp server) | Local MCP server (node) | Personal (user scope) | Unknown | 0 | **Review** (add date unknown) |
| daily-notes | Sample skill | Personal | 2026-08-31 | 4 | **Keep** (used recently) |

## How it decides

| Verdict | When |
|---|---|
| Keep | Used in the window, added in the window, managed by Claude, or this skill |
| Review | History shorter than the window, shared with a project, referenced by a skill you use, a plugin with hooks, no known add date (MCP servers), a desktop app MCP server, a claude.ai connector, or an unused agent or MCP server that comes with a plugin |
| Remove | Unused, older than the window, and none of the above |

## Safety

- Scanning changes nothing.
- Removed skills and agents are moved to `~/.claude/cobweb-sweeper-trash/`. Ask Claude to restore a batch to undo.
- Plugins and MCP servers are removed with the `claude` command. A server's settings, which may include tokens, are saved in the backup folder so it can be restored. Delete that folder once you are sure.
- A restored plugin is reinstalled from its marketplace, possibly at a newer version.

## Privacy

The script reads your local Claude Code history and settings. It sends nothing over the network itself; removing or restoring a plugin or MCP server runs the `claude` command. The table is shown in your Claude session.

## Limits

- Usage comes from this computer's Claude Code history only.
- Indirect dependencies between skills may not be detected.
- MCP servers set up in the Claude desktop app are listed but must be removed in the app.
- Agents and MCP servers that come with a plugin are removed only with the plugin.
- Project agents and `.mcp.json` servers are scanned for the current project only.
- claude.ai connectors are listed but must be disconnected in Claude's settings.
- Date added comes from install records, otherwise from the file date.
- With many built-in skills installed, the table gets long.

## Development

```sh
python tests/test_sweep.py
```

The tests run against a temporary home folder and leave your setup alone.

## Author

Raman Ransubhe, [@rmncore7 on X](https://x.com/rmncore7)

## License

[MIT](LICENSE)
