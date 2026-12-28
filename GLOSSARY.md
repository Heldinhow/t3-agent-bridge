# T3 Agent Bridge

The language of the bridge between T3 Code and external agents.

## Language

**Channel**:
One external agent or destination the bridge talks to, with its own notices, commands and secrets.
_Avoid_: client, integration

**Notice**:
A message the bridge sends to a channel when something happens in T3 Code.
_Avoid_: notification event, alert (an alert is one kind of notice)

**Webhook**:
The outgoing path: how the bridge delivers notices to a channel. It never carries commands back.
_Avoid_: callback

**Command**:
A JSON message an agent sends to the bridge asking it to do one thing, such as answering a request or listing pending ones.
_Avoid_: job, argv, tool call

**HTTP API**:
The incoming path where an agent calls the bridge over HTTP on the same machine and gets the result in the response.
_Avoid_: reverse webhook, inbound webhook

**Command folder**:
The incoming path for agents that can only write files: commands go into a private local folder and results come back in another.
_Avoid_: mailbox (former name; unrelated to e-mail)

**HTTP inbox**:
The incoming path where the bridge polls an external service for answers, so no port is open on the user's machine.
_Avoid_: HTTP API

**Request**:
An approval or question T3 Code is waiting on.
_Avoid_: command, pending item

**Answer**:
The decision or text a person gives to a request.
_Avoid_: response (that is the result of a command)

**Reference**:
The short identifier that ties an answer to one open request on one channel.
_Avoid_: token, request id

**Code**:
The single-use proof, sent with a notice, that an answer from the HTTP inbox comes from someone who received that notice.
_Avoid_: TOTP code, reference

**T3 CLI**:
The `t3` program the bridge runs to start threads, send messages and issue operation tokens.
_Avoid_: T3 executable (that is the desktop app the launcher points to)

**Launcher**:
The `t3.cmd` file the T3 Code desktop app writes on Windows to say how its T3 CLI is started. The bridge reads it and never runs it.
_Avoid_: shim, wrapper, batch script
