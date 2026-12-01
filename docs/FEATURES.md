# Features

What each of the three layers does today. Every row is built and in the `navigator-mcp` package; known limits are noted in the row.

## ATLAS: inventory and credentials

| Feature | What it does |
|---|---|
| Inventory records | Devices, controllers (SD-WAN Manager, Meraki, Panorama, FortiManager…) and out-of-band gear (console servers, BMCs) in plain YAML files |
| Platform catalogue | 175 platforms, each with the names netmiko, NAPALM, pyATS and Ansible use for it; generated from the libraries so it does not drift |
| Read command allowlist | Per platform and category; RUDDER runs only commands on it |
| Encrypted credentials | AES-256-GCM at rest, referenced by tag only; no tool ever returns a value |
| `atlas-link` | A separate service holds the key and hands RUDDER one credential per login over a Unix socket (mode 600) |
| Interview | Add, change, disable records and credentials: draft → preview → your yes → commit; every version kept, audit log; passwords asked on the host shell only, never in chat |
| Bulk import and edit | Many records from CSV or YAML, checked row by row; set a field on every matching record |
| Consumer access | Which inventories and credential tags each agent may use; host only, an agent cannot widen its own access |
| NetBox / Nautobot import | Import an inventory from NetBox or Nautobot and sync it on demand, with a preview; devices that left the source are disabled, never deleted; credentials mapped by role, tag, site or platform |
| NetBox export | Push an inventory to NetBox: dry run with a code, then exactly that plan; never deletes |
| Rendered files | pyATS testbeds and Ansible, ANTA and multivendor inventories with `%ENV{...}` references, never the passwords |
| Validation | Required fields, duplicates, secret-looking keys, catalogue checks, optional TCP probe |

## RUDDER: devices and changes

| Feature | What it does |
|---|---|
| Allowlisted reads | Run commands by category or by name on devices chosen from an inventory; every output saved as a record (mode 600) |
| Native adapters | Arista eAPI (JSON) and SSH with `\| json`; Cisco IOS / IOS-XE / NX-OS over SSH and pyATS; Palo Alto SSH and XML API; SD-WAN Manager API; any other netmiko platform through a generic adapter |
| Delegated adapters | Uses existing open-source MCP servers (pyATS, multivendor CLI, Fortinet) as a client, started per call with the credential only in their environment |
| Connection method per call | `via=` picks the method for one read; `compare` runs the same reads through two or more methods with timing, errors and a diff; `raw` and `debug` (connection log, secrets removed) |
| Change tickets | `change propose` checks lines against a deny list, locks the devices (production devices too, flagged in the approval request), saves a baseline and makes a dry-run diff on the device |
| Out-of-band approval (`/pushok`) | A person gets the devices, the diff and a one-time code in a separate approval channel and answers `/pushok CODE` there. Only a person approves; the code never reaches the model; only its hash is kept and it works once |
| Approval bound to the change | The approval covers the exact devices, lines, diffs and baseline hashes; apply is refused if the running config drifted after the approval |
| Safe apply | Arista: configuration session with a commit timer, so the switch rolls back by itself if RUDDER dies. Cisco: checkpoint and rollback command. PAN-OS: saved config and API commit, refused if the firewall has uncommitted changes. Then verify, and confirm or roll back |
| Interrupted tickets | A ticket cut off by a crash is marked `interrupted` with the devices to check; nothing is retried |
| Change validation | Optional: candidate configs checked by a Batfish service before the approval, and the live configs again after the commit (a fail rolls back). Modes `none`, `batfish`, `netclaw` (NetClaw's Batfish service). Candidate configs for Arista and Cisco; PAN-OS and SD-WAN Manager are skipped |
| Scheduled changes | Approved in advance, 30-second notice with a stop code, applied by `rudder-scheduler` |
| Change pages | A read-only page per ticket, linked from the approval message (HTTPS on TCP 8790 with a local CA) |
| One result per ticket | Posted once to the approval channel and once to the chat thread; a line the device refused is shown, never dropped |
| Approval channels | Slack and Telegram through a Hermes approval bot; any other host through `rudder-approve` |
| ServiceNow (built in) | Optional. `link`: read the ticket, write the diff, hash, validation and result back. `gate`: two-layer approval, where ServiceNow approves the change at a high level (change request in Implement, inside its window) and `/pushok` approves the exact config. Tested against a mocked ServiceNow API so far |
| Approval wait | A ticket waits `APPROVAL.TTL_MIN` minutes for approval (default 30, 5 to 1440), then expires with nothing changed. One change can set its own wait: *"wait 1 hour for approval"* |
| Retention and audit | Finished tickets, pages and baselines kept 90 days and cleaned daily; the audit log is never trimmed |

## NAVIGATOR: the front door

| Feature | What it does |
|---|---|
| One MCP server | 16 tools, each with an `action`; stdio, or HTTPS with logins |
| Front-door check | Every inventory, device, change and credential call is checked for project, mode, inventory, credential tags and the command allowlist before it reaches ATLAS or RUDDER |
| Projects | Folders with a task file, run log and records; `project action=search` finds text in every project file and returns the config block around it |
| CLOUD / LOCAL | A project follows the chat model. A LOCAL project's data never reaches a cloud model and refuses specific web searches; switching a project to CLOUD needs `/pushok` |
| `local_model` | A local OpenAI-compatible model (Ollama…) reads LOCAL project files; a cloud chat model gets only the answer's file name |
| Scrambler | Removes secrets (default) or also public IPs, ASNs, names and more (deep) before text goes to a public model; maps kept privately per project, restorable; every run leak-checked |
| Nine roles | Briefs for subagents: Analyzer, Config generator, Config pusher, Data collector, State validator, Log reviewer, Documentor, Sanity QC, Ship engineer |
| QC | The Sanity agent's 8-point checklist and verdict in the run log |
| Recorded troubleshooting | `troubleshoot start` … `stop`: every read in the session is kept in the project's records |
| Lessons and skills | Append-only lessons learned; shipped skills plus your own folders |
| Web research | Self-hosted SearXNG: no API key, every query logged |
| Vendor packs | Ten packs (Arista, Cisco, Palo Alto, Fortinet, Juniper, Aruba, F5, Check Point, multivendor, generic), each with platforms, commands, connection methods and knowledge; turned on or off per host |
| `navigator-setup` | Host settings by interview on the host shell, never from chat: folders, approvals, models, HTTPS, retention, ServiceNow, validation |
| Host plugins (Hermes) | `navigator-reply` (fills who asked and where to reply on a change), `navigator-guard` (keeps a LOCAL project away from cloud models), `push-approve` (the approval bot's `/pushok`) |

## Hosts

Any MCP host: Hermes, NetClaw, OpenClaw, Claude Code, Cursor or your own agent. See [Install](INTEGRATION.md).

NAVIGATOR is integrated into NetClaw: NetClaw ships the `navigator` skill and `scripts/navigator-enable.sh`,
which registers NAVIGATOR and checks that no tool can approve. See NetClaw's guide,
[NAVIGATOR change control](https://github.com/automateyournetwork/netclaw/blob/main/docs/NAVIGATOR.md).
