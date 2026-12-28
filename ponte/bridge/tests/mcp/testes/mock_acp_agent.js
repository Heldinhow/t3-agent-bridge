#!/usr/bin/env node
// Agente ACP mínimo de teste: pede permissão e sai sem resposta (gera needs_input
// e input_resolved cancelled). Não registra nada em log nem em stdout além do protocolo.
const readline = require('readline');
const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
let nextId = 1000;
const pending = new Map();
function send(obj) { process.stdout.write(JSON.stringify(obj) + '\n'); }
function reply(id, result) { send({ jsonrpc: '2.0', id, result }); }
function replyErr(id, code, message) { send({ jsonrpc: '2.0', id, error: { code, message } }); }
function notify(method, params) { send({ jsonrpc: '2.0', method, params }); }
function request(method, params) {
  return new Promise((resolve) => { const id = nextId++; pending.set(id, resolve); send({ jsonrpc: '2.0', id, method, params }); });
}
const configOptions = [
  { configId: 'model', name: 'Model', category: 'model', type: 'select', currentValue: 'mock-model',
    options: [ { value: 'mock-model', name: 'Mock Model' } ] },
  { configId: 'mode', name: 'Mode', category: 'mode', type: 'select', currentValue: 'ask',
    options: [ { value: 'ask', name: 'Ask' }, { value: 'code', name: 'Code' } ] },
];
let promptN = 0;
rl.on('line', (line) => {
  if (!line.trim()) return;
  let msg;
  try { msg = JSON.parse(line); } catch { return; }
  if (msg.id !== undefined && msg.method === undefined) {
    const res = pending.get(msg.id);
    if (res) { pending.delete(msg.id); res(msg); }
    return;
  }
  const { id, method, params } = msg;
  if (method === 'initialize') {
    reply(id, { protocolVersion: 2, info: { name: 'mock-ask', version: '1' }, capabilities: { session: {} }, authMethods: [] });
  } else if (method === 'session/new') {
    const sessionId = 'mock-session-1';
    reply(id, { sessionId, configOptions });
    notify('session/update', { sessionId, update: { sessionUpdate: 'available_commands_update', availableCommands: [] } });
    notify('session/update', { sessionId, update: { sessionUpdate: 'config_option_update', configOptions } });
  } else if (method === 'session/load' || method === 'session/resume') {
    reply(id, { configOptions });
  } else if (method === 'session/close' || method === 'session/delete') {
    reply(id, {});
  } else if (method === 'session/prompt') {
    const sessionId = (params && params.sessionId) || 'mock-session-1';
    promptN += 1;
    setTimeout(() => {
      send({ jsonrpc: '2.0', method: 'session/update', params: { sessionId, update: { sessionUpdate: 'agent_message_chunk', content: { type: 'text', text: 'asking...' } } } });
      const p = request('session/request_permission', {
        sessionId,
        toolCall: { toolCallId: 'call-' + promptN, title: 'Run mock command', kind: 'execute' },
        options: [ { optionId: 'allow-once', name: 'Allow once', kind: 'allow_once' }, { optionId: 'reject-once', name: 'Deny', kind: 'reject_once' } ],
      });
      const timer = setTimeout(() => { process.exit(0); }, 900);
      p.then(() => {
        clearTimeout(timer);
        send({ jsonrpc: '2.0', method: 'session/update', params: { sessionId, update: { sessionUpdate: 'state_update', state: 'idle', stopReason: 'end_turn' } } });
        reply(id, { stopReason: 'end_turn' });
      });
    }, 40);
  } else if (method === 'session/cancel') {
    // notificação
  } else if (id !== undefined) {
    replyErr(id, -32601, 'not supported: ' + method);
  }
});
rl.on('close', () => process.exit(0));
