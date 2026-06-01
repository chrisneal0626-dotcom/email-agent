# email-agent

A two-script pipeline that scans a Gmail inbox, identifies every unique sender, and uses Claude AI to categorize them as **KEEP**, **JUNK**, or **UNSURE** — so you can bulk-unsubscribe or delete with confidence.

## What it does

1. **`fetch_senders.py`** — connects to Gmail via the Gmail API, pages through your entire mailbox fetching only message headers (not bodies), and builds a ranked list of every sender with their email count and up to 3 sample subject lines.

2. **`categorize_senders.py`** — sends those senders to Claude in batches of 50 and asks it to label each one. Results land in a structured JSON file ready for further automation.

## How it works

```
Gmail API → fetch_senders.py → senders.json
                                    ↓
                        categorize_senders.py (Claude API)
                                    ↓
                            categories.json → report.html
```

Both scripts are resumable: they save a checkpoint file every N items so you can stop and restart without losing work.

## Files

| File | Description |
|---|---|
| `fetch_senders.py` | Fetches all sender metadata from Gmail |
| `categorize_senders.py` | Categorizes senders with Claude AI |
| `senders.json` | Output of fetch step — email, count, sample subjects |
| `categories.json` | Final output — same fields plus `category` label |
| `report.html` | Visual summary of categorization results |

## Setup

### 1. Install dependencies

```bash
pip install anthropic google-api-python-client google-auth-oauthlib python-dotenv
```

### 2. Gmail API credentials

1. Go to the [Google Cloud Console](https://console.cloud.google.com/)
2. Create a project and enable the Gmail API
3. Create OAuth 2.0 credentials (Desktop app)
4. Download as `~/gmail_credentials.json`

### 3. Anthropic API key

Add to `~/.env`:

```
ANTHROPIC_API_KEY=sk-ant-...
```

## Usage

### Step 1 — Fetch senders

```bash
python3 fetch_senders.py
```

- Opens a browser for Gmail OAuth on first run
- Fetches only message headers (fast — no body downloads)
- Saves progress to `~/.email_agent_checkpoint.json` every 500 emails
- Outputs `senders.json`

### Step 2 — Categorize

```bash
python3 categorize_senders.py
```

- Sends senders to Claude (`claude-opus-4-8`) in batches of 50
- Saves progress to `categories_checkpoint.json` after each batch
- Outputs `categories.json` sorted KEEP → UNSURE → JUNK

Both scripts prompt **"Resume from checkpoint, or start fresh?"** on restart, so interrupting mid-run loses nothing.

## Output format

`categories.json` is a JSON array sorted by category then by email count descending:

```json
[
  {
    "email": "auto-confirm@amazon.com",
    "count": 111,
    "sample_subjects": ["Your Amazon.com order", "Order Confirmation"],
    "category": "KEEP"
  },
  ...
]
```

## Categories

| Label | Meaning |
|---|---|
| `KEEP` | Personal, transactional, receipts, alerts, anything potentially important |
| `JUNK` | Newsletters, promotions, marketing, bulk mail |
| `UNSURE` | Ambiguous — review manually before acting |
