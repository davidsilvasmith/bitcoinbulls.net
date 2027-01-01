# Bitcoin Bulls Off-Air Reporter

A news discovery system that finds material Bitcoin stories from primary sources that the current GDELT-based system misses. The reporter hands the existing producer a factual packet; the producer picks 1-3 stories for air.

**The reporter is NOT the host or the editor. It NEVER writes host lines and NEVER puts anything on air.**

## Investigation: Why the Existing Feed Returned Little

The existing Bitcoin Bulls editorial system uses GDELT Web News NGrams for news discovery. Analysis of `radio-transcripts/transcript.json` reveals:

### Evidence from Transcript Analysis

1. **Sparse GDELT coverage**: Only 3 unique GDELT ngram entries in the entire transcript:
   - `gdelt:weblegacy-ngram:20261203154600:43`
   - `gdelt:weblegacy-ngram:20261204130100:171`  
   - `gdelt:weblegacy-ngram:20261204230100:328`

2. **News drought**: Last news turn was **December 8, 2026** (source: `news.14.headline`). Zero news-related turns in the 8 days since.

3. **Limited source types**: Only 13 unique news source IDs total, dominated by:
   - `news.N.headline` / `news.N.detail` patterns
   - A single SEC press release URL
   - Three GDELT ngram references

### Root Causes

The existing system (documented in `radio-transcripts/index.md` line 10) relies on **GDELT Web News NGrams dataset** which:
- Tracks mainstream news mention frequencies, not primary sources
- Returns few Bitcoin-specific results (ngrams must trend to appear)
- Cannot access direct regulatory filings, GitHub releases, or status pages
- Provides headline-only coverage without verified facts

The external producer system (referenced as `producer:omarchy-*` in source IDs) is not in this repository, so the actual code path cannot be traced here. However, the transcript data structure shows:
- Market data (`market.*`, `network.*`) flows continuously
- News items (`news.*`) are sparse and stopped appearing Dec 8
- GDELT discovery (`gdelt:*`) had only 3 successful discoveries in 10+ days

### What This Reporter Adds

This reporter fetches directly from primary sources that GDELT doesn't index, providing:
- Verified facts extracted from actual filings and release notes
- Publication timestamps from the source, not discovery time
- Deterministic story IDs for deduplication across runs

## What It Does

Discovers genuinely new Bitcoin stories from primary sources:

- **SEC EDGAR**: Filings from spot Bitcoin ETF issuers (IBIT, FBTC, GBTC, etc.), MicroStrategy, and public miners
- **Regulator Press Releases**: SEC, CFTC, Federal Reserve
- **Protocol Releases**: Bitcoin Core, Lightning implementations (LND, Core Lightning, Eclair, LDK)
- **Bitcoin Governance**: BIP repository commits
- **Exchange Status**: Coinbase, Kraken incident reports
- **Network Metrics**: Significant difficulty adjustments from mempool.space

Each lead includes:
- Deterministic `story_id` (from the underlying event, not the headline)
- `happened_at_utc` and `checked_at_utc`
- `what_changed` (one sentence)
- `why_it_matters` (for Bitcoin viewers)
- `verified` facts (with numbers, units, time windows)
- `uncertain` items
- `sources` (direct links to primary sources with timestamps)
- `on_screen` (one useful visual)
- `fair_question` (a question hosts could disagree about)

## Output Location

The producer reads packets from:

```
reporter/output/latest-packet.json    # Structured JSON packet
reporter/output/latest-rundown.md     # Human-readable rundown
reporter/output/ledger.json           # Deduplication ledger
```

Historical packets are preserved as:
```
reporter/output/packet-YYYYMMDD-HHMMSS-runN.json
reporter/output/rundown-YYYYMMDD-HHMMSS-runN.md
```

## Inbox Import (External Packets)

The reporter supports importing externally produced packets (e.g., X-sourced leads gathered
off-VM, since this VM has no X access) via `reporter/inbox/`.

### How It Works

1. Place JSON packet files matching the schema in `reporter/inbox/`
2. On the next run, the reporter:
   - Validates each inbox packet
   - Seeds the deduplication ledger with canonical event keys
   - Cross-source deduplication prevents duplicate coverage
     (e.g., an X-sourced MSTR 8-K dedupes against an EDGAR-sourced one)

### Canonical Event Keys

For cross-source deduplication, leads are mapped to canonical event keys:

| Event Type | Canonical Key Format | Example |
|------------|---------------------|---------|
| MSTR 8-K filings | `mstr-8k:YYYY-MM-DD` | `mstr-8k:2026-12-14` |
| ETF flows | `etf-flows:YYYY-MM-DD` | `etf-flows:2026-12-14` |
| Metaplanet transfers | `metaplanet-transfers:YYYY-MM-DD` | `metaplanet-transfers:2026-12-15` |
| Trump Media transfers | `trump-media-transfers:YYYY-MM-DD` | `trump-media-transfers:2026-12-15` |
| Ledger security reports | `ledger-security:YYYY-MM-DD` | `ledger-security:2026-12-15` |
| BIP assignments | `bip-NNN:assigned` | `bip-363:assigned` |
| CLN releases | `cln-release:VERSION` | `cln-release:26.12` |
| Bitcoin Core releases | `btc-core-release:VERSION` | `btc-core-release:28.0` |
| Exchange incidents | `EXCHANGE-incident:YYYY-MM-DD` | `coinbase-incident:2026-12-15` |

### CLI Options

```bash
# Seed from inbox only (no fetch)
python3 reporter/reporter.py --seed-only

# Run without inbox seeding
python3 reporter/reporter.py --no-inbox

# Show canonical keys in ledger
python3 reporter/reporter.py --show-canonical-keys
```

### Example Inbox Packet

```json
{
  "packet_id": "external-x-2026-12-16",
  "generated_at_utc": "2026-12-16T03:55:11Z",
  "leads": [
    {
      "story_id": "x:mstr-8k-20261214",
      "happened_at_utc": "2026-12-14T13:00:18Z",
      "what_changed": "Strategy bought 500 BTC for $23.8M...",
      "why_it_matters": "...",
      "verified": ["..."],
      "uncertain": ["..."],
      "sources": [{"url": "...", "type": "primary_filing"}]
    }
  ]
}
```

## Running Manually

```bash
# Run once
python3 reporter/reporter.py

# Verify links in latest packet
python3 reporter/reporter.py --verify-links

# Test with simulated source failure
python3 reporter/reporter.py --simulate-failure sec_edgar
```

## Running Tests

```bash
python3 reporter/tests/test_reporter.py
```

Tests verify:
- Story ID determinism
- Ledger operations
- Deduplication (rerun doesn't repeat stories)
- Graceful handling of source failures
- JSON schema validation
- Output file creation
- Link verification

## Enabling the 2-Hour Schedule

The schedule is DISABLED by default. Choose one method:

### Option 1: Cron

```bash
# 1. Copy and edit the cron file
sudo cp reporter/schedule/reporter.cron.disabled /etc/cron.d/bitcoin-bulls-reporter
sudo sed -i 's|/path/to/reporter|/actual/path/to/reporter|g' /etc/cron.d/bitcoin-bulls-reporter

# 2. Remove .disabled suffix
sudo mv /etc/cron.d/bitcoin-bulls-reporter{.disabled,}
```

### Option 2: Systemd Timer

```bash
# 1. Copy both files
sudo cp reporter/schedule/bitcoin-bulls-reporter.service.disabled /etc/systemd/system/bitcoin-bulls-reporter.service
sudo cp reporter/schedule/bitcoin-bulls-reporter.timer.disabled /etc/systemd/system/bitcoin-bulls-reporter.timer

# 2. Edit paths in .service file
sudo nano /etc/systemd/system/bitcoin-bulls-reporter.service

# 3. Enable and start
sudo systemctl daemon-reload
sudo systemctl enable bitcoin-bulls-reporter.timer
sudo systemctl start bitcoin-bulls-reporter.timer
```

### Option 3: GitHub Actions

```bash
# 1. Rename workflow file
mv .github/workflows/reporter.yml.disabled .github/workflows/reporter.yml

# 2. Uncomment the schedule trigger in the file

# 3. Push to repository
git add .github/workflows/reporter.yml
git commit -m "Enable reporter schedule"
git push
```

## Schema

See `reporter/schema.json` for the full JSON Schema definition of packet structure.

## Source Coverage vs. Existing System

The existing system uses GDELT Web News NGrams for news discovery, which returns very few relevant Bitcoin-specific results. This reporter adds:

| Source Type | Existing System | This Reporter |
|-------------|-----------------|---------------|
| General crypto headlines | GDELT (limited) | ❌ Not targeted |
| SEC ETF issuer filings (IBIT, FBTC, GBTC, etc.) | ❌ | ✅ EDGAR submissions API |
| SEC press releases (crypto-relevant only) | Headline only | ✅ RSS + relevance filter |
| CFTC releases | Limited | ✅ RSS/HTML scrape |
| Fed releases (crypto/FOMC only) | Limited | ✅ RSS + relevance filter |
| OCC releases | ❌ | ✅ RSS/HTML |
| Treasury/OFAC SDN updates | ❌ | ✅ RSS |
| Bitcoin Core releases | ❌ | ✅ GitHub API |
| Lightning releases (LND, CLN, Eclair, LDK) | ❌ | ✅ GitHub API |
| Bitcoin Optech newsletter | ❌ | ✅ RSS |
| Exchange incidents | ❌ | ✅ Statuspage APIs |

### GDELT Comparison

Each lead includes a `gdelt_would_have_caught` field indicating whether GDELT ngrams would have discovered this story. GDELT doesn't index:
- Direct government press releases (sec.gov, federalreserve.gov, etc.)
- GitHub releases
- Status pages
- Technical newsletters

## Missing Permission Blocker

**X/Twitter**: Free API access is not available from this VM. The reporter functions without it, covering all other sources. If Twitter API credentials become available, a fetcher could be added for first-party announcements only (never anonymous rumors presented as facts).

## Hard Constraints

This reporter:
- Does NOT change the live stream
- Does NOT restart services or deploy
- Does NOT replace or rewire the current editorial system
- Does NOT add paid feeds or APIs
- Does NOT touch broadcast or stream credentials/secrets
- Lives in its own module/directory
- Outputs to its own location for producer review
