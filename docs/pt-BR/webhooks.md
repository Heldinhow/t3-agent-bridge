# Webhooks, avisos e HTTP inbox

[English](../en/webhooks.md) | [Português (Brasil)](webhooks.md)

Um **webhook** é só o caminho de saída: a ponte entrega **avisos** ao receptor do canal. Ele nunca leva comandos de volta. Os comandos entram pela `http_api`, `command_folder` ou `http_inbox` (veja [comandos](commands.md)) ou, no caso da HTTP inbox, como linhas `t3.answer` descritas abaixo.

## Tipos de aviso e níveis

| Aviso | Significado |
| --- | --- |
| `run.completed` | Uma execução de thread terminou com sucesso. |
| `run.failed` | Uma execução de thread falhou. |
| `run.cancelled` | Uma execução de thread foi cancelada. |
| `request.opened` | O T3 está esperando uma aprovação ou resposta de pergunta. |
| `request.resolved` | Um pedido foi resolvido (por um canal ou externamente no T3). |
| `bridge.alert` | Alertas de conectividade ponte/T3, token recusado, escopo insuficiente, protocolo incompatível, recuperação. |

O `level` filtra os avisos antes da fila. `bridge.alert` sai em todos os níveis.

| Aviso | `all` | `important` (padrão) | `requests` |
| --- | --- | --- | --- |
| `request.opened` | sim | sim | sim |
| `request.resolved` | sim | sim | sim |
| `run.failed` | sim | sim | não |
| `run.completed` | sim | não | não |
| `run.cancelled` | sim | não | não |
| `bridge.alert` | sim | sim | sim |

## Payload canônico

O payload canônico (`format: "canonical"`) é enviado byte a byte:

```json
{
  "v": 2,
  "id": "<64 lowercase hex chars: sha256 of the internal fact id>",
  "type": "request.opened",
  "occurred_at": "2026-01-02T03:04:05.000Z",
  "thread": {"title": "Example thread"},
  "text": "\"Example thread\" is waiting for your approval.",
  "request": {
    "kind": "approval",
    "ref": "r_1a2b3c4d",
    "code": "ABCD2345",
    "choices": ["approve", "deny"],
    "expires_at": "2026-01-03T03:04:05.000Z"
  }
}
```

- `thread.title` é limpo/truncado (máx. 80 chars) ou `null`.
- `text` é localizado por `installation.locale` (`pt-BR`/`en`).
- `request` só existe em `request.opened` e `request.resolved`; em `request.resolved` tem só `kind`.
- Em `request.opened` cada canal recebe o próprio `ref` (curto e estável `r_<8 hex>`) e `code` (8 caracteres aleatórios de `ABCDEFGHJKLMNPQRSTUVWXYZ23456789`), além de `choices` (`["approve","deny"]`) e `expires_at` (TTL de pedido de 24 h neste build). Pedidos sem refs gerados podem ter só `kind`.
- Ids internos de thread/execução/pedido não aparecem fora do `id` com hash. Ids de evento são hashes estáveis de ids internos de fato, então repetições são deduplicadas.

## Formatos

- `canonical` — o JSON acima, literal.
- `muse` — `{"type":"event","text":<text>,"event":"run"|"request","state":"completed"|"failed"|"cancelled"|"alert"|"question"|"approval"|"resolved","title":<title or null>}`. Não leva `ref`, `code` nem ids. Um canal usando `muse` não consegue responder pelo `http_inbox` (o aviso não tem `ref`/`code`); pela HTTP API ou pasta de comandos, chame `t3.pending` para obter o `ref` do canal.
- `max` — `{"type":<notice type>,"title":<title or null>,"content":<text>,"numbers":[],"tags":[...],"media_url":null,"timestamp":<occurred_at>}`. Em `request.opened`, `tags` leva `"ref:<ref>"` e `"code:<code>"`. Use `canonical` ou `max` quando o respondedor precisa de `ref`/`code` (por exemplo `http_inbox`).

## Autenticação e entrega de webhook

Os segredos são lidos de `<ROOT>/secrets/<id>.output` (privado; veja [configuração](configuration.md#segredos-e-arquivos-privados)).

- `auth: "bearer"` — uma linha com token `[A-Za-z0-9._~+/=-]` (máx. 16384 bytes, CR/LF finais removidos). Envia `Authorization: Bearer <token>`. **Sucesso é HTTP 200 exatamente.**
- `auth: "standard-webhooks"` — `whsec_<chave base64>` (o base64 precisa decodificar para chave não vazia). Envia:
  - `webhook-id: evt_<event id>`
  - `webhook-timestamp: <segundos unix>`
  - `webhook-signature: v1,<base64(HMAC-SHA256(chave, "<webhook-id>.<webhook-timestamp>.<body>"))>`
  - **Sucesso é HTTP 202 exatamente.**

Regras de entrega:

- Os pedidos rodam sem shell, com curl `--noproxy *`, sem redirecionamento, ambiente mínimo, cabeçalhos passados pelo stdin do curl `--config -` e corpo em arquivo temporário privado apagado depois. Limites padrão de conexão/tempo total são 10 s / 30 s. Regras de URL: HTTPS com host válido, ou HTTP só em loopback (`127.0.0.1` ou `[::1]`); sem usuário/senha.
- Retenta com backoff exponencial por item (1 s, 2 s, 4 s, 8 s, 16 s, 32 s, 60 s, teto 60 s) em `408`, `429`, `5xx`, timeout, falha de rede/curl e erro temporário de spawn do HTTP.
- Pausa o canal em qualquer outro `2xx` (status errado para o modo de auth), outro `4xx`, URL/corpo/cabeçalho/formato inválido ou segredo ausente/inválido. Cada canal tem fila FIFO e worker próprios; os outros continuam rodando.
- **A pausa é persistente** em `ponte.sqlite`. Reiniciar e trocar o segredo não retomam um canal pausado, e não há comando de produção de CLI para retomar (veja [operações](operations.md#limitações-conhecidas)).
- A limpeza roda na partida e a cada 24 h no daemon: linhas de outbox entregues com mais de 30 dias, fatos com mais de 30 dias (exceto `bridge.*` e fatos ainda referenciados) e pedidos/respostas/refs encerrados com mais de 30 dias são removidos.

## HTTP inbox

`input: {"adapter":"http_inbox","url":"https://...","max_poll_s":2}`. O poller consulta a inbox só enquanto existe um pedido aberto (ou reivindicado) cujo aviso `request.opened` já foi **entregue** ao outbox daquele canal e cujo ref ainda é válido. Um canal com `http_inbox` precisa, portanto, de saída `webhook` funcionando que aceite o aviso do pedido; sem isso o poller fica ocioso. O `http_inbox` aceita só `approve` e `deny`, nunca resposta livre a pergunta.

Contrato HTTP:

- `GET <url>?since=<N>` (ou `&since=<N>` se a URL já tiver consulta) com `Authorization: Bearer <token>` de `<ROOT>/secrets/<id>.input` (mesmo conjunto de caracteres, máx. 16384 bytes). A URL precisa ser HTTPS; o curl roda sem proxy/redirecionamento, tempo limitado por `max_poll_s` (teto de 10 s), corpo limitado por `limits.webhook_body_bytes`.
- Resposta de sucesso é HTTP 2xx com JSON `{"count": <inteiro não negativo>, "messages": [...]}`. `count` é o total de linhas e uma leitura normal devolve o sufixo a partir de `since`, então `count == since + len(messages)`; quando `since >= count`, `messages` precisa ser `[]`.
- **Primeira leitura** manda `since=9007199254740991` e espera `messages: []` (só `count` inicializa o cursor). Mensagens na primeira leitura geram `first_read_not_empty` e são retentadas depois.
- A ponte guarda `count`, o último índice processado e o hash âncora da última linha em `ponte.sqlite`. Se `count` encolher ou a linha âncora mudar, relê desde `since=0`. Contagem divergente (`count != since + len(messages)`) reporta `count_mismatch` sem avançar o estado. Erros classificados como `pause` (400/401/403/segredo/URL ruim) não pausam o canal aqui; o laço continua consultando em `max_poll_s` depois de erros retentáveis também.
- Linhas ignoradas/estranhas ainda avançam o cursor. Uma linha só é mensagem válida se for objeto com `received_at` string e campo `payload`. O payload precisa ser objeto com `type: "t3.answer"`, `decision: "approve"|"deny"` e strings ASCII imprimíveis `ref` e `code` (1–128 chars); `totp` opcional é string ou `null`. Outros campos/tipos/decisões são ignorados.
- Tanto `approve` quanto `deny` exigem `ref` e `code` válidos e de uso único para aquele canal. O pedido é achado por `code`, depois `ref` é comparado em tempo constante com o ref esperado daquele canal; valores desconhecidos, expirados, usados ou trocados são ignorados sem mudar estado. Toda resposta aceita conta como `user_approved: true`.
- Quando `authenticator: true`, `approve` exige `totp` válido; `deny` não exige TOTP mas continua precisando de `ref`/`code` válidos. Entrega duplicada da mesma linha (mesmo índice e hash do payload) é idempotente; o mesmo code numa linha nova é ignorado depois de usado; disputas entre canais têm um só vencedor no árbitro.

Exemplo de resposta GET para `?since=1` com uma linha de resposta:

```json
{
  "count": 2,
  "messages": [
    {
      "received_at": "2026-01-02T03:04:05.000Z",
      "payload": {
        "type": "t3.answer",
        "ref": "r_1a2b3c4d",
        "code": "ABCD2345",
        "decision": "approve",
        "totp": "123456"
      }
    }
  ]
}
```

`received_at` é uma string opaca usada na identidade da linha; a ponte não a interpreta como data. `totp` pode ser omitido ou `null` quando `authenticator` é false ou para `deny`.
