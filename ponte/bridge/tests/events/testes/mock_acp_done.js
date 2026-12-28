#!/usr/bin/env node
// Agente ACP falso derivado do mock_acp_agent.js de tests/mcp/testes: nao pede permissao,
// responde a mensagem e termina o turno (gera run_settled completed) sem provedor real.
const readline = require('readline');
const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
function send(obj) { process.stdout.write(JSON.stringify(obj) + '\n'); }
function reply(id, result) { send({ jsonrpc: '2.0', id, result }); }
function replyErr(id, code, message) { send({ jsonrpc: '2.0', id, error: { code, message } }); }
function notify(method, params) { send({ jsonrpc: '2.0', method, params }); }
const configOptions = [
  { configId: 'model', name: 'Model', category: 'model', type: 'select', currentValue: 'mock-model',
    options: [ { value: 'mock-model', name: 'Mock Model' } ] },
  { configId: 'mode', name: 'Mode', category: 'mode', type: 'select', currentValue: 'code',
    options: [ { value: 'ask', name: 'Ask' }, { value: 'code', name: 'Code' } ] },
];
rl.on('line', (line) => {
  if (!line.trim()) return;
  let msg;
  try { msg = JSON.parse(line); } catch { return; }
  const { id, method, params } = msg;
  if (method === 'initialize') {
    reply(id, { protocolVersion: 2, info: { name: 'mock-done', version: '1' }, capabilities: { session: {} }, authMethods: [] });
  } else if (method === 'session/new') {
    const sessionId = 'mock-done-session-1';
    reply(id, { sessionId, configOptions });
    notify('session/update', { sessionId, update: { sessionUpdate: 'available_commands_update', availableCommands: [] } });
    notify('session/update', { sessionId, update: { sessionUpdate: 'config_option_update', configOptions } });
  } else if (method === 'session/load' || method === 'session/resume') {
    reply(id, { configOptions });
  } else if (method === 'session/close' || method === 'session/delete') {
    reply(id, {});
  } else if (method === 'session/prompt') {
    const sessionId = (params && params.sessionId) || 'mock-done-session-1';
    setTimeout(() => {
      send({ jsonrpc: '2.0', method: 'session/update', params: { sessionId, update: { sessionUpdate: 'user_message_chunk', content: { type: 'text', text: 'pedido' } } } });
      send({ jsonrpc: '2.0', method: 'session/update', params: { sessionId, update: { sessionUpdate: 'state_update', state: 'running' } } });
      send({ jsonrpc: '2.0', method: 'session/update', params: { sessionId, update: { sessionUpdate: 'agent_message_chunk', content: { type: 'text', text: 'done' } } } });
      send({ jsonrpc: '2.0', method: 'session/update', params: { sessionId, update: { sessionUpdate: 'state_update', state: 'idle', stopReason: 'end_turn' } } });
      reply(id, { stopReason: 'end_turn' });
    }, 60);
  } else if (method === 'session/cancel') {
    // notificacao
  } else if (id !== undefined) {
    replyErr(id, -32601, 'not supported: ' + method);
  }
});
rl.on('close', () => process.exit(0));
