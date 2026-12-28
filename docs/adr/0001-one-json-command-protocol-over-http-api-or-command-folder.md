# One JSON command protocol, over an HTTP API or a command folder

Agents used to send commands by dropping files into a folder called `mailbox`, with an argv that imitated a Python call inherited from an older bridge. The name suggested e-mail, and the format had no place for a reference or a TOTP code, so approvals with the authenticator on were impossible. We now define one JSON command protocol and accept it through two interchangeable adapters: `http_api` (recommended, loopback only, off unless configured) and `command_folder` (for agents that can only write files).

## Considered Options

- **Only rename the folder**: removes the confusion but keeps the broken format.
- **MCP server or CLI over a local socket**: not every agent speaks MCP, and local sockets need a different mechanism per operating system. Either can be added later on top of the same protocol.
- **Outgoing connection to a relay**: best for remote agents behind NAT, but needs extra infrastructure. `http_inbox` covers that case for now.

## Consequences

- The value `mailbox` and the old argv format stay accepted by the folder adapter only, so existing installations keep working. They are not documented for new users.
- Executed commands are journaled in files rather than in a new database table, so the database schema does not change and an upgrade can be rolled back.
- Answers through these two adapters need only the reference, not the code. The channel is already authenticated, and the bridge keeps only a hash of the code once a notice is delivered. `http_inbox` still requires both.
