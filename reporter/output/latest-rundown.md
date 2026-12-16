# Bitcoin Bulls Reporter Rundown

**Packet ID:** 20261216-041055-run1
**Generated:** 2026-12-16T04:11:44Z
**Run:** #1
**Cutoff:** 2026-12-14T04:10:55Z

## Source Status

| ✅ mstr_filings | ok | 1002 items |
| ⚠️ etf_filings | empty | 19 items - Checked 19 filings from 5 issuers; no material 8-K/S-1 filings in window |
| ⚠️ miner_filings | empty | 60 items - Checked 60 filings from 6 miners; no 8-K production updates in window |
| ⚠️ sec_press_releases | empty | 25 items - Checked 25 releases, 2 crypto-relevant, 0 in window |
| ❌ cftc | error | 0 items - RSS: HTTP 403: Forbidden; HTML: HTTP 403: Forbidden |
| ⚠️ federal_reserve | empty | 20 items - Checked 20 releases, 0 crypto-relevant, 0 in window |
| ❌ occ | error | 0 items - RSS: HTTP 404: Not Found; HTML: HTTP 404: Not Found |
| ❌ treasury_ofac | error | 0 items - HTTP 404: Not Found |
| ⚠️ bitcoin_core | empty | 30 items - Checked 30 releases; no stable releases in window (rc/pre-releases excluded) |
| ✅ lightning | ok | 90 items |
| ⚠️ bitcoin_optech | empty | 10 items - Checked 10 entries, 0 newsletter issues in window |
| ✅ exchange_incidents | ok | 100 items |
| ✅ mempool_space | ok | 1 items |
| ✅ inbox | ok | 7 items |

## Leads (3 stories)

### 1. Core Lightning security releases: v26.06.11, v26.12 with vulnerability fixes (backport available)

- **Story ID:** `lightning:cln:32c28cf916ab`
- **Happened:** 2026-12-15T16:00:26Z
- **Category:** protocol | Priority: 1
- **GDELT:** 0 hits - GDELT: 0 article(s)

**Why it matters:** Core Lightning nodes should upgrade promptly; fixes affect runes, clnrest, splicing (channel reserve

**Verified:**
- Releases: v26.06.11, v26.12
- Date: 2026-12-15
- Implementation: Core Lightning
- Affected components (per release notes): runes, clnrest, splicing (channel reserve, amount, signature checks, no shutdown while a splice is unconfirmed), dual funding, the funder plugin
- Severity indicators: remote crash possible, potential fund risk, HTLC handling affected, on-chain resolution affected, splice handling affected, watchtower affected

**Uncertain:**
- No CVE IDs assigned yet

**Sources:**
- [Core Lightning v26.06.11](https://github.com/ElementsProject/lightning/releases/tag/v26.06.11) (Core Lightning)
- [Core Lightning v26.12](https://github.com/ElementsProject/lightning/releases/tag/v26.12) (Core Lightning)

**On screen:** Core Lightning security releases: v26.06.11, v26.12

**Fair question:** Given fixes in runes, clnrest, splicing (channel reserve, should node operators upgrade before accepting new channels?

---
### 2. Kraken: Deposits and Withdrawals Delays (investigating)

- **Story ID:** `exchange:kraken-incident:68770ef5d5ca`
- **Happened:** 2026-12-16T03:53:44Z
- **Category:** incident | Priority: 2
- **GDELT:** None hits - unchecked (network error)

**Why it matters:** Kraken incident (may affect all assets (not asset-specific)) may impact BTC trading or custody

**Verified:**
- Exchange: Kraken
- Incident: Deposits and Withdrawals Delays
- Status: investigating
- Impact: minor
- Started: 2026-12-16T03:53:44Z
- Relevance: may affect all assets (not asset-specific)

**Uncertain:**
- Affected assets not specified; BTC may or may not be included
- Full scope of affected users unknown

**Sources:**
- [Kraken Incident](https://stspg.io/ckxgpqnn0l1v) (Kraken)

**On screen:** Kraken: Deposits and Withdrawals Delays (investigating)

**Fair question:** Are Kraken BTC deposits/withdrawals affected, or only other assets?

---
### 3. Kraken: USD Wire Funding - Cross River Bank Account Setup Issues (resolved)

- **Story ID:** `exchange:kraken-incident:6c2597a5fe36`
- **Happened:** 2026-12-14T14:15:03Z
- **Category:** incident | Priority: 2
- **GDELT:** None hits - unchecked (network error)

**Why it matters:** Kraken incident (affects fiat on/off-ramps) may impact BTC trading or custody

**Verified:**
- Exchange: Kraken
- Incident: USD Wire Funding - Cross River Bank Account Setup Issues
- Status: resolved
- Impact: minor
- Started: 2026-12-11T09:52:03Z
- Relevance: affects fiat on/off-ramps
- Resolved: 2026-12-14T14:15:03Z

**Uncertain:**
- Affected assets not specified; BTC may or may not be included
- Full scope of affected users unknown

**Sources:**
- [Kraken Incident](https://stspg.io/5ybzbw89fqwr) (Kraken)

**On screen:** Kraken: USD Wire Funding - Cross River Bank Account Setup  (resolved)

**Fair question:** Should BTC traders wait for Kraken to fully resolve this before transacting?

---

## Stats
- Candidates: 4
- Duplicates filtered: 1
- New leads: 3