# Bitcoin Bulls Off-Air Reporter

A news discovery system that finds material Bitcoin stories from primary sources that the current GDELT-based system misses. The reporter hands the existing producer a factual packet; the producer picks 1-3 stories for air.

**The reporter is NOT the host or the editor. It NEVER writes host lines and NEVER puts anything on air.**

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
| SEC ETF issuer filings | ❌ | ✅ EDGAR API |
| SEC press releases | Headline only | ✅ Full RSS |
| CFTC releases | Limited | ✅ RSS feed |
| Fed releases | Limited | ✅ RSS feed |
| Bitcoin Core releases | ❌ | ✅ GitHub API |
| Lightning releases | ❌ | ✅ GitHub API |
| BIP changes | ❌ | ✅ GitHub API |
| Exchange incidents | ❌ | ✅ Status APIs |
| Difficulty changes | mempool.space | ✅ mempool.space |

## X/Twitter Note

X/Twitter access is not included because free API access is not available from this VM. If Twitter API credentials become available, a fetcher could be added for first-party announcements and tips only (never anonymous rumors).

## Hard Constraints

This reporter:
- Does NOT change the live stream
- Does NOT restart services or deploy
- Does NOT replace or rewire the current editorial system
- Does NOT add paid feeds or APIs
- Does NOT touch broadcast or stream credentials/secrets
- Lives in its own module/directory
- Outputs to its own location for producer review
