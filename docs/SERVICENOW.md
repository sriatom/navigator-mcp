# ServiceNow (optional): link only, or gate

Built in. In `gate` mode it is a two-layer approval: ServiceNow approves the change at a high level,
`/pushok` approves the exact config.

Decision #159. Off by default. The ServiceNow ticket is the client's request; `ticket_id` (CHG..., INC...,
RITM...) on `change propose` carries its number. `/pushok` stays the peer review of the exact config in
every mode.

| Mode | What RUDDER does |
|---|---|
| `off` | nothing (default) |
| `link` | reads the ticket by `ticket_id`; writes a work note and an attachment (`<change>-diff.txt`) with the diff, its hash and the validation result when the change is proposed; writes the apply result and the close code (`successful` / `unsuccessful`) when it ends. It gates nothing: if ServiceNow cannot be reached, the change page and the approval message say "NOT updated" and the change goes on |
| `gate` | as link, and the push also needs the change request **in Implement, inside its planned window**, plus `/pushok` |

## Gate rules

- `ticket_id` must be a change request (CHG...). One that is cancelled, rejected, closed, or whose window
  has ended is refused before any device is touched.
- The diff and hash are attached to the change request **before** the approval request goes out; if that
  fails, no approval is asked. The change request number is bound into the approval hash.
- Its planned start becomes the scheduled time when it is still ahead; a given `at` outside the window is
  refused. An approved change made inside the window waits (the scheduler tries again on each pass) until
  the change request is in Implement; it expires at the window's end.
- At a scheduled time, the change request must already be in Implement, or the scheduled run is refused.
- A change request that is **cancelled or rejected** cancels our pending change and releases its locks
  (rudder-scheduler checks each open gate change about once a minute); both channels are told.
- **Emergency** changes (type `emergency`): `/pushok` now, no Implement or window check; a work note says the
  change request must be approved afterwards.
- SHIP engineer bypasses never apply in gate mode.
- Not built: "the change request's approver and the `/pushok` sender must be different people".

## Setup (host shell only)

1. Make the ServiceNow account a credential in ATLAS (LOGIN: USERNAME + LOGIN_PASSWORD, or API_TOKEN:
   API_KEY sent as `x-sn-apikey`): `atlas-interview run credential_new`, then `atlas-interview secret ...`.
   Let RUDDER's consumer use that tag.
2. `navigator-setup set SERVICENOW.MODE link SERVICENOW.URL https://<instance>.service-now.com SERVICENOW.CREDENTIAL SNOW_API`
   (or answer the interview's "Use ServiceNow?" question). It is saved only after that login read
   `change_request`. Optional: `SERVICENOW.CLOSE_STATE 0` moves the change request to Review when our change ends.
3. `systemctl --user restart rudder-scheduler`, and `/reload-mcp` in chat.

Note: in link and gate mode the diff goes to ServiceNow. Keep that in mind for LOCAL projects.

Tested against a mocked Table API only (tests/test_servicenow.py); a test on a ServiceNow developer
instance (PDI) is still to do.
