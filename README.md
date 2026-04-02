# dispatcharr-guide-builder

A Python CLI tool that connects to your self-hosted [Dispatcharr](https://github.com/Dispatcharr/Dispatcharr) instance and programmatically builds a structured TV guide. It organizes channels into sport-specific groups, with each channel backed by streams from multiple Xtream Codes IPTV providers in priority order for automatic failover.

Every run does a **full rebuild** — managed groups are wiped and recreated from scratch, keeping the guide clean and consistent.

---

## Example Output

```
╭──────────────────────────────────────────────────────────────────────╮
│  Dispatcharr Guide Builder                                           │
│  URL: http://192.168.1.50:8080                                       │
│  Swagger: http://192.168.1.50:8080/api/schema/swagger-ui/            │
│  DRY RUN — no API changes will be made                               │
╰──────────────────────────────────────────────────────────────────────╯

Authenticating (needed to fetch real stream data)...
Authenticated.
Fetching existing Dispatcharr data...
  Found 12 existing groups.
  Found 18432 streams.
  Provider 'Provider A': 6144 streams
  Provider 'Provider B': 7290 streams
  Provider 'Provider C': 4998 streams

[DRY RUN] Would wipe 9 managed group(s).

Building guide...

Group: Sports: NFL

 ╭───────────────────────────────────────────────────────────────────────────────────────╮
 │ Guide Build Summary                                                                   │
 ├──────────────────┬─────┬───────────────┬────────────────────┬────────────────┬───────┤
 │ Channel          │   # │ Group         │ Provider A         │ Provider B     │ Status│
 ├──────────────────┼─────┼───────────────┼────────────────────┼────────────────┼───────┤
 │ ESPN             │ 200 │ Sports: NFL   │ ESPN HD (0.97)     │ ESPN (override)│  OK   │
 │ ESPN2            │ 201 │ Sports: NFL   │ ESPN2 HD (0.91)    │ ESPN 2 (0.88)  │  OK   │
 │ NFL Network      │ 202 │ Sports: NFL   │ NFL Network (0.79) │ –              │  OK   │
 │ NFL RedZone      │ 203 │ Sports: NFL   │ NFL Red Zone (OVR) │ NFL RedZone    │  OK   │
 │ Fox Sports 1     │ 204 │ Sports: NFL   │ Fox Sports 1 (0.95)│ FS1 HD (0.77)  │  OK   │
 │ Apple TV+ Sports │ 205 │ Sports: MLB   │ –                  │ –              │ SKIP  │
 ╰──────────────────┴─────┴───────────────┴────────────────────┴────────────────┴───────╯

42 created  |  1 skipped (no match)  |  0 failed  |  3 low-confidence matches (consider adding overrides)
```

---

## Prerequisites

- Python **3.10 or newer**
- A running Dispatcharr instance (with M3U/Xtream Codes providers imported and streams visible in the UI)
- `pip` for installing dependencies

---

## Installation

```bash
git clone https://github.com/youruser/dispatcharr-guide-builder.git
cd dispatcharr-guide-builder
pip install -r requirements.txt
```

---

## Configuration

### 1. `config.yaml`

Edit `config.yaml` with your Dispatcharr details:

```yaml
dispatcharr:
  url: "http://192.168.1.50:8080"   # your Dispatcharr base URL
  username: "admin"
  password: "yourpassword"

providers:
  - name: "Provider A"   # MUST match the M3U account name exactly (case-sensitive)
    priority: 1
  - name: "Provider B"
    priority: 2
```

**Finding provider names:** In Dispatcharr, go to **Settings → M3U Accounts**. The account name shown there is what you use here. You can also check via Swagger UI at `{url}/api/schema/swagger-ui/` — fetch a page of streams from `/api/m3u/streams/` and look at the provider field on each stream.

**Channel groups** are pre-configured for common sports. Add, remove, or rename channels in the `groups` section. The tool will warn if you have more than `channel_number_block_size - 1` channels in a group (default: 99 max per group).

### 2. `overrides.yaml`

When fuzzy matching fails to find the right stream, add a manual mapping:

```yaml
overrides:
  "NFL RedZone":
    - "NFL Red Zone"   # Provider A's name for this channel
    - "NFL RedZone"    # Provider B's name
    - "NFL Redzone HD" # Provider C's name
```

Keys must exactly match the canonical channel names in `config.yaml`. Values are case-insensitive exact string matches against raw stream names, one per provider in the same priority order.

---

## Running

### Step 1 — Dry run first (recommended)

```bash
python main.py --dry-run
```

This runs the full matching pipeline and prints the proposed guide, but makes **zero API changes**. Use this to validate your config and overrides before committing.

```bash
# Show every stream candidate and its score (useful for debugging)
python main.py --dry-run --verbose

# Test a single group only
python main.py --dry-run --group "Sports: NFL"
```

### Step 2 — Live run

Once the dry-run output looks good:

```bash
python main.py
```

To rebuild only one group (faster for testing):

```bash
python main.py --group "Sports: NFL"
```

### All CLI options

```
--config PATH       Path to config.yaml        (default: ./config.yaml)
--overrides PATH    Path to overrides.yaml      (default: ./overrides.yaml)
--dry-run           Run matching; make no API changes
--verbose           Print every stream match candidate and score
--group NAME        Only rebuild one specific group (exact name)
--help
```

---

## How It Works

The tool follows a 5-step pipeline on every run:

1. **Fetch** — Download all existing groups and streams from Dispatcharr.

2. **Wipe** — Delete all channels in managed groups, then delete the groups themselves. "Managed" means any group whose name starts with `"Sports:"` or equals `"Broadcast Sports"`. Groups with other names are never touched.

   > **Warning:** Any group you manually name starting with `"Sports:"` will be wiped on the next run.

3. **Match** — For each channel in each group, find the best stream from each provider:
   - **Override** (highest priority): if the channel has an entry in `overrides.yaml`, search that provider's streams for an exact case-insensitive name match.
   - **Fuzzy**: normalize both the channel name and stream name (stripping quality tags, region prefixes, etc.), then score with Python's `difflib.SequenceMatcher`. Matches scoring ≥ `match_threshold` (default: 0.75) are accepted.
   - Matches scoring < 0.85 are flagged with a yellow warning — add an override to lock them in.
   - If no provider has a match, the channel is **skipped** (not created).

4. **Build** — Create each group via the API, then create each matched channel with its ordered stream list. Dispatcharr tries `order: 1` first and fails over sequentially.

5. **Summary** — Print a color-coded table: green for override matches, blue for high-confidence fuzzy matches, yellow for low-confidence matches, red for no match.

### Channel numbering

Groups are numbered by their position in `config.yaml`:

```
Group index 0 (Sports: NFL)  → channels 200, 201, 202, ...
Group index 1 (Sports: NBA)  → channels 300, 301, 302, ...
Group index 2 (Sports: MLB)  → channels 400, 401, 402, ...
```

Numbers are stable across runs — the same channel always gets the same number.

---

## Troubleshooting

**"Provider 'X' matches zero streams"**
The provider name in `config.yaml` doesn't match any stream's account field. Check the exact account name in Dispatcharr's M3U settings (case-sensitive).

**Wrong stream is being matched**
Run `--dry-run --verbose` to see all candidate scores. Add an override in `overrides.yaml` for that channel.

**Channel shows yellow warning**
The fuzzy score is between your `match_threshold` and 0.85. The match may be correct, but it's worth verifying. If correct, add an override to lock it in and silence the warning.

**"Connection refused" at startup**
Dispatcharr isn't reachable at the configured URL. Verify the URL, port, and that Dispatcharr is running.

**"No token in login response"**
Your Dispatcharr version may return the token under a different key. Check the response from `POST /api/accounts/login/` via Swagger UI.

**stream_provider_field**
If streams all show as "unknown provider", the field name on stream objects differs from the default `"provider"`. Set `stream_provider_field: "account_name"` (or whatever key your Dispatcharr version uses) in `config.yaml`. Check Swagger UI at `{url}/api/schema/swagger-ui/` → `GET /api/m3u/streams/` to see the actual field names.

---

## Exit Codes

| Code | Meaning |
|------|---------|
| 0    | Success (all channels created) |
| 1    | One or more channels failed to create (API error) |
| 2    | Aborted (critical failure: group delete failed, unhandled API error) |
| 130  | Interrupted by user (Ctrl+C) |
