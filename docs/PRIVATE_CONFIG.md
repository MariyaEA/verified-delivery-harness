# Private configuration for the Friday run

Everything below goes in `week2-final/.env`, which git ignores (`git check-ignore -v .env` must print a match). Enter the values yourself. Never paste them into a chat, a command line, a commit, or a file other than `.env`. Check presence without printing values:

```sh
umask 077; touch .env; chmod 600 .env
grep -oE '^[A-Z_]+=' .env | sort          # names only
```

## 1. Fresh, isolated attempt

```
HARNESS_PROFILE=generic
HARNESS_ATTEMPT=larkspur-final-1        # a name never used before
ENABLE_ORDER_PROCESSING=true
```

The attempt's state lives in `data/attempts/<HARNESS_ATTEMPT>/`. It must not exist before the first start (the README's start command checks this). Do not copy any database, ledger, World credentials or discovery data from earlier attempts. Do not set `HALDEN_ATTEMPT`.

## 2. Relay (Sim Hours)

```
SIMHOURS_REGISTRATION_SECRET=
SIMHOURS_RELAY_URL=
SIMHOURS_RELAY_KEY=
```

Only one listener may run for a registration. Stop every other listener first.

## 3. Models

Gemini stays primary when its key is set; OpenRouter is the builder fallback, the independent examiner, and the runtime fallback.

```
GEMINI_API_KEY=
GEMINI_MODEL=
GEMINI_FALLBACK_MODEL=
OPENROUTER_API_KEY=
OPENROUTER_BASE_URL=https://openrouter.ai/api/v1
OPENROUTER_MODEL=anthropic/claude-sonnet-5.5
OPENROUTER_EXAMINER_MODEL=openai/gpt-6-luna
OPENROUTER_RUNTIME_MODEL=anthropic/claude-haiku-5.5
OPENROUTER_MODEL_OPTIONS={"anthropic/claude-sonnet-5.5":{"max_tokens":32000}}
HARNESS_MODEL_PRICES={"anthropic/claude-sonnet-5.5":{"input_per_mtok":2.0,"output_per_mtok":10.0},"openai/gpt-6-luna":{"input_per_mtok":0.2,"output_per_mtok":1.0},"anthropic/claude-haiku-5.5":{"input_per_mtok":0.1,"output_per_mtok":0.5}}
HARNESS_MODEL_MAX_USD=1.0
HARNESS_EXAMINER_CROSSCHECK=advisory
```

- The model IDs are proposals from OpenRouter's public catalog (2026-12-19). They are confirmed only after the paid smoke check passes.
- `HARNESS_MODEL_PRICES` makes the spend guard estimate each call from configured prices and an approximate token count instead of the flat `HARNESS_MODEL_RESERVE_USD` ($0.10). Use the worst-case per-endpoint prices that the free check prints.
- `HARNESS_MODEL_MAX_USD` limits admission using estimated reservations and settled costs for this attempt (SQLite-backed, survives restarts). Billed costs may exceed estimates, so use a provider-side limit too. With a $3 weekly key, leave room for the smoke check and an optional live rehearsal.
- To make OpenRouter primary instead of Gemini: `HARNESS_STAGE_ROUTES={"analysis":"openrouter:anthropic/claude-sonnet-5.5,gemini:<model>","planning":"openrouter:anthropic/claude-sonnet-5.5"}`. Planning has no flash-lite fallback: in attempt two it returned a 125-token plan after Sonnet was truncated; a truncated Sonnet answer is now retried on Sonnet.
- Output and time: Sonnet 5.5 allows 128K output tokens (Anthropic docs); 32,000 leaves room for a plan (attempt two used 11-12K). At about 160 output tokens per second a full 32K answer needs ~200 s, so use `HARNESS_MODEL_TIMEOUT=240` and `HARNESS_REPAIR_TIMEOUT_S=420`. Each Sonnet call reserves about $0.36 under the cap (≈18K input at $2/M plus 32K output at $10/M).
- Runtime extraction tries Gemini, then `OPENROUTER_RUNTIME_MODEL` (never the builder model). Override with `HARNESS_RUNTIME_ROUTE`.
- Never set `GEMINI_BASE_URL` or `HARNESS_ALLOW_LOOPBACK_WORLD` for a real run.

## 4. Harness-owned GitHub publishing

### Preferred: a GitHub App on a dedicated organization

One-time setup, with your existing account and no second user:
1. Create a free organization (Your organizations → New organization), for example `mariyaea-factory`.
2. Settings → Developer settings → GitHub Apps → New GitHub App. Name it (the slug becomes the bot `<slug>[bot]`). Uncheck Webhook → Active. Repository permissions: Administration read/write, Contents read/write, Issues read/write, Metadata read-only; nothing else. Installable: only on this account.
3. Note the App ID. Generate a private key; move the `.pem` outside every repository (for example `~/.config/vdh/harness-app.pem`) and `chmod 600` it.
4. Install App → the organization → **All repositories** (the harness creates new ones). The installation ID is the number at the end of the installation's settings URL.

```
HARNESS_FORGE=github
HARNESS_GH_OWNER=mariyaea-factory
HARNESS_GH_APP_ID=
HARNESS_GH_APP_INSTALLATION_ID=
HARNESS_GH_APP_PRIVATE_KEY_PATH=/Users/<you>/.config/vdh/harness-app.pem
HARNESS_REPO_VISIBILITY=public
HARNESS_GIT_NAME=<slug>[bot]
HARNESS_GIT_EMAIL=<bot id>+<slug>[bot]@users.noreply.github.com
```

- The harness mints installation tokens limited to those four permissions and renews them 10 minutes before their one-hour expiry; tokens live in memory only and are added to the pre-commit secret scan.
- Before creating anything it verifies that the installation belongs to the owner organization and covers all repositories, and that `HARNESS_GIT_NAME`/`HARNESS_GIT_EMAIL` are the App's bot identity (it refuses otherwise and prints the expected values). `smoke_providers.py --github` prints them too.
- Repositories are created in the organization (`POST /orgs/{org}/repos`); a personal account is refused in App mode.
- Live check (creates one private `vdh-publish-check-*` repository, an issue and a commit, and confirms all three are attributed to the bot): `uv run python scripts/github_live_check.py --i-authorize-github-writes [--delete]`.

### Alternative: a personal access token

```
HARNESS_FORGE=github
HARNESS_GH_OWNER=<the harness account or an org it can create repositories in>
HARNESS_GH_TOKEN=
HARNESS_REPO_VISIBILITY=public
HARNESS_GIT_NAME=Verified Delivery Harness
HARNESS_GIT_EMAIL=<an address for that account, or harness@verified-delivery.invalid>
```

- Leave `HARNESS_GH_APP_ID` empty. Use a token for a dedicated harness account (or bot), not your personal login. Fine-grained permissions on the owner: Administration read/write (create repositories), Contents read/write, Issues read/write, Metadata read. Classic: `public_repo` (or `repo` for private repositories).
- `git clone` and `git push` use only `HARNESS_GH_TOKEN`. Your personal git configuration and credential helpers are ignored (tested). `gh` receives it as `GH_TOKEN`.
- `HARNESS_REQUIRE_HEARTBEAT=1` (the default) must stay on.

## 5. Checks, in order

```sh
uv run python scripts/smoke_providers.py --gemini --fallback --openrouter --github   # free
uv run python scripts/smoke_providers.py --openrouter --spend                         # paid, ≤ $0.02, after authorization
```

The optional real-model rehearsal (mock World, real OpenRouter, capped):

```sh
uv run python scripts/rehearse_generic.py --model-provider openrouter-live --i-authorize-spend --max-usd 0.50 --out /tmp/vdh-live
```

It runs in a temporary directory with its own attempt name. It never touches `data/attempts/<HARNESS_ATTEMPT>`.
