# Chat users: Slack and Telegram

A Hermes chat bot runs NAVIGATOR as **one process for everyone** in the channel. Without anything else, every
person who can talk to the bot gets the host's full rights. This page shows how to give each chat user their
own NAVIGATOR user, with that user's role and inventory access, the same rules as HTTPS clients.

## How it works

1. The bot's `navigator-guard` plugin knows who sent each message (Slack member ID or Telegram user ID).
2. On every NAVIGATOR tool call it adds a signed stamp with that chat user. It signs with a private key file
   (`~/.config/navigator/chat-identity.key`, mode 600) that the model cannot read, so the model cannot pretend
   to be someone else.
3. NAVIGATOR checks the stamp, looks up which NAVIGATOR user the chat account is linked to, and runs the call
   as that user.

`NAVIGATOR_CHAT_IDENTITY` in the bot's MCP settings says what NAVIGATOR does with the stamp:

| Mode | What happens |
|---|---|
| `off` | The bot acts as the host (admin) for everyone. Nothing is checked or logged. |
| `log` | Same rights as `off`, but every call's chat user and linked NAVIGATOR user are written to `<STATE_PATH>/chat-identity.log`. Use it to see who uses the bot and to collect their IDs. **The default.** |
| `enforce` | Each call runs as the linked NAVIGATOR user: their role and per-inventory levels. A chat user who is not linked, or a call without a valid stamp, is refused. |

The host's own command line (`navigator-setup`, `atlas-interview`, Claude Code on the host) is never affected.

## Set it up

On the NAVIGATOR host:

```bash
# 1. the plugins, the key and log mode (safe to run again; it keeps what is there)
navigator-setup connect hermes

# 2. a NAVIGATOR user for each person (prints a password once; it is also their HTTPS login)
navigator-setup user add alice --role engineer

# 3. let them send the bot one message that uses NAVIGATOR, then see who the bot has met
navigator-setup user seen

# 4. link their chat accounts
navigator-setup user chat alice --slack U01ABC2DEF
navigator-setup user chat alice --telegram 123456789

# 5. optional: what they may see and do, per inventory
navigator-setup user access alice EVPN_DC=RW LAB=RO --default NONE

# 6. check, then switch the bot to enforce (restarts the gateway)
navigator-setup user show alice
navigator-setup connect hermes --chat-identity enforce
```

Link yourself too before step 6, or the bot refuses you as well.

## Finding a chat user's ID

- **Easiest:** step 3 above. In `log` mode the bot records everyone who uses it, and `user seen` lists them
  with their ID, display name, when they were last seen and who they are linked to.
- **Slack:** open the person's profile, the **⋮** (more) menu, **Copy member ID**. It starts with `U`.
- **Telegram:** a number. `user seen` shows it after they have written to the bot.

A chat account links to one NAVIGATOR user only. Linking it to someone else moves it.

## Roles and inventory access

| Role | May |
|---|---|
| `admin` | everything, `FULL` on every inventory (fixed) |
| `engineer` | read and work (`RW`) on every inventory by default; not admin-only steps such as saving inventory changes |

Per-inventory levels for an engineer:

| Level | Means |
|---|---|
| `NONE` | the inventory is hidden from them |
| `RO` | read only: show commands, health checks, snapshots |
| `RW` | read and work: also propose changes |
| `FULL` | everything on that inventory |

`user access` **adds** to what the user already has. `--default LEVEL` sets the level for every inventory not
named. `--reset` goes back to the role default. An inventory that doesn't exist yet is kept: the level applies
once it does.

## Commands

| Task | Command |
|---|---|
| add a user | `navigator-setup user add <name> [--role engineer\|admin]` |
| one user: role, chat accounts, access | `navigator-setup user show <name>` |
| link chat accounts | `navigator-setup user chat <name> --slack <ID> --telegram <ID>` |
| unlink | `navigator-setup user chat <name> --clear slack` |
| chat users the bot has seen | `navigator-setup user seen` |
| inventory access | `navigator-setup user access <name> INV=LEVEL ... [--default LEVEL]` |
| back to the role default | `navigator-setup user access <name> --reset` |
| switch the mode | `navigator-setup connect hermes --chat-identity off\|log\|enforce` |
| remove a user (and their links) | `navigator-setup user remove <name>` |

Links and levels are read on the next message: no restart needed. Changing the mode restarts the gateway.
Every change is written to `<STATE_PATH>/settings.log`.

## Good to know

- **Refusals are explained in the chat.** An unlinked user sees that they are not linked, with the command an
  admin runs to link them.
- **Scheduled bot jobs** (Hermes cron) have no chat user. In `enforce` mode their NAVIGATOR calls are refused.
  Keep `log` if you rely on them.
- **Approvals are separate.** Who may `/pushok` a change is still set by `APPROVAL.APPROVERS`
  ([Approvals](APPROVALS.md)).
- **Over HTTPS** clients log in as these same users ([HTTPS](HTTPS.md)); the chat link just lets the bot act as
  them.
