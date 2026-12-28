#!/usr/bin/python3
# Agente ACP simulado para as provas do modulo ws_t3 (aprovacoes e perguntas).
# Em cada session/prompt pede permissao (command/execute) ao T3, registra em
# APROV_LOG cada decisao que recebe e so entao conclui o turno.
import json
import os
import sys
import threading
import time
import uuid

LOG_PATH = os.environ.get("APROV_LOG", "")


def log(record):
    if not LOG_PATH:
        return
    record = dict(record)
    record["ts_ms"] = int(time.time() * 1000)
    record["pid"] = os.getpid()
    line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
    fd = os.open(LOG_PATH, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, line.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


write_lock = threading.Lock()
waiters_lock = threading.Lock()
waiters = {}
next_agent_id = [1000]
sessions = {}
session_counter = [0]


def send(message):
    line = json.dumps(message, ensure_ascii=False)
    with write_lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def send_result(req_id, result):
    send({"jsonrpc": "2.0", "id": req_id, "result": result})


def send_error(req_id, code, message):
    send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})


def send_update(session_id, update):
    send({
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"sessionId": session_id, "update": update},
    })


def wait_for_response(req_id, timeout_s=600):
    event = threading.Event()
    holder = {}

    def set_response(message):
        holder["message"] = message
        event.set()

    with waiters_lock:
        waiters[req_id] = set_response
    event.wait(timeout_s)
    with waiters_lock:
        waiters.pop(req_id, None)
    return holder.get("message")


def new_session_id():
    session_counter[0] += 1
    return "mock-session-%d-%s" % (session_counter[0], uuid.uuid4().hex[:8])


def model_state():
    return {
        "currentModelId": "fake-model",
        "availableModels": [
            {"modelId": "fake-model", "name": "Fake Model"},
            {"modelId": "fake-model-2", "name": "Fake Model 2"},
        ],
    }


def handle_prompt(req_id, params):
    session_id = str(params.get("sessionId"))
    tool_call_id = "cmd-" + uuid.uuid4().hex[:12]
    prompt_text = ""
    content = params.get("prompt")
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                prompt_text += str(block.get("text", ""))
    log({
        "event": "prompt_received",
        "session_id": session_id,
        "tool_call_id": tool_call_id,
        "prompt_head": prompt_text[:160],
    })
    if "ELICIT_SINGLE_CUSTOM" in prompt_text or "ELICIT_SINGLE" in prompt_text or "ELICIT_MULTI" in prompt_text:
        handle_elicitation(session_id, req_id, prompt_text, tool_call_id)
        return
    send_update(session_id, {
        "sessionUpdate": "tool_call",
        "toolCallId": tool_call_id,
        "title": "Executar comando simulado",
        "kind": "execute",
        "status": "pending",
        "rawInput": {"command": "echo aprov-mock " + tool_call_id},
        "content": [{"type": "content", "content": {"type": "text", "text": "echo aprov-mock"}}],
    })
    next_agent_id[0] += 1
    agent_req_id = next_agent_id[0]
    permission_request = {
        "jsonrpc": "2.0",
        "id": agent_req_id,
        "method": "session/request_permission",
        "params": {
            "sessionId": session_id,
            "toolCall": {
                "toolCallId": tool_call_id,
                "title": "Executar comando simulado",
                "kind": "execute",
                "status": "pending",
                "content": [
                    {"type": "content", "content": {"type": "text", "text": "echo aprov-mock"}}
                ],
            },
            "options": [
                {"optionId": "allow-once", "name": "Permitir uma vez", "kind": "allow_once"},
                {"optionId": "allow-always", "name": "Permitir na sessao", "kind": "allow_always"},
                {"optionId": "reject-once", "name": "Negar", "kind": "reject_once"},
            ],
        },
    }
    send(permission_request)
    response = wait_for_response(agent_req_id)
    raw_result = None
    raw_error = None
    option_id = None
    outcome = "sem_resposta"
    decision = "unknown"
    if isinstance(response, dict):
        raw_result = response.get("result")
        raw_error = response.get("error")
        if isinstance(raw_result, dict):
            outcome_obj = raw_result.get("outcome")
            if isinstance(outcome_obj, dict):
                outcome = str(outcome_obj.get("outcome"))
                if outcome_obj.get("optionId") is not None:
                    option_id = str(outcome_obj.get("optionId"))
    if option_id == "allow-once" or option_id == "allow-always":
        decision = "accept"
    elif option_id == "reject-once":
        decision = "decline"
    elif outcome == "cancelled":
        decision = "cancel"
    log({
        "event": "permission_response",
        "session_id": session_id,
        "tool_call_id": tool_call_id,
        "request_id": agent_req_id,
        "outcome": outcome,
        "option_id": option_id,
        "decision": decision,
        "raw_result": raw_result,
        "raw_error": raw_error,
    })
    if decision == "accept":
        log({
            "event": "tool_executed",
            "session_id": session_id,
            "tool_call_id": tool_call_id,
            "decision": decision,
        })
        send_update(session_id, {
            "sessionUpdate": "tool_call_update",
            "toolCallId": tool_call_id,
            "status": "completed",
            "rawOutput": {"exitCode": 0, "stdout": "aprov-mock", "stderr": ""},
        })
        send_update(session_id, {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "EXECUTADO:" + tool_call_id},
        })
        send_result(req_id, {"stopReason": "end_turn"})
    elif decision == "decline":
        send_update(session_id, {
            "sessionUpdate": "tool_call_update",
            "toolCallId": tool_call_id,
            "status": "failed",
            "content": [{"type": "content", "content": {"type": "text", "text": "Permission denied"}}],
        })
        send_update(session_id, {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "NEGADO:" + tool_call_id},
        })
        send_result(req_id, {"stopReason": "end_turn"})
    else:
        send_update(session_id, {
            "sessionUpdate": "tool_call_update",
            "toolCallId": tool_call_id,
            "status": "failed",
            "content": [{"type": "content", "content": {"type": "text", "text": "Cancelled"}}],
        })
        send_update(session_id, {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "CANCELADO:" + tool_call_id},
        })
        send_result(req_id, {"stopReason": "cancelled"})



def handle_elicitation(session_id, req_id, prompt_text, tool_call_id):
    if "ELICIT_MULTI" in prompt_text:
        meta = None
        schema = {
            "type": "object",
            "properties": {
                "cores": {
                    "type": "array",
                    "title": "Cores",
                    "description": "Escolha as cores",
                    "items": {"type": "string", "enum": ["vermelho", "azul", "verde"]},
                    "minItems": 1,
                    "maxItems": 2,
                }
            },
            "required": ["cores"],
        }
    elif "ELICIT_SINGLE_CUSTOM" in prompt_text:
        meta = {"cognition.ai/allowOther": True}
        schema = {
            "type": "object",
            "properties": {
                "cor": {
                    "type": "string",
                    "title": "Cor",
                    "description": "Escolha a cor",
                    "enum": ["vermelho", "azul"],
                }
            },
            "required": ["cor"],
        }
    else:
        meta = None
        schema = {
            "type": "object",
            "properties": {
                "cor": {
                    "type": "string",
                    "title": "Cor",
                    "description": "Escolha a cor",
                    "enum": ["vermelho", "azul"],
                }
            },
            "required": ["cor"],
        }
    next_agent_id[0] += 1
    agent_req_id = next_agent_id[0]
    params = {
        "sessionId": session_id,
        "message": "Pergunta de teste",
        "mode": "form",
        "requestedSchema": schema,
    }
    if meta is not None:
        params["_meta"] = meta
    send({"jsonrpc": "2.0", "id": agent_req_id, "method": "elicitation/create", "params": params})
    response = wait_for_response(agent_req_id)
    raw_result = None
    raw_error = None
    action = "none"
    content = None
    if isinstance(response, dict):
        raw_result = response.get("result")
        raw_error = response.get("error")
        if isinstance(raw_result, dict):
            action = str(raw_result.get("action"))
            content = raw_result.get("content")
    log({
        "event": "elicitation_response",
        "session_id": session_id,
        "tool_call_id": tool_call_id,
        "outcome": action,
        "content": content,
        "raw_result": raw_result,
        "raw_error": raw_error,
    })
    send_update(session_id, {
        "sessionUpdate": "agent_message_chunk",
        "content": {"type": "text", "text": "RESPOSTA:" + json.dumps(content, ensure_ascii=False, sort_keys=True)},
    })
    send_result(req_id, {"stopReason": "end_turn"})


def handle_request(message):
    req_id = message.get("id")
    method = message.get("method")
    params = message.get("params") or {}
    if method == "initialize":
        send_result(req_id, {
            "protocolVersion": 1,
            "agentCapabilities": {
                "loadSession": True,
                "promptCapabilities": {"image": False, "audio": False, "embeddedContext": True},
            },
            "authMethods": [],
            "agentInfo": {"name": "aprov-mock", "version": "1"},
        })
        return
    if method == "session/new":
        sid = new_session_id()
        sessions[sid] = {"cwd": params.get("cwd")}
        log({"event": "session_new", "session_id": sid})
        send_result(req_id, {"sessionId": sid, "models": model_state()})
        send_update(sid, {"sessionUpdate": "available_commands_update", "availableCommands": []})
        return
    if method in ("session/load", "session/resume"):
        sid = str(params.get("sessionId") or new_session_id())
        sessions[sid] = {"cwd": params.get("cwd")}
        log({"event": "session_loaded", "session_id": sid, "method": method})
        result = {"models": model_state()}
        if method == "session/new" or method == "session/load":
            if method == "session/load":
                result = {"models": model_state()}
        send_result(req_id, result)
        return
    if method == "session/set_model":
        sid = str(params.get("sessionId"))
        send_result(req_id, {})
        return
    if method == "session/set_config_option":
        send_result(req_id, {"configOptions": []})
        return
    if method == "session/set_mode":
        send_result(req_id, {})
        return
    if method == "session/prompt":
        threading.Thread(target=handle_prompt, args=(req_id, params), daemon=True).start()
        return
    if method in ("session/cancel",):
        # Notification: cancels waiting prompts, if any.
        return
    if method == "session/close":
        sid = str(params.get("sessionId"))
        sessions.pop(sid, None)
        send_result(req_id, {})
        return
    if method == "authenticate":
        send_result(req_id, {})
        return
    send_error(req_id, -32601, "Method not found: %s" % method)


def main():
    log({"event": "agent_started"})
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except Exception as exc:
            sys.stderr.write("mock agent bad json: %s\n" % exc)
            sys.stderr.flush()
            continue
        if "method" in message:
            if message.get("id") is None:
                # Notification from client (session/cancel etc.).
                continue
            try:
                handle_request(message)
            except Exception as exc:
                send_error(message.get("id"), -32603, str(exc))
        else:
            # Response to an agent-to-client request.
            msg_id = message.get("id")
            with waiters_lock:
                waiter = waiters.get(msg_id)
            if waiter is not None:
                waiter(message)
    log({"event": "agent_stdin_closed"})


if __name__ == "__main__":
    main()
