# 7DSGC Stalkbot

A Discord alert bot modeled after [Hypex-stalkbot](https://github.com/DvTMs/Hypex-stalkbot) that monitors **both** official *The Seven Deadly Sins: Grand Cross* Netmarble forums:

- **Global / EN Forum** — [`[EN] News`](https://forum.netmarble.com/7ds_en/list/1/1) & English-only [`Dev Notes`](https://forum.netmarble.com/7ds_en/list/214/1)
- **Japan / JP Forum** — [`7taizai.netmarble.jp/notice/`](https://7taizai.netmarble.jp/notice/) *(pages 1 & 2, **automatically translated from Japanese to English**)*

Supports **two deployment modes**:
1. **Free 24/7 GitHub Actions + Discord Webhook** *(Recommended — zero PC/server required, checks every ~15 minutes)*
2. **Always-On Discord Bot** *(configurable polling + `/7dsgc` slash commands on your PC, Docker, or cloud host)*

---

## Features

- **EN + JP Official Forums (Zero API Keys)**: Uses Netmarble's direct public JSON endpoints for both EN (`forum.netmarble.com`) and JP (`7taizai.netmarble.jp/notice/api/list.aspx`) — no brittle X/Twitter mirrors or scraping proxies needed.
- **Automatic Japanese → English Translation**: Every new JP forum notice (title **and** body preview) is automatically translated to English via a free keyless 4-tier failover chain (`clients5` `dict-chrome-ex` → `translate.googleapis.com` `client=at` → `clients5` `single` → MyMemory), with optional **DeepL** support (`DEEPL_API_KEY`). If every backend is temporarily unavailable, the alert still delivers with the original Japanese text instead of dropping news.
- **Original JP Title Preserved**: Translated JP embeds display English as the main title and body while keeping an `Original Title (JP)` field so you can double-check exact Japanese hero/event names.
- **Real Role & `@everyone` Pings**: Sends explicit `allowed_mentions` (`roles: [ROLE_ID]`, `users: [...]`, or `parse: ["everyone"]`) while neutralizing accidental `@everyone`/`@here` text inside scraped bodies.
- **Crash-Safe, Out-of-Order-Safe Deduplication**: Netmarble publishes older draft IDs out of order on both EN and JP, so deduplication tracks exact per-source `seen_ids` sets atomically in `data/state.json` (plus a 7-day age cutoff so ancient pinned posts never resurface).
- **Clean Previews & Distinct Colors**:
  - **EN News** — Gold (`#F1C40F`)
  - **EN Dev Notes** — Purple (`#9B59B6`, automatically excludes `[FR]`, `[TH]`, and non-Latin duplicate posts)
  - **JP Forum (Translated)** — Crimson (`#E60023`)
  - Repetitive Netmarble boilerplate greetings are stripped so Discord embeds lead straight with patch notes, banners, coupons, and Dev Notes.

---

## Quickest Setup: Free 24/7 via GitHub Actions + Discord Webhook

This repo includes [`.github/workflows/7dsgc-alerts.yml`](.github/workflows/7dsgc-alerts.yml) (`7DSGC Forum Alerts`), which runs [`webhook_runner.py`](webhook_runner.py) every ~15 minutes at zero hosting and zero API cost.

### Step 1: Create a Discord Webhook
1. Right-click your Discord alert channel (e.g., `#7dsgc-news`) → **Edit Channel**.
2. Go to **Integrations → Webhooks → New Webhook**.
3. Name it `7DSGC Alerts` (optional) and click **Copy Webhook URL**. Keep it secret!

### Step 2: Add GitHub Secret (and Ping Role)
1. Open **[Repository Actions Secrets](https://github.com/DvTMs/7dsgc-newsbot/settings/secrets/actions)** and add:
   - `DISCORD_WEBHOOK_URL`: *(the Webhook URL from Step 1)*
   - *(Optional)* `DEEPL_API_KEY`: if you prefer DeepL over the free keyless Google endpoints (keys ending in `:fx` automatically route to `api-free.deepl.com`).
2. Open **[Repository Actions Variables](https://github.com/DvTMs/7dsgc-newsbot/settings/variables/actions)** and add:
   - `PING_TARGET`: *(your Discord Role ID, e.g. from a `7DSGC-ping` role — accepts numeric Role ID, `<@&ROLE_ID>`, `<@USER_ID>`, `@everyone`, `@here`, or `none`)*

### Step 3: Test Immediately
1. Open the **[Actions tab](https://github.com/DvTMs/7dsgc-newsbot/actions)** → **7DSGC Forum Alerts**.
2. Click **Run workflow**:
   - **Action to run**: `send_latest_post` (sends the newest EN **and** auto-translated JP post right now without touching state) or `send_test_alert`.
   - **Which forum(s) to check**: `all`, `en`, or `jp`.
   - Leave **Enable ping** checked (or uncheck to test quietly).
3. On its first scheduled `check_new_posts` run, the bot silently seeds existing EN/JP post IDs so you only get pinged for **brand-new** posts going forward.

### Optional GitHub Repository Variables

| Variable | Default | Description |
| --- | --- | --- |
| `PING_TARGET` | `none` | Role ID, `<@&ROLE_ID>`, `<@USER_ID>`, `@everyone`, `@here`, or `none`. |
| `ENABLE_EN_NEWS` | `true` | Monitor official `[EN] News` (`menuSeq=1`). |
| `ENABLE_EN_DEV_NOTES` | `true` | Monitor English-only `Dev Notes` (`menuSeq=214`). |
| `ENABLE_JP_FORUM` | `true` | Monitor official JP notices (`7taizai.netmarble.jp/notice/`). |
| `JP_CATEGORIES` | *(empty = all)* | Comma-separated JP category codes: `1`=News, `2`=Event, `3`=Update, `4`=Maintenance, `5`=Dev Notes/Misc, `6`=Bug/Known Issues, `7`=Shop. |
| `EXCLUDE_COMMUNITY_EVENTS` | `false` | Set `true` to skip screenshot/voting/repost giveaway notices. |
| `AUTO_TRANSLATE` | `true` | Automatically translate JP forum posts to English. |
| `TRANSLATE_PROVIDER` | `auto` | `auto` (DeepL if key set, else free keyless), `google`, `deepl`, or `none`. |
| `MAX_POSTS_PER_POLL` | `5` | Maximum alerts delivered per poll cycle. |
| `MAX_POST_AGE_HOURS` | `168` | Ignore unseen posts older than this many hours (`0` disables). |
| `WEBHOOK_USERNAME` | `7DSGC Alerts` | Display name for webhook messages. |
| `WEBHOOK_AVATAR_URL` | `none` | Optional avatar image URL for webhook messages. |
| `LOG_LEVEL` | `INFO` | Logging verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

> [!NOTE]
> GitHub automatically pauses scheduled workflows in public repositories after **60 days without commits**. If alerts stop after 2 months, open **Actions → 7DSGC Forum Alerts** and click **Enable workflow**.

---

## Alternative Setup: Always-On Discord Bot (`bot.py`)

If you want faster polling (default 5 minutes) and `/7dsgc` slash commands in Discord:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Set DISCORD_TOKEN (and optionally DISCORD_CHANNEL_ID, DISCORD_GUILD_ID, PING_TARGET)
python bot.py

# Or with Docker Compose
docker compose up -d --build
```

### Slash Commands (`/7dsgc`)

| Command | Description |
| --- | --- |
| `/7dsgc status` | Show tracker state, active sources, translation config, and seen-ID counts. |
| `/7dsgc channel <target>` | Set the alert channel and verify bot permissions. |
| `/7dsgc ping [role] [target]` | Set or disable the role/user/`@everyone` ping target. |
| `/7dsgc sources [en_news] [en_dev_notes] [jp_forum]` | Toggle EN News, EN Dev Notes, or JP Forum on/off. |
| `/7dsgc translate <enabled>` | Toggle automatic JP → EN translation. |
| `/7dsgc pause` / `/7dsgc resume` | Pause or resume automatic polling. |
| `/7dsgc check` | Run an immediate poll cycle. |
| `/7dsgc test [ping]` | Send a sample alert (`ping` defaults to `False`). |

---

## Local Testing & CLI Dry-Run

You can test live fetching and live JP → EN translation **without posting to Discord**:

```bash
.venv/bin/python webhook_runner.py --latest --source all --no-ping --dry-run
.venv/bin/pytest -v
.venv/bin/ruff check .
```

## Troubleshooting

- **Role mention or `@everyone` shows without a notification sound**:
  - In Discord **Server Settings → Notification Settings**, ensure **Suppress All Role `@mentions`** / **Suppress `@everyone` and `@here`** are **OFF**.
  - Make sure `PING_TARGET` is a numeric Role ID (or `<@&ROLE_ID>`), not the role name.
- **JP post shows `Auto-translation unavailable`**:
  - All free keyless translation backends temporarily rate-limited or errored; the alert was still delivered in Japanese so you don't miss news. Add an optional free-tier `DEEPL_API_KEY` secret for maximum translation reliability.
- **Want only patch notes, banners, and Dev Notes (no giveaway contests)?**
  - Set `EXCLUDE_COMMUNITY_EVENTS=true` and optionally `JP_CATEGORIES=1,3,4,5,6`.
