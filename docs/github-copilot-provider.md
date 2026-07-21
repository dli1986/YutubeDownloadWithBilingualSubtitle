# GitHub Copilot Provider Adapter — Implementation Guide

## Purpose

This guide instructs an LLM agent to implement a **GitHub Copilot provider adapter** that integrates
alongside an existing codebase already using a local Ollama service. The adapter must be fully
isolated from the Ollama communication path — no shared state, no conflicting configuration, no
changes to existing provider logic.

The goal is a drop-in provider that lets the application select GitHub Copilot (and the models it
exposes: Claude, GPT-4o, etc.) as an alternative to local Ollama models, using the same provider
interface pattern already established in the codebase.

---

## Background: How GitHub Copilot API Access Works

### The client ID problem (and why the SDK solves it)

`api.githubcopilot.com` is not a public API. GitHub maintains a server-side allowlist of approved
OAuth App client IDs. Applications that call this API directly (like VS Code, OpenCode) had to be
individually approved by GitHub.

**Do not attempt to call `api.githubcopilot.com` directly in a personal project.** Your own
registered GitHub OAuth App will not be on the allowlist.

### The official solution: `github/copilot-sdk`

GitHub publishes an official SDK at https://github.com/github/copilot-sdk that solves this cleanly:

```
Your App
   ↓
SDK Client  (npm / pip / go get / etc.)
   ↓  JSON-RPC
Copilot CLI binary   ← GitHub's approved client; bundled automatically for Node/Python/.NET
   ↓
api.githubcopilot.com
```

The SDK wraps the **Copilot CLI binary**. The CLI is the approved client. Your app talks to the CLI
over a local JSON-RPC socket. You never touch `api.githubcopilot.com` directly.

**Authentication**: you generate a GitHub OAuth token (via Device Flow or any OAuth flow) for your
own registered GitHub OAuth App, and pass that token to the SDK. The SDK/CLI validates the
subscription and proxies all model calls.

### Why Device Flow is the right auth mechanism

GitHub's Device Flow (RFC 8628) is designed for CLI tools and headless applications — exactly this
use case. The user visits a URL once, enters a short code, approves access, and your app receives a
durable OAuth token. No browser redirect required in the app itself.

Flow summary:
```
1. POST https://github.com/login/device/code
        { client_id, scope: "read:user" }
   → device_code, user_code, verification_uri, interval

2. Show the user:  "Visit <verification_uri> and enter code: <user_code>"

3. Poll  POST https://github.com/login/oauth/access_token
        { client_id, device_code, grant_type: "urn:ietf:params:oauth:grant-type:device_code" }
   → keep polling every `interval` seconds until access_token arrives

4. Store access_token securely (env var, keychain, or local credentials file)

5. Pass token to SDK on each session
```

---

## Prerequisites

Before implementing, confirm:

1. **GitHub OAuth App registered** at https://github.com/settings/developers
   - Application name: your project name
   - Homepage URL: any valid URL
   - Authorization callback URL: not needed for Device Flow, set to `http://localhost`
   - Copy the **Client ID** (public, safe to embed in code)
   - No Client Secret is needed for Device Flow

2. **GitHub Copilot subscription** on the GitHub account that will authorize the app
   (Individual, Business seat, or Enterprise seat all work)

3. **SDK installed** for your project language:
   - Node.js/TypeScript: `npm install @github/copilot-sdk`
   - Python: `pip install github-copilot-sdk`
   - Go: `go get github.com/github/copilot-sdk/go`
   - .NET: `dotnet add package GitHub.Copilot.SDK`

---

## Implementation Tasks

### Task 1 — Understand the existing provider interface

Before writing any new code, read the existing codebase to answer:

- What is the interface/abstract class/protocol that providers must implement?
- How does the Ollama provider register itself?
- How does the rest of the application select and call a provider?
- Where are provider configurations stored (env vars, config file, CLI flags)?
- What does a provider call look like? (streaming vs. non-streaming, message format, etc.)

Do not proceed to Task 2 until you have a clear model of the existing provider contract.

### Task 2 — Create the isolated provider module

Create a new module/package/directory for the Copilot provider. Suggested names:
- `providers/github-copilot/` (Node.js/Python)
- `internal/copilot/` (Go)
- `GithubCopilot/` (.NET)

**Rules for isolation:**
- No imports from the Ollama provider module
- No shared singleton state with existing providers
- No modifications to existing provider files
- Configuration must be namespaced (e.g. `COPILOT_*` env vars, not reusing `OLLAMA_*` names)

### Task 3 — Implement Device Flow authentication

Create an auth module inside the Copilot provider directory. It must:

1. Read `CLIENT_ID` from a constant or environment variable (e.g. `COPILOT_GITHUB_CLIENT_ID`)
2. Implement the Device Flow as described in the Background section above
3. Print the verification URL and user code to stdout clearly:
   ```
   To authenticate with GitHub Copilot:
     1. Open: https://github.com/login/device
     2. Enter code: XXXX-XXXX
   Waiting for authorization...
   ```
4. Poll with the correct interval (respect the `interval` field from the device code response)
5. Handle `slow_down` errors by adding 5 seconds to the polling interval
6. On success, store the token:
   - Preferred: write to a local credentials file (e.g. `~/.config/<yourapp>/copilot-auth.json`)
   - Acceptable: environment variable `COPILOT_GITHUB_TOKEN`
7. Expose a `login()` command and a `logout()` command
8. Expose a `getToken()` function used by the provider at runtime

Token storage schema:
```json
{
  "type": "oauth",
  "access_token": "<github_oauth_token>",
  "stored_at": "<ISO8601 timestamp>"
}
```

Note: GitHub OAuth tokens issued via Device Flow do not expire by default (unless the app is
configured with token expiration). No refresh logic is required unless you observe 401 responses.

### Task 4 — Implement the provider adapter using the SDK

Wire the SDK into the provider interface identified in Task 1.

**SDK initialization pattern** (Node.js example — adapt to your language):
```typescript
import { CopilotClient } from "@github/copilot-sdk"

const client = new CopilotClient({
  auth: {
    type: "token",
    token: await getToken(),   // from Task 3
  },
})
```

**Chat/completion call pattern:**
```typescript
const response = await client.chat({
  model: "claude-sonnet-4-5",   // or "gpt-4o", "gpt-4.1", etc.
  messages: [
    { role: "system", content: systemPrompt },
    { role: "user", content: userMessage },
  ],
  stream: true,
})
```

Adapt the SDK call to match the message format your existing provider interface expects. If your
existing providers use a specific request/response shape, write a thin translation layer inside the
Copilot provider module — do not change the interface.

### Task 5 — Model listing

The SDK exposes available models at runtime. Fetch and cache them on first use:

```typescript
const models = await client.models()
// Returns array of model objects with id, name, capabilities, etc.
```

Map the SDK model list to whatever model descriptor format the rest of the application uses.
Cache the result for the duration of the process (or with a short TTL like 5 minutes).

### Task 6 — Provider registration

Register the Copilot provider using the same mechanism used to register the Ollama provider.
The provider should only be active if:
- A valid token exists (from Task 3)
- The user has explicitly configured Copilot as a provider (env var or config key)

Suggested activation config:
```
COPILOT_ENABLED=true
COPILOT_GITHUB_CLIENT_ID=<your OAuth App client ID>
COPILOT_DEFAULT_MODEL=claude-sonnet-4-5
```

If `COPILOT_ENABLED` is not set or token is missing, the provider silently does not register —
the application continues to use Ollama without any error.

### Task 7 — CLI commands

Add two commands to the application's CLI (or a standalone script if the app has no CLI):

```
<app> copilot login     — runs Device Flow, stores token
<app> copilot logout    — removes stored token
<app> copilot status    — shows whether token exists and which models are available
```

These commands must be runnable independently of the main application flow.

---

## File Structure (suggested)

```
providers/
  ollama/          ← existing, do not touch
    ...
  github-copilot/  ← new, fully isolated
    index.ts       ← provider adapter implementing the shared interface
    auth.ts        ← Device Flow login/logout/getToken
    models.ts      ← model listing and caching
    config.ts      ← reads COPILOT_* env vars, validates
    README.md      ← usage instructions for this provider
```

---

## Error Handling Requirements

| Scenario | Behavior |
|---|---|
| Token missing, provider requested | Print clear message: "Run `<app> copilot login` first" |
| Token present but subscription expired/invalid | Catch 401/403, print actionable message |
| `slow_down` during Device Flow polling | Add 5s to interval, continue polling silently |
| `authorization_pending` during polling | Continue polling at current interval |
| `access_denied` during polling | Print "Authorization cancelled by user", exit cleanly |
| `expired_token` during polling | Print "Device code expired. Please run login again", exit |
| SDK/CLI binary missing | Print install instructions for the language SDK |
| Network error to GitHub | Retry with backoff, print status to stderr |

---

## What NOT to do

- Do not modify `api.githubcopilot.com` calls directly — use the SDK exclusively
- Do not reuse the Ollama provider's HTTP client, base URL, or config keys
- Do not store the GitHub OAuth token in a location readable by other users (use 0600 file perms)
- Do not hardcode a borrowed client ID from another app (OpenCode, VS Code) — register your own
- Do not add the credentials file to version control — add it to `.gitignore`
- Do not change the existing provider interface to accommodate Copilot — adapt Copilot to the interface

---

## Reference: OpenCode's Copilot Auth Pattern (for understanding only)

OpenCode's implementation at `packages/opencode/src/plugin/github-copilot/copilot.ts` is a useful
reference for understanding the Device Flow polling logic and how the token is passed as a Bearer
header. Key observations:

- Client ID `Ov23li8tweQw6odWQebz` is OpenCode's own registered OAuth App — do not reuse it
- The token is stored as an `oauth` type with `refresh` and `access` both set to the GitHub token
- OpenCode calls `api.githubcopilot.com` directly because it is an approved client — you must use
  the SDK instead
- The `slow_down` and `authorization_pending` handling in OpenCode is the correct RFC 8628 pattern
  to follow

---

## Windows Setup Notes

This section records practical steps discovered during Windows setup where the SDK's automatic
credential discovery does not work out of the box.

### Known issues on Windows

1. **SDK cannot auto-read `copilot login` credentials** — The CLI sub-process spawned in JSON-RPC
   stdio mode does not reliably read stored credentials, resulting in `Not authenticated`.
   **Workaround**: extract the token explicitly and set `COPILOT_GITHUB_TOKEN` in `.env`.

2. **`copilot logout` command does not exist** — The CLI has no logout subcommand.
   To clear stored credentials, use the helper script with `--clear` (see Step 2).

3. **`copilot login` does not refresh an existing token** — If a credential already exists in
   Windows Credential Manager, the CLI returns "Signed in successfully" without writing a new
   token. Always run `--clear` first when refreshing.

4. **Credential Manager key format changed in v1.0.71** — Older versions used
   `copilot-cli/https://github.com:<user>`, newer versions use
   `https://github.com:<user>.copilot-cli`. The helper script tries both automatically.

5. **Credential blob is UTF-16LE** — Windows stores strings as UTF-16LE; naive UTF-8 decoding
   produces embedded null bytes. The helper script handles this automatically.

---

### Helper script: `scripts/update_copilot_token.py`

Located at `scripts/update_copilot_token.py` in the project root. Handles all the above issues.

**Commands:**

```cmd
# Step A — clear old credential (run before re-login)
python scripts/update_copilot_token.py --clear

# Step B — authenticate (run after --clear)
copilot login

# Step C — extract token, write to .env, verify, list models
python scripts/update_copilot_token.py
```

Run all three from the **project root** (`Subtitle/`) with the virtualenv activated.

**What Step C does:**
- Reads the credential from Windows Credential Manager (tries both key formats automatically)
- Decodes the UTF-16LE blob correctly
- Prints the credential write timestamp so you can confirm it matches the login time
- Writes `COPILOT_GITHUB_TOKEN=<token>` into `.env` — token value is never echoed to the terminal
- Calls the SDK to verify the token and lists all available models with their exact IDs
- Prints the `config.yaml` snippet with the selected model

**Example output:**

```
读取凭证: https://github.com:dli_RSCP.copilot-cli
Token     : [已找到，共 40 字符，不显示]
写入时间  : 2026-07-20 16:27:07 UTC  ← 确认这是刚才 login 的时间
✓ Token 已写入 C:\...\Subtitle\.env

正在验证 token 并查询可用模型...
✓ 认证成功，共 16 个可用模型：

  auto
  claude-sonnet-5
  claude-sonnet-4.6
  claude-sonnet-4.5
  claude-haiku-4.5
  claude-opus-4.8
  gpt-5.5
  gpt-5.4
  gpt-5.3-codex
  gpt-5.4-mini
  gpt-5-mini
  gemini-3.5-flash
  …

将上面的模型 ID 填入 config.yaml：
  translator:
    default_provider: "github_copilot"
    github_copilot:
      enabled: true
      model: "<在上面选一个 ID>"
```

Copy a model ID into `config.yaml`:

```yaml
translator:
  default_provider: "github_copilot"
  github_copilot:
    enabled: true
    model: "claude-sonnet-4.6"   # exact ID from the list above
```

---

> **Security note** — The `gho_` OAuth token carries the scopes `gist,read:org,read:user,repo`.
> `repo` scope grants read/write access to all your repositories. Treat it like a password:
>
> - `.env` is in `.gitignore` — never commit it.
> - The script never prints the token value to the terminal.
> - If a token has been exposed (appeared in terminal output shared with others or pasted into
>   a chat window), **revoke it immediately**:
>   GitHub → Settings → Applications → Authorized OAuth Apps → Copilot CLI → Revoke.
>   Then run the three-step refresh flow above.
> - Tokens do not expire by default; revocation takes effect immediately.

---

### Multiple GitHub accounts

- `copilot login` only needs the **company account** (the one with the Copilot subscription).
- After the Device Flow completes you can switch the browser back to your personal account.
- The token is bound to the company account's authorization at the time of issue; subsequent
  browser session changes have no effect on the stored token.
- The token remains valid until the company admin revokes your seat or you run the
  three-step refresh flow above.

---

## Verification Checklist

Before considering the implementation complete, verify:

- [ ] `<app> copilot login` runs Device Flow, prints URL and code, waits, stores token on success
- [ ] Starting the app with `COPILOT_ENABLED=true` and a valid token registers the Copilot provider
- [ ] Starting the app without `COPILOT_ENABLED` leaves Ollama as the sole provider (no errors)
- [ ] A request routed to the Copilot provider returns a valid response via the SDK
- [ ] Streaming works if the existing Ollama provider supports streaming
- [ ] No existing tests are broken
- [ ] `.env` is in `.gitignore` and `COPILOT_GITHUB_TOKEN` is never committed
- [ ] On Windows: use `scripts/update_copilot_token.py` for all token management
- [ ] Exposed token has been revoked and regenerated if it appeared in any terminal/chat output
