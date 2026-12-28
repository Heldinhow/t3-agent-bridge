# T3 Agent Bridge

[English](README.md) | **Português (Brasil)**

**Saiba quando o T3 Code precisa de você e responda de onde o seu agente estiver.**

Quando uma thread do T3 Code pede aprovação, faz uma pergunta, termina ou falha, a ponte manda um **webhook** para o seu agente ou bot. O agente pergunta a você, devolve a sua resposta com uma chamada HTTP, e a thread continua.

Ela roda no seu próprio computador, ao lado do T3 Code, como um programa separado escrito em [Blood](https://github.com/anomalyco/blood). Agentes na mesma máquina usam a **HTTP API** local; há alternativas para agentes que [só gravam arquivos](docs/pt-BR/commands.md) ou que [rodam em outra máquina](docs/pt-BR/webhooks.md).

> Vai configurar com um agente de código? Aponte-o para [`AGENT_SETUP_PROMPT.md`](AGENT_SETUP_PROMPT.md).

## O que é e para quem serve

A T3 Agent Bridge é para quem roda o T3 Code localmente e quer:

- receber avisos fora do T3 quando uma thread termina, falha, é cancelada, espera aprovação ou espera resposta;
- aprovar ou negar chamadas de ferramenta, ou responder perguntas, a partir de um bot, automação de celular, script ou processo local;
- manter um registro local durável de avisos, pedidos pendentes e respostas;
- acionar um conjunto pequeno e permitido de ações da CLI do T3 (`t3.start`, `t3.send`, tokens) a partir dos mesmos canais.

Ela **não** é um plugin do T3 Code e nunca abre o banco interno nem os arquivos de estado do T3 Code. É um processo separado com o próprio estado SQLite (`ponte.sqlite`), a própria trava de instância e os próprios arquivos privados.

Vocabulário do projeto: um **canal** é um agente ou destino; um **aviso** é uma mensagem que a ponte envia; o **webhook** é só o caminho de saída. Os caminhos de entrada são **HTTP API**, **pasta de comandos** e **HTTP inbox**. Veja [`GLOSSARY.md`](GLOSSARY.md) e [`docs/adr/0001-one-json-command-protocol-over-http-api-or-command-folder.md`](docs/adr/0001-one-json-command-protocol-over-http-api-or-command-folder.md).

## Exemplo de ponta a ponta

1. Uma thread no T3 Code pede aprovação para rodar um comando.
2. A ponte envia um **aviso por webhook** ao receptor do canal. Nos formatos `canonical` ou `max` o aviso traz uma referência de uso único (`ref`) e um código; `muse` não traz, então o agente pode buscar a referência com `t3.pending`.
3. A pessoa decide aprovar ou negar. O agente manda um comando JSON para a HTTP API local e recebe o resultado na mesma resposta HTTP:

```sh
curl -sS -X POST "http://127.0.0.1:8173/v1/commands" \
  -H "Authorization: Bearer <API_SECRET>" \
  -H "Content-Type: application/json" \
  -d '{"id":"approve-1","type":"t3.answer","ref":"<REF>","decision":"approve","user_approved":true,"totp":"<TOTP_CODE>"}'
```

Resposta (HTTP 200, `ok` verdadeiro quando o T3 confirmou):

```json
{"id":"approve-1","ok":true,"result":{"outcome":"confirmed","decision":"accept","ref":"<REF>"}}
```

`user_approved: true` é a declaração do agente de que a pessoa decidiu; não é prova. Quando o canal tem `authenticator: true`, o código TOTP é a prova. Um agente nunca deve aprovar sem uma decisão explícita da pessoa.

## Recursos

- **Eventos do T3 via MCP**: três streams de eventos MCP mais reconciliação periódica com chamadas MCP de lista/leitura de threads; token somente leitura com escopo `orchestration:read`.
- **Seis tipos de aviso**: `run.completed`, `run.failed`, `run.cancelled`, `request.opened`, `request.resolved`, `bridge.alert`.
- **Níveis por canal**: `all`, `important` (padrão), `requests`; `bridge.alert` sai sempre.
- **Saída webhook** (só saída): formatos `canonical`, `muse`, `max`; autenticação `bearer` (espera HTTP 200) ou `standard-webhooks` (HMAC-SHA256, espera HTTP 202); fila FIFO por canal com retentativa exponencial e pausa persistente em falhas permanentes.
- **Três caminhos de entrada** (comandos JSON recebidos):
  - `http_api` — servidor HTTP local em `127.0.0.1`, padrão para agente na mesma máquina que faz chamadas HTTP;
  - `command_folder` — pasta privada para agente que só grava arquivos;
  - `http_inbox` — inbox HTTPS consultada pela ponte para agente em outra máquina.
- **Cinco tipos de comando**: `t3.status`, `t3.pending`, `t3.answer`, `t3.start`, `t3.send`.
- **Autenticador TOTP por canal** (opcional, ligado por padrão): RFC 6238 HMAC-SHA1, 6 dígitos, passo de 30 s, janela ±1 passo, códigos de uso único e bloqueio após falhas.
- **Árbitro**: exatamente um canal vence cada pedido; respostas duplicadas e tardias são tratadas de forma determinística; o diário durável torna a repetição segura.
- **Estado local apenas** em `ponte.sqlite` e arquivos privados; sem acesso ao banco do T3.
- **CLI**: login/emissão/renovação/verificação de tokens, diagnóstico (`start`, `hold`), `observe` passivo, `report` em JSON e o daemon `run`.

## Arquitetura

```mermaid
flowchart LR
  T3["T3 Code<br/>MCP and internal WebSocket"] -->|"events"| B["Bridge<br/>ponte run"]
  B -->|"webhook notice"| W["Webhook receiver"]
  A["Agent on same machine"] -->|"HTTP API JSON command"| B
  B -->|"JSON result"| A
  F["Agent that writes files"] -->|"command folder JSON"| B
  B -->|"polls HTTPS inbox"| I["HTTP inbox service"]
  B --- DB["ponte.sqlite<br/>journal and secrets"]
```

O `ponte run` executa os streams de eventos, o reconciliador, os workers de outbox, as tarefas de pasta de comandos, os pollers de HTTP inbox, o servidor HTTP local (só quando um canal ligado o usa), a recuperação e a limpeza em um único processo.

## Instalação resumida

Requisitos: T3 Code rodando localmente, a CLI do T3 (no Windows o lançador padrão `t3.cmd` funciona para `t3.start`/`t3.send`; emitir token ainda exige um executável nativo), `curl`, `git`, `bash` e Python 3 apenas para rodar as suítes de teste. O Blood 0.0.23 é baixado e verificado pelos scripts de preparação; ele não está neste repositório.

Clone e compile (passo a passo completo em [instalação](docs/pt-BR/installation.md)):

```sh
git clone https://github.com/Heldinhow/t3-agent-bridge.git
cd t3-agent-bridge
bash ponte/preparar-windows.sh   # Windows (Git Bash); macOS/Linux: bash ponte/preparar-unix.sh
cd ponte/bridge
. ../env-win.sh                  # macOS/Linux: . ../env.sh
blood pkg lock && blood check && blood build --release app.main -o app/ponte.exe
```

**Windows** (PowerShell, na raiz do repositório):

```powershell
powershell -ExecutionPolicy Bypass -File .\ponte\instalacao\instalar-windows.ps1 `
  -PonteExe .\ponte\bridge\app\ponte.exe -Config .\ponte\instalacao\config.json
```

O instalador cria a raiz privada (`%LOCALAPPDATA%\ponte-blood`), copia binário e config, roda `ponte create` e registra a tarefa de logon `PonteBlood` **sem iniciá-la**. Mantenha-a parada; crie os segredos, rode `login-mcp`, `issue-operate` e `verify-stored`, depois inicie a tarefa.

**macOS** (bash, em `ponte/instalacao`):

```sh
./instalar-mac.sh ../bridge/app/ponte ./config.json
```

O instalador do macOS carrega o LaunchAgent na hora e **não** roda `ponte create`. Pare-o antes, crie o banco, grave os segredos, emita e verifique os tokens, depois carregue-o de novo:

```sh
ROOT="$HOME/Library/Application Support/ponte-blood"
launchctl bootout "gui/$(id -u)/com.ponte.blood" 2>/dev/null || true
"$ROOT/bin/ponte" create "$ROOT"
# grave os segredos em "$ROOT/secrets" (veja a documentação de instalação)
"$ROOT/bin/ponte" login-mcp "$ROOT"
"$ROOT/bin/ponte" issue-operate "$ROOT"
"$ROOT/bin/ponte" verify-stored "$ROOT"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.ponte.blood.plist"
```

Todo comando da ponte pega a trava de instância `<ROOT>/.lock`, então pare o serviço antes de `create`, emissão/renovação de tokens, `verify-stored` ou qualquer outro comando; senão você recebe `ERROR kind=already_locked`. `--home`, `--t3-home` e `--tmp` têm como padrão `HOME`/`USERPROFILE`, `T3CODE_HOME` ou `<home>/.t3`, e `<ROOT>/tmp` (criado privado).

## Configuração mínima com `http_api`

Copie [`ponte/instalacao/config.example.json`](ponte/instalacao/config.example.json) para `<ROOT>/config.json` (modo `0600` / DACL privada) e edite caminhos, endereços, portas e dados dos canais. Exemplo mínimo válido:

```json
{
  "version": 2,
  "installation": { "name": "ponte-blood", "locale": "en" },
  "http_api": { "port": 8173 },
  "t3": { "address": "http://127.0.0.1:4891" },
  "channels": [
    {
      "id": "agent",
      "enabled": true,
      "level": "important",
      "authenticator": true,
      "output": {
        "adapter": "webhook",
        "url": "https://webhook.example.invalid/agent",
        "auth": "bearer",
        "format": "canonical"
      },
      "input": { "adapter": "http_api" }
    }
  ],
  "paths": { "t3_cli": "/usr/local/bin/t3" }
}
```

O bloco `http_api` é de topo, opcional, e aceita só `port` (1024–65535). Ele abre porta somente se um canal ligado tiver `input.adapter: "http_api"`; sem isso, o bloco não faz nada. O servidor escuta só em `127.0.0.1`, aceita só `POST /v1/commands`, exige `Host` igual a `127.0.0.1:<porta>` ou `localhost:<porta>`, recusa qualquer `Origin` e exige `Authorization: Bearer <segredo>` de `<ROOT>/secrets/<id>.input` (no mínimo 32 caracteres, único por canal). Proxy que reescreve `Host` recebe 403. Referência completa: [configuração](docs/pt-BR/configuration.md).

## Como aprovar

1. Um pedido abre. O aviso traz `request.kind` (`approval` ou `question`) e, para `request.opened` nos formatos `canonical`/`max`, `ref` e `code`. Em `muse`, ou quando o aviso não estiver disponível, chame `t3.pending` para pegar o `ref` daquele canal.
2. Pergunte à pessoa. Nunca decida por ela.
3. Envie `t3.answer` pelo caminho de entrada do canal:
   - aprovação: `ref`, `decision` (`approve` ou `deny`), `user_approved: true` e `totp` quando o canal tem `authenticator: true` e a decisão é `approve`;
   - pergunta: `ref` e `text` (até 4000 caracteres, não vazio, sem começar com `-`).
   - `t3.answer` usa só `ref`; `code` não faz parte deste protocolo. O `http_inbox` continua exigindo `ref` e `code`.
4. Use um `id` novo para cada tentativa nova. Repetir o mesmo `id` com o mesmo conteúdo devolve o resultado gravado (inclusive uma falha de TOTP já gravada); conteúdo diferente com o mesmo id é `id_conflict`. O mesmo `id` serve para repetir após queda de conexão. `interrupted` significa que o comando pode ter executado: confira antes de tentar de novo. `t3.status` e `t3.pending` são só leitura e sempre executam de novo.

Referência completa de comandos, exemplos curl/PowerShell, status HTTP e todos os `error.code`: [comandos](docs/pt-BR/commands.md).

## Segurança em poucas linhas

- Nada de segredos no `config.json`: chaves com cara de token/senha/bearer são recusadas, assim como chaves desconhecidas ou repetidas.
- Segredos ficam em arquivos privados em `<ROOT>/secrets/`: `<id>.output` (webhook), `<id>.input` (Bearer do HTTP API/HTTP inbox) e `<id>.totp`; tokens ficam só em `ponte.sqlite`. Nada secreto é impresso em log, erro ou saída; URLs são redigidas.
- Arquivos e pastas precisam ser privados: POSIX dono + `0600`/`0700` sem symlinks/hardlinks; Windows DACL protegida sem reparse points nem entradas frouxas.
- `http_api` é só loopback e não tem CORS; Host, Origin, Bearer, Content-Type, tamanho, tempo e concorrência são conferidos antes de executar qualquer coisa.
- TOTP é de uso único com bloqueio; `user_approved` sozinho nunca é prova.

## Principais limitações

- **Lançador `t3.cmd` no Windows**: `t3.start`, `t3.send` e os comandos de thread do formato antigo da pasta de comandos leem o `t3.cmd` padrão e iniciam o executável do T3 direto; `.bat` e qualquer outro `.cmd` são recusados. `issue-operate` e `renew-operate` ainda exigem uma CLI do T3 nativa `.exe`/`.com`, então sem uma e sem token de operação, aprovações, respostas e `t3.pending` pela ponte falham (`no_token`). Avisos por webhook e `login-mcp` continuam funcionando.
- **HTTP API é só local**: `127.0.0.1`/`localhost` com conferência exata de Host. Proxy reverso ou túnel que muda o Host recebe 403; acesso remoto não foi validado e não é suportado.
- **Pausa de canal persiste**: falha permanente de webhook/segredo/formato pausa o canal em `ponte.sqlite`; não há comando de CLI para retomar e reiniciar não limpa.
- **HTTP inbox só consulta depois de um aviso entregue** para um pedido aberto, então o canal precisa de saída webhook funcionando; aceita só `approve`/`deny`, nunca resposta livre.
- **Sem comando de CLI para cadastrar TOTP**: grave `secrets/<id>.totp` manualmente.
- **Plataformas**: testado no Windows; Linux é coberto pelo CI; macOS está implementado mas ainda não foi testado neste branch. Linux não tem script de instalação.
- Interfaces internas MCP/WebSocket do T3 podem mudar numa atualização do T3.

Lista completa: [operações](docs/pt-BR/operations.md#limitações-conhecidas).

## Documentação

- [Instalação](docs/pt-BR/installation.md)
- [Configuração](docs/pt-BR/configuration.md)
- [Comandos: HTTP API, pasta de comandos, tipos, erros](docs/pt-BR/commands.md)
- [Webhooks, formatos de aviso e HTTP inbox](docs/pt-BR/webhooks.md)
- [Operações: CLI, atualizar, desinstalar, diagnóstico, limitações](docs/pt-BR/operations.md)
- [Desenvolvimento e testes](docs/pt-BR/development.md)

## Licença e crédito

Este projeto é distribuído sob a **licença MIT**; veja [`LICENSE`](LICENSE).

É escrito em **Blood** 0.0.23 da Anomaly: <https://github.com/anomalyco/blood> (MIT). O Blood não está incluído neste repositório; os scripts de preparação baixam a release e o código fixados com verificação. O T3 Code é um produto separado; este repositório não é afiliado nem endossado pelo T3 Code ou pela Anomaly.
