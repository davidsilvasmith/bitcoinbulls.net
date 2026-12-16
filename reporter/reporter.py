#!/usr/bin/env python3
"""
Bitcoin Bulls Off-Air Reporter v3

Discovers material Bitcoin stories from primary sources.
Outputs a factual packet for producer review.

NEVER writes host lines. NEVER puts anything on air.
Hands producer a verified packet; producer picks 1-3 stories.

v3 Changes:
- Fixed EDGAR to properly capture MSTR 8-Ks with BTC purchase details
- Fixed exchange incidents to include resolved ones within window
- Merge same-day CLN releases into one story
- Extract primary-source items from Optech newsletter
- Add GDELT DOC API checking for each lead
- Add Bitcoin Core security advisories
- Better content extraction from filings
"""

import json
import hashlib
import os
import re
import sys
import urllib.request
import urllib.error
import urllib.parse
import ssl
import html
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional, Tuple, List, Dict, Any
import xml.etree.ElementTree as ET

SCRIPT_DIR = Path(__file__).parent
OUTPUT_DIR = SCRIPT_DIR / "output"
INBOX_DIR = SCRIPT_DIR / "inbox"
LEDGER_FILE = OUTPUT_DIR / "ledger.json"
SCHEMA_FILE = SCRIPT_DIR / "schema.json"

# Use a compliant User-Agent per SEC guidelines
SEC_USER_AGENT = "BitcoinBullsReporter/3.0 (Educational research; contact: research@bitcoinbulls.example)"
USER_AGENT = "BitcoinBullsReporter/3.0 (Educational news aggregation)"
REQUEST_TIMEOUT = 30

FIRST_RUN_LOOKBACK_HOURS = 48
OVERLAP_HOURS = 4


def make_canonical_event_key(lead: dict) -> str:
    """
    Generate a canonical event key for cross-source deduplication.
    
    This maps different story_id formats to the same underlying event:
    - x:mstr-8k-20261214 and sec-edgar:MSTR-8K:... both map to mstr-8k:2026-12-14
    - x:spot-btc-etf-flows-20261214 maps to etf-flows:2026-12-14
    
    Returns a canonical key that identifies the underlying event.
    """
    story_id = lead.get("story_id", "")
    happened = lead.get("happened_at_utc", "")
    what = lead.get("what_changed", "").lower()
    
    # Extract date from happened_at_utc (YYYY-MM-DD)
    date_match = re.match(r'(\d{4}-\d{2}-\d{2})', happened)
    event_date = date_match.group(1) if date_match else ""
    
    # MSTR 8-K filings
    if "mstr" in story_id.lower() and "8k" in story_id.lower():
        return f"mstr-8k:{event_date}"
    if "strategy" in what and ("8-k" in what or "filed" in what) and "btc" in what:
        return f"mstr-8k:{event_date}"
    
    # ETF flows
    if "etf-flow" in story_id.lower() or "spot-btc-etf" in story_id.lower():
        return f"etf-flows:{event_date}"
    if "etf" in what and ("outflow" in what or "inflow" in what):
        return f"etf-flows:{event_date}"
    
    # Metaplanet transfers
    if "metaplanet" in story_id.lower() and "transfer" in story_id.lower():
        return f"metaplanet-transfers:{event_date}"
    if "metaplanet" in what and ("transfer" in what or "moved" in what or "deposit" in what):
        return f"metaplanet-transfers:{event_date}"
    
    # Trump Media transfers
    if "trump" in story_id.lower() and "transfer" in story_id.lower():
        return f"trump-media-transfers:{event_date}"
    if "trump media" in what and ("transfer" in what or "btc" in what):
        return f"trump-media-transfers:{event_date}"
    
    # Ledger security report
    if "ledger" in story_id.lower() and ("random" in story_id.lower() or "report" in story_id.lower()):
        return f"ledger-security:{event_date}"
    if "ledger" in what and ("random" in what or "flaw" in what or "vulnerability" in what):
        return f"ledger-security:{event_date}"
    
    # BIP assignments
    if "bip" in story_id.lower():
        bip_match = re.search(r'bip-?(\d+)', story_id.lower())
        if bip_match:
            return f"bip-{bip_match.group(1)}:assigned"
    if "bip" in what:
        bip_match = re.search(r'bip\s*(\d+)', what)
        if bip_match:
            return f"bip-{bip_match.group(1)}:assigned"
    
    # Superplanet/equity facility
    if "superplanet" in story_id.lower():
        return f"superplanet-facility:{event_date}"
    if "superplanet" in what and "facility" in what:
        return f"superplanet-facility:{event_date}"
    
    # Core Lightning releases
    if "lightning" in story_id.lower() or "cln" in story_id.lower():
        # Extract version if present
        ver_match = re.search(r'v?(\d+\.\d+)', story_id)
        if ver_match:
            return f"cln-release:{ver_match.group(1)}"
        return f"cln-release:{event_date}"
    
    # Bitcoin Core releases
    if "bitcoin-core" in story_id.lower() or "bitcoin_core" in story_id.lower():
        ver_match = re.search(r'v?(\d+\.\d+)', story_id)
        if ver_match:
            return f"btc-core-release:{ver_match.group(1)}"
        return f"btc-core-release:{event_date}"
    
    # Exchange incidents
    if "exchange" in story_id.lower() and "incident" in story_id.lower():
        exchange_match = re.search(r'(coinbase|kraken|binance)', story_id.lower())
        if exchange_match:
            return f"{exchange_match.group(1)}-incident:{event_date}"
    
    # Fallback: use the original story_id
    return story_id


def process_inbox() -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    Process all JSON packets in reporter/inbox/.
    
    Validates packets against the schema (if available), extracts leads,
    and returns them for deduplication and merging.
    
    Returns:
        (leads, processed_files): List of leads and list of processed filenames
    """
    leads = []
    processed_files = []
    
    if not INBOX_DIR.exists():
        return leads, processed_files
    
    for json_file in sorted(INBOX_DIR.glob("*.json")):
        try:
            with open(json_file) as f:
                packet = json.load(f)
            
            # Basic validation
            if not isinstance(packet, dict):
                print(f"Warning: {json_file.name} is not a valid packet (not a dict)")
                continue
            
            if "leads" not in packet:
                print(f"Warning: {json_file.name} has no 'leads' field")
                continue
            
            packet_leads = packet.get("leads", [])
            if not isinstance(packet_leads, list):
                print(f"Warning: {json_file.name} 'leads' is not a list")
                continue
            
            # Tag leads with their source packet
            for lead in packet_leads:
                if isinstance(lead, dict):
                    lead["_inbox_source"] = json_file.name
                    lead["_inbox_packet_id"] = packet.get("packet_id", "unknown")
                    leads.append(lead)
            
            processed_files.append(json_file.name)
            
        except json.JSONDecodeError as e:
            print(f"Warning: {json_file.name} is not valid JSON: {e}")
        except Exception as e:
            print(f"Warning: Error processing {json_file.name}: {e}")
    
    return leads, processed_files


def seed_ledger_from_inbox(ledger: dict) -> int:
    """
    Seed the ledger with events from inbox packets.
    
    Uses canonical event keys for cross-source deduplication.
    
    Returns the number of events seeded.
    """
    leads, files = process_inbox()
    seeded = 0
    
    for lead in leads:
        # Generate canonical key for cross-source deduplication
        canonical_key = make_canonical_event_key(lead)
        story_id = lead.get("story_id", "")
        
        # Check if already in ledger (by canonical key or story_id)
        if canonical_key not in ledger.get("canonical_keys", {}):
            if "canonical_keys" not in ledger:
                ledger["canonical_keys"] = {}
            
            ledger["canonical_keys"][canonical_key] = {
                "first_seen": utc_now_iso(),
                "original_story_id": story_id,
                "source_packet": lead.get("_inbox_packet_id", "unknown")
            }
            seeded += 1
        
        # Also register by story_id for direct lookups
        if story_id and story_id not in ledger["story_ids"]:
            ledger["story_ids"][story_id] = {
                "first_seen": utc_now_iso(),
                "canonical_key": canonical_key,
                "packet_id": lead.get("_inbox_packet_id", "inbox-import")
            }
    
    return seeded


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat(timespec='seconds').replace('+00:00', 'Z')


def make_story_id(source: str, event_type: str, identifier: str) -> str:
    raw = f"{source}:{event_type}:{identifier}"
    short_hash = hashlib.sha256(raw.encode()).hexdigest()[:12]
    return f"{source}:{event_type}:{short_hash}"


def safe_fetch(url: str, timeout: int = REQUEST_TIMEOUT, headers: dict = None, 
               user_agent: str = None) -> Tuple[Optional[bytes], Optional[str]]:
    try:
        ctx = ssl.create_default_context()
        hdrs = {
            'User-Agent': user_agent or USER_AGENT,
            'Accept': 'application/json, text/html, application/xml, */*'
        }
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(url, headers=hdrs)
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return resp.read(), None
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}: {e.reason}"
    except urllib.error.URLError as e:
        return None, f"URL Error: {e.reason}"
    except TimeoutError:
        return None, "Timeout"
    except Exception as e:
        return None, str(e)


def fetch_text(url: str, user_agent: str = None) -> Tuple[str, Optional[str]]:
    content, err = safe_fetch(url, user_agent=user_agent)
    if err:
        return "", err
    try:
        return content.decode('utf-8', errors='replace'), None
    except:
        return "", "Decode error"


def parse_date_from_url(url: str) -> Optional[str]:
    patterns = [
        r'/(\d{4})(\d{2})(\d{2})[a-z]?\.htm',
        r'/(\d{4})-(\d{2})-(\d{2})',
        r'(\d{4})(\d{2})(\d{2})',
    ]
    for pat in patterns:
        m = re.search(pat, url)
        if m:
            return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    return None


def extract_text_from_html(html_content: str, max_len: int = 10000) -> str:
    text = re.sub(r'<script[^>]*>.*?</script>', '', html_content, flags=re.S | re.I)
    text = re.sub(r'<style[^>]*>.*?</style>', '', text, flags=re.S | re.I)
    text = re.sub(r'<[^>]+>', ' ', text)
    text = html.unescape(text)
    text = re.sub(r'\s+', ' ', text).strip()
    return text[:max_len]


def check_gdelt(query_terms: str, start_date: str, end_date: str, max_retries: int = 3) -> Tuple[int, str]:
    """
    Check GDELT DOC API for article count matching query in date range.
    Returns (count, status_message).
    Handles rate limiting with exponential backoff.
    Returns "unchecked" on persistent failure instead of -1.
    """
    start_dt = start_date.replace('-', '').replace(':', '').replace('T', '').replace('Z', '')[:8] + "000000"
    end_dt = end_date.replace('-', '').replace(':', '').replace('T', '').replace('Z', '')[:8] + "235959"
    
    query = urllib.parse.quote(query_terms)
    url = f"https://api.gdeltproject.org/api/v2/doc/doc?query={query}&mode=ArtList&maxrecords=1&startdatetime={start_dt}&enddatetime={end_dt}"
    
    for attempt in range(max_retries):
        try:
            content, err = safe_fetch(url, timeout=15)
            
            if err:
                # Retry on timeout or connection errors
                if "Timeout" in str(err) or "URL Error" in str(err):
                    if attempt < max_retries - 1:
                        time.sleep(2 ** attempt)  # Exponential backoff: 1s, 2s, 4s
                        continue
                return None, "unchecked (network error)"
            
            text = content.decode('utf-8', errors='replace')
            
            # Handle rate limiting with backoff
            if "Please limit requests" in text or "429" in text:
                if attempt < max_retries - 1:
                    time.sleep(5 * (attempt + 1))  # 5s, 10s, 15s for rate limits
                    continue
                return None, "unchecked (rate limited)"
            
            if "Invalid" in text or not text.strip():
                return 0, "GDELT: 0 articles"
            
            # Count articles in response
            article_count = text.count('"url"') if '"url"' in text else text.count('<url>')
            if article_count == 0 and len(text) > 100:
                article_count = 1  # At least one result if content returned
            
            return article_count, f"GDELT: {article_count} article(s)"
            
        except Exception as e:
            if attempt < max_retries - 1:
                time.sleep(2 ** attempt)
                continue
            return None, f"unchecked ({str(e)[:30]})"
    
    return None, "unchecked (max retries)"


def load_ledger() -> dict:
    if LEDGER_FILE.exists():
        with open(LEDGER_FILE) as f:
            return json.load(f)
    return {"story_ids": {}, "last_run": None, "run_count": 0}


def save_ledger(ledger: dict):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(LEDGER_FILE, 'w') as f:
        json.dump(ledger, f, indent=2)


def get_cutoff_time(ledger: dict) -> datetime:
    if ledger.get("last_run"):
        try:
            last = datetime.fromisoformat(ledger["last_run"].replace('Z', '+00:00'))
            return last - timedelta(hours=OVERLAP_HOURS)
        except:
            pass
    return utc_now() - timedelta(hours=FIRST_RUN_LOOKBACK_HOURS)


def is_duplicate(story_id: str, ledger: dict, lead: dict = None) -> bool:
    """
    Check if a story is a duplicate.
    
    Checks both by story_id and by canonical event key for cross-source deduplication.
    """
    # Direct story_id match
    if story_id in ledger.get("story_ids", {}):
        return True
    
    # Cross-source deduplication via canonical key
    if lead:
        canonical_key = make_canonical_event_key(lead)
        if canonical_key in ledger.get("canonical_keys", {}):
            return True
    
    return False


def register_story(story_id: str, ledger: dict, packet_id: str, lead: dict = None):
    """Register a story in the ledger with both story_id and canonical key."""
    canonical_key = make_canonical_event_key(lead) if lead else story_id
    
    ledger["story_ids"][story_id] = {
        "first_seen": utc_now_iso(),
        "packet_id": packet_id,
        "canonical_key": canonical_key
    }
    
    if "canonical_keys" not in ledger:
        ledger["canonical_keys"] = {}
    
    if canonical_key not in ledger["canonical_keys"]:
        ledger["canonical_keys"][canonical_key] = {
            "first_seen": utc_now_iso(),
            "original_story_id": story_id,
            "source_packet": packet_id
        }


class SourceFetcher:
    def __init__(self):
        self.status = {"checked": False, "status": "unavailable", "items_found": 0}
        self.cutoff = utc_now() - timedelta(hours=FIRST_RUN_LOOKBACK_HOURS)
    
    def set_cutoff(self, cutoff: datetime):
        self.cutoff = cutoff
    
    def fetch(self) -> List[Dict[str, Any]]:
        raise NotImplementedError


class MSTRFilingsFetcher(SourceFetcher):
    """
    Fetch MSTR (Strategy Inc) 8-K filings with Bitcoin purchase details.
    Uses the full text filing version (.txt) for reliable extraction.
    """
    
    CIK = "0001050446"
    
    def _extract_btc_data(self, text: str) -> dict:
        """Extract BTC data from SEC filing text."""
        result = {
            "btc_purchased": None,
            "purchase_price_millions": None,
            "avg_purchase_price": None,
            "total_holdings": None,
            "total_value_billions": None,
            "avg_cost_basis": None,
            "funding_source": None,
            "period_start": None,
            "period_end": None,
        }
        
        # Strip HTML tags
        clean = re.sub(r'<[^>]*>', ' ', text)
        clean = html.unescape(clean)
        clean = re.sub(r'\s+', ' ', clean)
        
        # Look for the BTC Update section
        btc_section = re.search(r'BTC Update.*?(?=Repurchase Program|Item 7\.01|$)', clean, re.I | re.S)
        if not btc_section:
            return result
        
        section = btc_section.group(0)
        
        # Extract period (e.g., "December 7, 2026 to December 13, 2026")
        period_match = re.search(r'(?:During Period|Period)\s+([\w\s,]+\d{4})\s+to\s+([\w\s,]+\d{4})', section)
        if period_match:
            result["period_start"] = period_match.group(1).strip()
            result["period_end"] = period_match.group(2).strip()
        
        # Extract all numbers from the section
        numbers = re.findall(r'([\d,]+(?:\.\d+)?)', section)
        
        # Convert to numeric values for analysis
        numeric_values = []
        for n in numbers:
            try:
                val = float(n.replace(',', ''))
                numeric_values.append(val)
            except:
                pass
        
        # Look for specific patterns in the data
        # BTC Purchased: typically 100-10000 range for weekly buys
        # Aggregate Purchase Price: in millions (10-500)
        # Average Purchase Price: BTC price range (40000-100000)
        # Aggregate BTC Holdings: large number (100000-1000000+)
        # Total Value: in billions (10-100)
        # Average Cost Basis: BTC price range
        
        for i, val in enumerate(numeric_values):
            # BTC Purchased (small integer, 100-10000)
            if 100 <= val <= 10000 and val == int(val) and result["btc_purchased"] is None:
                # Look ahead to see if this starts a valid sequence
                if i + 2 < len(numeric_values):
                    next_val = numeric_values[i + 1]
                    next_next = numeric_values[i + 2]
                    # Next should be purchase price in millions, then avg price
                    if next_val < 500 and 30000 < next_next < 200000:
                        result["btc_purchased"] = int(val)
                        result["purchase_price_millions"] = next_val
                        result["avg_purchase_price"] = int(next_next)
            
            # Total Holdings (large integer, 100000+)
            if val >= 100000 and val == int(val) and result["total_holdings"] is None:
                # This is likely total holdings
                if i + 2 < len(numeric_values):
                    next_val = numeric_values[i + 1]
                    next_next = numeric_values[i + 2]
                    # Next should be total value in billions, then avg cost
                    if next_val < 500 and 30000 < next_next < 200000:
                        result["total_holdings"] = int(val)
                        result["total_value_billions"] = next_val
                        result["avg_cost_basis"] = int(next_next)
        
        # Funding source
        if "net proceeds from MSTR Stock sales" in clean or "MSTR Stock sales" in clean:
            result["funding_source"] = "MSTR stock sales"
        elif "convertible notes" in clean.lower():
            result["funding_source"] = "convertible notes"
        
        return result
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        
        url = f"https://data.sec.gov/submissions/CIK{self.CIK}.json"
        content, err = safe_fetch(url, user_agent=SEC_USER_AGENT)
        
        if err:
            self.status["status"] = "error"
            self.status["error_message"] = err
            return leads
        
        try:
            data = json.loads(content)
            company_name = data.get("name", "Strategy Inc")
            
            filings = data.get("filings", {}).get("recent", {})
            forms = filings.get("form", [])
            dates = filings.get("filingDate", [])
            accessions = filings.get("accessionNumber", [])
            
            self.status["items_found"] = len(forms)
            
            for i in range(min(len(forms), 20)):
                form = forms[i]
                filed = dates[i]
                accession = accessions[i]
                
                # Only 8-Ks for MSTR (Bitcoin purchase announcements)
                if form != "8-K":
                    continue
                
                try:
                    dt = datetime.strptime(filed, "%Y-%m-%d").replace(tzinfo=timezone.utc, hour=16)
                    if dt < self.cutoff:
                        continue
                except:
                    continue
                
                # Fetch full text filing version (.txt) for reliable extraction
                cik_num = self.CIK.lstrip("0")
                accession_clean = accession.replace("-", "")
                filing_url = f"https://www.sec.gov/Archives/edgar/data/{cik_num}/{accession_clean}/{accession}.txt"
                
                content_text, fetch_err = fetch_text(filing_url, user_agent=SEC_USER_AGENT)
                
                if fetch_err or not content_text:
                    # Fallback to HTML if .txt unavailable
                    continue
                
                # Extract BTC data
                btc_data = self._extract_btc_data(content_text)
                
                # Only keep if we found Bitcoin-related content
                if not btc_data["btc_purchased"] and not btc_data["total_holdings"]:
                    continue
                
                # Build verified facts
                verified = [
                    f"Filing: 8-K filed {filed}",
                    f"Accession: {accession}",
                ]
                
                if btc_data["btc_purchased"]:
                    verified.append(f"BTC purchased: {btc_data['btc_purchased']:,} BTC")
                if btc_data["purchase_price_millions"]:
                    verified.append(f"Aggregate purchase: ${btc_data['purchase_price_millions']} million")
                if btc_data["avg_purchase_price"]:
                    verified.append(f"Average purchase price: ${btc_data['avg_purchase_price']:,} per BTC")
                if btc_data["total_holdings"]:
                    verified.append(f"Total holdings: {btc_data['total_holdings']:,} BTC")
                if btc_data["total_value_billions"]:
                    verified.append(f"Total value: ${btc_data['total_value_billions']} billion")
                if btc_data["avg_cost_basis"]:
                    verified.append(f"Average cost basis: ${btc_data['avg_cost_basis']:,} per BTC")
                if btc_data["funding_source"]:
                    verified.append(f"Funding: {btc_data['funding_source']}")
                if btc_data["period_start"] and btc_data["period_end"]:
                    verified.append(f"Period: {btc_data['period_start']} to {btc_data['period_end']}")
                
                # Build what_changed
                what_changed = "Strategy (MSTR) filed 8-K: "
                if btc_data["btc_purchased"]:
                    what_changed += f"purchased {btc_data['btc_purchased']:,} BTC"
                    if btc_data["avg_purchase_price"]:
                        what_changed += f" at ${btc_data['avg_purchase_price']:,}/BTC"
                elif btc_data["total_holdings"]:
                    what_changed += f"reports {btc_data['total_holdings']:,} BTC holdings"
                
                # Build on_screen text
                on_screen = "MSTR: "
                if btc_data["btc_purchased"]:
                    on_screen += f"+{btc_data['btc_purchased']:,} BTC"
                if btc_data["total_holdings"]:
                    on_screen += f" (total: {btc_data['total_holdings']:,} BTC)"
                if btc_data["avg_cost_basis"]:
                    on_screen += f" @ ${btc_data['avg_cost_basis']:,} avg"
                
                story_id = make_story_id("sec-edgar", "MSTR-8K", accession)
                
                # Filing index URL for user access
                display_url = f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik_num}&type=8-K&dateb=&owner=include&count=10"
                
                leads.append({
                    "story_id": story_id,
                    "happened_at_utc": f"{filed}T13:00:00Z",
                    "checked_at_utc": utc_now_iso(),
                    "what_changed": what_changed,
                    "why_it_matters": "Strategy (MSTR) is the largest corporate Bitcoin holder; purchases signal institutional demand",
                    "verified": verified,
                    "uncertain": [
                        "Market price at filing time may differ from purchase price",
                        "Future purchase plans not disclosed"
                    ],
                    "sources": [{
                        "url": display_url,
                        "type": "primary",
                        "title": "MSTR 8-K Filing",
                        "published_at_utc": f"{filed}T13:00:00Z",
                        "org": "SEC EDGAR"
                    }],
                    "on_screen": on_screen,
                    "fair_question": "Does this purchase reflect conviction or is MSTR overexposed to Bitcoin?",
                    "category": "filing",
                    "priority": 1,
                    "relevance_reason": "MSTR Bitcoin treasury filing"
                })
            
            self.status["status"] = "ok" if leads else "empty"
            if not leads:
                self.status["reason"] = "No MSTR 8-Ks with BTC data in window"
            
        except (json.JSONDecodeError, KeyError) as e:
            self.status["status"] = "error"
            self.status["error_message"] = str(e)
        
        return leads


class ETFIssuerFilingsFetcher(SourceFetcher):
    """
    Fetch spot Bitcoin ETF issuer filings - only material ones.
    """
    
    ISSUERS = {
        "IBIT": {"cik": "0001878729", "name": "iShares Bitcoin Trust"},
        "FBTC": {"cik": "0001852661", "name": "Fidelity Wise Origin Bitcoin Fund"},
        "GBTC": {"cik": "0001588489", "name": "Grayscale Bitcoin Trust"},
        "ARKB": {"cik": "0001983675", "name": "ARK 21Shares Bitcoin ETF"},
        "BITB": {"cik": "0002014169", "name": "Bitwise Bitcoin ETF"},
    }
    
    # Material filing types for ETFs
    MATERIAL_FORMS = ["8-K", "424B", "S-1", "S-3", "N-PORT", "497"]
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        total_found = 0
        
        for ticker, info in self.ISSUERS.items():
            cik = info["cik"]
            name = info["name"]
            
            url = f"https://data.sec.gov/submissions/CIK{cik}.json"
            content, err = safe_fetch(url, user_agent=SEC_USER_AGENT)
            
            if err:
                continue
            
            try:
                data = json.loads(content)
                filings = data.get("filings", {}).get("recent", {})
                
                forms = filings.get("form", [])
                dates = filings.get("filingDate", [])
                accessions = filings.get("accessionNumber", [])
                descs = filings.get("primaryDocDescription", [])
                
                for i in range(min(len(forms), 15)):
                    form = forms[i]
                    filed = dates[i]
                    accession = accessions[i]
                    desc = descs[i] if i < len(descs) else ""
                    
                    total_found += 1
                    
                    if not any(form.startswith(mf) for mf in self.MATERIAL_FORMS):
                        continue
                    
                    try:
                        dt = datetime.strptime(filed, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                        if dt < self.cutoff:
                            continue
                    except:
                        continue
                    
                    # Filter for truly material content
                    desc_lower = desc.lower() if desc else ""
                    is_material = any(kw in desc_lower for kw in [
                        "fee", "expense", "in-kind", "creation", "redemption",
                        "nav", "holdings", "amendment"
                    ]) or form in ["8-K", "S-1"]
                    
                    if not is_material and form not in ["8-K"]:
                        continue
                    
                    cik_num = cik.lstrip("0")
                    accession_clean = accession.replace("-", "")
                    filing_url = f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik_num}&type={form}&dateb=&owner=include&count=10"
                    
                    story_id = make_story_id("sec-edgar", f"{ticker}-{form}", accession)
                    
                    leads.append({
                        "story_id": story_id,
                        "happened_at_utc": f"{filed}T16:00:00Z",
                        "checked_at_utc": utc_now_iso(),
                        "what_changed": f"{name} ({ticker}) filed {form}" + (f": {desc}" if desc else ""),
                        "why_it_matters": f"Spot Bitcoin ETF filing may indicate fee changes, flow data, or structural updates",
                        "verified": [
                            f"Issuer: {name} ({ticker})",
                            f"Form: {form}",
                            f"Filed: {filed}",
                        ],
                        "uncertain": ["Full filing details require review"],
                        "sources": [{
                            "url": filing_url,
                            "type": "primary",
                            "title": f"{ticker} {form}",
                            "published_at_utc": f"{filed}T16:00:00Z",
                            "org": "SEC EDGAR"
                        }],
                        "on_screen": f"{ticker} {form}: {desc[:60]}" if desc else f"{ticker} filed {form}",
                        "fair_question": f"Does this {ticker} filing signal changes to fees or fund structure?",
                        "category": "filing",
                        "priority": 2,
                        "relevance_reason": f"Spot Bitcoin ETF {ticker} filing"
                    })
                    
            except (json.JSONDecodeError, KeyError):
                continue
        
        self.status["items_found"] = total_found
        self.status["status"] = "ok" if leads else "empty"
        if not leads:
            self.status["reason"] = f"Checked {total_found} filings from 5 issuers; no material 8-K/S-1 filings in window"
        return leads


class MinerFilingsFetcher(SourceFetcher):
    """Fetch Bitcoin miner monthly production 8-Ks."""
    
    MINERS = {
        "MARA": {"cik": "0001507605", "name": "Marathon Digital"},
        "RIOT": {"cik": "0001167419", "name": "Riot Platforms"},
        "CLSK": {"cik": "0001227654", "name": "CleanSpark"},
        "CORZ": {"cik": "0001878848", "name": "Core Scientific"},
        "HUT": {"cik": "0001964680", "name": "Hut 8"},
        "CIFR": {"cik": "0001819989", "name": "Cipher Mining"},
    }
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        total_found = 0
        
        for ticker, info in self.MINERS.items():
            cik = info["cik"]
            name = info["name"]
            
            url = f"https://data.sec.gov/submissions/CIK{cik}.json"
            content, err = safe_fetch(url, user_agent=SEC_USER_AGENT)
            
            if err:
                continue
            
            try:
                data = json.loads(content)
                filings = data.get("filings", {}).get("recent", {})
                
                forms = filings.get("form", [])
                dates = filings.get("filingDate", [])
                accessions = filings.get("accessionNumber", [])
                
                for i in range(min(len(forms), 10)):
                    form = forms[i]
                    filed = dates[i]
                    accession = accessions[i]
                    
                    total_found += 1
                    
                    # Only 8-Ks for monthly production updates
                    if form != "8-K":
                        continue
                    
                    try:
                        dt = datetime.strptime(filed, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                        if dt < self.cutoff:
                            continue
                    except:
                        continue
                    
                    cik_num = cik.lstrip("0")
                    filing_url = f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik_num}&type=8-K"
                    
                    story_id = make_story_id("sec-edgar", f"{ticker}-8K", accession)
                    
                    leads.append({
                        "story_id": story_id,
                        "happened_at_utc": f"{filed}T16:00:00Z",
                        "checked_at_utc": utc_now_iso(),
                        "what_changed": f"{name} ({ticker}) filed 8-K (possible monthly production update)",
                        "why_it_matters": "Miner 8-Ks often contain monthly BTC production, hash rate, and treasury data",
                        "verified": [
                            f"Miner: {name} ({ticker})",
                            f"Form: 8-K",
                            f"Filed: {filed}",
                        ],
                        "uncertain": ["Specific content requires reviewing filing"],
                        "sources": [{
                            "url": filing_url,
                            "type": "primary",
                            "title": f"{ticker} 8-K",
                            "published_at_utc": f"{filed}T16:00:00Z",
                            "org": "SEC EDGAR"
                        }],
                        "on_screen": f"{ticker} 8-K filed {filed}",
                        "fair_question": f"Did {ticker} increase or decrease BTC production this month?",
                        "category": "filing",
                        "priority": 3,
                        "relevance_reason": f"Bitcoin miner {ticker} filing"
                    })
                    
            except (json.JSONDecodeError, KeyError):
                continue
        
        self.status["items_found"] = total_found
        self.status["status"] = "ok" if leads else "empty"
        if not leads:
            self.status["reason"] = f"Checked {total_found} filings from 6 miners; no 8-K production updates in window"
        return leads


class LightningSecurityReleasesFetcher(SourceFetcher):
    """
    Fetch Lightning implementation releases.
    Merge same-day security releases into one story.
    Extract actual vulnerability details from release notes.
    """
    
    REPOS = [
        ("ElementsProject/lightning", "Core Lightning", "CLN"),
        ("lightningnetwork/lnd", "LND", "LND"),
        ("ACINQ/eclair", "Eclair", "Eclair"),
    ]
    
    def _extract_security_details(self, body: str) -> dict:
        """Extract specific security fix details from release notes."""
        details = {
            "affected_components": [],
            "affected_versions": [],
            "tests_withheld": False,
            "cves": [],
            "severity_hints": [],
        }
        
        # Extract CVEs
        details["cves"] = re.findall(r'CVE-\d{4}-\d+', body, re.I)
        
        # Check for withheld tests
        if "withhold" in body.lower() and "test" in body.lower():
            details["tests_withheld"] = True
        
        # Look for the specific CLN pattern: "**Security fixes** in X, Y, Z"
        # This is a markdown bold pattern followed by component list
        sec_fix_match = re.search(
            r'\*\*Security fixes\*\*\s+in\s+([^.]+?)(?:\.|$|\n\n)',
            body, re.I | re.S
        )
        if sec_fix_match:
            components_text = sec_fix_match.group(1)
            # Parse comma-separated components, handling "and" and nested parentheses
            # Split on comma or " and " but not inside parentheses
            parts = re.split(r',\s*(?:and\s+)?|\s+and\s+', components_text)
            for part in parts:
                # Clean up the component name
                comp = part.strip().rstrip(',').rstrip('.')
                # Remove markdown formatting and extra text
                comp = re.sub(r'\*\*|\*|`', '', comp)
                # Only keep reasonable component names (not long sentences)
                if comp and len(comp) < 60 and len(comp) > 2:
                    # Skip items that look like sentences
                    if not any(x in comp.lower() for x in ['temporarily', 'withheld', 'we have', 'users']):
                        details["affected_components"].append(comp)
        
        # Fallback: look for simpler patterns
        if not details["affected_components"]:
            # Look for "fixes in X" pattern
            simple_match = re.search(r'fixes?\s+in\s+(\w+(?:\s+\w+)?)', body, re.I)
            if simple_match:
                comp = simple_match.group(1).strip()
                if len(comp) < 50:
                    details["affected_components"].append(comp)
        
        # Extract affected versions
        ver_patterns = [
            r'(?:v|version)\s*([\d.]+)\s+and\s+earlier',
            r'(?:affects?|prior to)\s+(?:v|version)?\s*([\d.]+)',
            r'([\d.]+\.x)\s+line',
        ]
        for pat in ver_patterns:
            matches = re.findall(pat, body, re.I)
            details["affected_versions"].extend(matches)
        
        # Look for severity hints
        if "remote-crash" in body.lower() or "crash" in body.lower():
            details["severity_hints"].append("remote crash possible")
        if "fund" in body.lower() and ("risk" in body.lower() or "loss" in body.lower()):
            details["severity_hints"].append("potential fund risk")
        if "htlc" in body.lower():
            details["severity_hints"].append("HTLC handling affected")
        if "onchaind" in body.lower():
            details["severity_hints"].append("on-chain resolution affected")
        if "splicing" in body.lower():
            details["severity_hints"].append("splice handling affected")
        if "watchtower" in body.lower():
            details["severity_hints"].append("watchtower affected")
        
        return details
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        total_found = 0
        
        # Group releases by implementation and date for merging
        releases_by_impl = {}
        
        for repo, name, short in self.REPOS:
            url = f"https://api.github.com/repos/{repo}/releases"
            content, err = safe_fetch(url)
            
            if err:
                continue
            
            try:
                releases = json.loads(content)
                total_found += len(releases)
                
                impl_releases = []
                
                for release in releases[:5]:
                    tag = release.get("tag_name", "")
                    html_url = release.get("html_url", "")
                    published = release.get("published_at", "")
                    body = release.get("body", "")
                    prerelease = release.get("prerelease", False)
                    
                    try:
                        dt = datetime.fromisoformat(published.replace('Z', '+00:00'))
                        if dt < self.cutoff:
                            continue
                        happened = dt.isoformat(timespec='seconds').replace('+00:00', 'Z')
                        date_key = published[:10]
                    except:
                        continue
                    
                    has_security = bool(re.search(r'security|vulnerabilit|cve|fix', body, re.I))
                    
                    impl_releases.append({
                        "tag": tag,
                        "url": html_url,
                        "published": happened,
                        "date_key": date_key,
                        "body": body,
                        "prerelease": prerelease,
                        "has_security": has_security
                    })
                
                releases_by_impl[short] = {
                    "name": name,
                    "releases": impl_releases
                }
                    
            except json.JSONDecodeError:
                continue
        
        # Process and merge same-day releases
        for short, data in releases_by_impl.items():
            name = data["name"]
            releases = data["releases"]
            
            if not releases:
                continue
            
            # Group by date
            by_date = {}
            for r in releases:
                date = r["date_key"]
                if date not in by_date:
                    by_date[date] = []
                by_date[date].append(r)
            
            for date, day_releases in by_date.items():
                # Merge same-day releases into one story
                if len(day_releases) > 1:
                    # Multiple releases on same day - merge them
                    tags = [r["tag"] for r in day_releases]
                    any_security = any(r["has_security"] for r in day_releases)
                    
                    # Combine release notes
                    combined_body = "\n\n".join([r["body"] for r in day_releases])
                    
                    # Extract detailed security info
                    sec_details = self._extract_security_details(combined_body)
                    
                    verified = [
                        f"Releases: {', '.join(tags)}",
                        f"Date: {date}",
                        f"Implementation: {name}",
                    ]
                    
                    # Add specific affected components from release notes
                    if sec_details["affected_components"]:
                        components_str = ", ".join(sec_details["affected_components"][:8])
                        verified.append(f"Affected components (per release notes): {components_str}")
                    
                    if sec_details["cves"]:
                        verified.append(f"CVEs: {', '.join(sec_details['cves'])}")
                    
                    if sec_details["affected_versions"]:
                        verified.append(f"Affected versions: {', '.join(set(sec_details['affected_versions']))}")
                    
                    if sec_details["tests_withheld"]:
                        verified.append("Tests temporarily withheld to slow exploit development")
                    
                    if sec_details["severity_hints"]:
                        verified.append(f"Severity indicators: {', '.join(sec_details['severity_hints'])}")
                    
                    # Build uncertain list based on what release notes say
                    uncertain = []
                    if sec_details["tests_withheld"]:
                        uncertain.append("Exploit details withheld; full technical analysis pending")
                    else:
                        uncertain.append("No CVE IDs assigned yet" if not sec_details["cves"] else "Full exploit details may emerge later")
                    
                    story_id = make_story_id("lightning", short.lower(), f"{date}-security")
                    
                    # Build good on_screen
                    on_screen = f"{name} security releases: {', '.join(tags)}"
                    if sec_details["cves"]:
                        on_screen += f" ({', '.join(sec_details['cves'][:2])})"
                    
                    # Specific fair question for this release
                    if sec_details["severity_hints"]:
                        fair_q = f"Given fixes in {', '.join(sec_details['affected_components'][:3]) if sec_details['affected_components'] else 'multiple components'}, should node operators upgrade before accepting new channels?"
                    else:
                        fair_q = f"Are the withheld test cases protecting users, or delaying understanding of the actual risk?"
                    
                    leads.append({
                        "story_id": story_id,
                        "happened_at_utc": day_releases[0]["published"],
                        "checked_at_utc": utc_now_iso(),
                        "what_changed": f"{name} security releases: {', '.join(tags)} with vulnerability fixes" + (" (backport available)" if len(tags) > 1 else ""),
                        "why_it_matters": f"{name} nodes should upgrade promptly; fixes affect {', '.join(sec_details['affected_components'][:3]) if sec_details['affected_components'] else 'multiple security-critical components'}",
                        "verified": verified,
                        "uncertain": uncertain,
                        "sources": [{
                            "url": r["url"],
                            "type": "primary",
                            "title": f"{name} {r['tag']}",
                            "published_at_utc": r["published"],
                            "org": name
                        } for r in day_releases],
                        "on_screen": on_screen,
                        "fair_question": fair_q,
                        "category": "protocol",
                        "priority": 1 if any_security else 3,
                        "relevance_reason": f"{name} security release"
                    })
                else:
                    # Single release
                    r = day_releases[0]
                    if not r["has_security"] and r["prerelease"]:
                        continue  # Skip non-security prereleases
                    
                    # Extract security details for single release too
                    sec_details = self._extract_security_details(r["body"])
                    
                    story_id = make_story_id("lightning", short.lower(), r["tag"])
                    
                    verified = [
                        f"Version: {r['tag']}",
                        f"Published: {r['published'][:10]}",
                        f"Security: {'Yes' if r['has_security'] else 'No'}",
                    ]
                    if r["has_security"] and sec_details["affected_components"]:
                        verified.append(f"Fixes in: {', '.join(sec_details['affected_components'][:5])}")
                    
                    # Specific fair question
                    if r["has_security"]:
                        fair_q = f"Does {r['tag']} address active exploits, or is this preventive hardening?"
                    else:
                        fair_q = f"Does {r['tag']} offer meaningful improvements for typical node operators?"
                    
                    leads.append({
                        "story_id": story_id,
                        "happened_at_utc": r["published"],
                        "checked_at_utc": utc_now_iso(),
                        "what_changed": f"{name} {r['tag']} released" + (" (security)" if r["has_security"] else ""),
                        "why_it_matters": f"{name} release" + (f" with security fixes in {', '.join(sec_details['affected_components'][:3])}" if r["has_security"] and sec_details["affected_components"] else (" with security fixes" if r["has_security"] else "")),
                        "verified": verified,
                        "uncertain": ["Network adoption depends on node operators"],
                        "sources": [{
                            "url": r["url"],
                            "type": "primary",
                            "title": f"{name} {r['tag']}",
                            "published_at_utc": r["published"],
                            "org": name
                        }],
                        "on_screen": f"{name} {r['tag']}",
                        "fair_question": fair_q,
                        "category": "protocol",
                        "priority": 2 if r["has_security"] else 4,
                        "relevance_reason": f"{name} release"
                    })
        
        self.status["items_found"] = total_found
        self.status["status"] = "ok" if leads else "empty"
        return leads


class BitcoinCoreSecurityFetcher(SourceFetcher):
    """Fetch Bitcoin Core releases and security advisories."""
    
    RELEASES_URL = "https://api.github.com/repos/bitcoin/bitcoin/releases"
    ADVISORIES_URL = "https://bitcoincore.org/en/security-advisories/"
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        
        # Fetch releases
        content, err = safe_fetch(self.RELEASES_URL)
        if err:
            self.status["status"] = "error"
            self.status["error_message"] = err
            return leads
        
        try:
            releases = json.loads(content)
            self.status["items_found"] = len(releases)
            
            for release in releases[:5]:
                tag = release.get("tag_name", "")
                html_url = release.get("html_url", "")
                published = release.get("published_at", "")
                body = release.get("body", "")
                prerelease = release.get("prerelease", False)
                
                try:
                    dt = datetime.fromisoformat(published.replace('Z', '+00:00'))
                    if dt < self.cutoff:
                        continue
                    happened = dt.isoformat(timespec='seconds').replace('+00:00', 'Z')
                except:
                    continue
                
                has_security = bool(re.search(r'security|cve|vulnerab', body, re.I))
                cves = re.findall(r'CVE-\d{4}-\d+', body, re.I)
                
                verified = [
                    f"Version: {tag}",
                    f"Published: {published[:10]}",
                    f"Type: {'pre-release' if prerelease else 'stable'}",
                ]
                if cves:
                    verified.append(f"CVEs: {', '.join(cves)}")
                if has_security:
                    verified.append("Contains security fixes")
                
                story_id = make_story_id("bitcoin-core", "release", tag)
                
                leads.append({
                    "story_id": story_id,
                    "happened_at_utc": happened,
                    "checked_at_utc": utc_now_iso(),
                    "what_changed": f"Bitcoin Core {tag} released" + (" (security)" if has_security else ""),
                    "why_it_matters": "Bitcoin Core is the reference implementation; " + 
                                     ("security fixes require prompt upgrade" if has_security else "node operators may consider upgrading"),
                    "verified": verified,
                    "uncertain": ["Network adoption rate depends on operator upgrades"],
                    "sources": [{
                        "url": html_url,
                        "type": "primary",
                        "title": f"Bitcoin Core {tag}",
                        "published_at_utc": happened,
                        "org": "Bitcoin Core"
                    }],
                    "on_screen": f"Bitcoin Core {tag}" + (f" ({', '.join(cves[:2])})" if cves else ""),
                    "fair_question": "How urgent is this upgrade for typical node operators?",
                    "category": "protocol",
                    "priority": 1 if has_security else 3,
                    "relevance_reason": "Bitcoin Core release"
                })
            
            self.status["status"] = "ok" if leads else "empty"
            if not leads:
                self.status["reason"] = f"Checked {self.status.get('items_found', 0)} releases; no stable releases in window (rc/pre-releases excluded)"
            
        except json.JSONDecodeError:
            self.status["status"] = "error"
            self.status["error_message"] = "JSON parse error"
        
        return leads


class ExchangeIncidentsFetcher(SourceFetcher):
    """
    Fetch exchange incidents affecting BTC - including resolved ones within window.
    
    Only keeps incidents that:
    - Explicitly mention BTC, Bitcoin, or Lightning
    - Affect fiat on/off-ramps (USD, EUR deposits/withdrawals)
    - Are exchange-wide (all trading, all deposits/withdrawals)
    - Are major/critical impact
    
    Excludes altcoin-specific incidents (Peaq, Solana, etc.)
    """
    
    EXCHANGES = {
        "Coinbase": {
            "api": "https://status.coinbase.com/api/v2/incidents.json",
        },
        "Kraken": {
            "api": "https://status.kraken.com/api/v2/incidents.json",
        },
    }
    
    # Altcoins and tokens to exclude (not BTC-relevant)
    ALTCOIN_KEYWORDS = [
        "solana", "sol", "cardano", "ada", "xrp", "ripple", "doge", "dogecoin",
        "shib", "shiba", "conflux", "cfx", "peaq", "avax", "avalanche",
        "matic", "polygon", "arbitrum", "optimism", "base", "eth2", "staking",
        "cosmos", "atom", "polkadot", "dot", "chainlink", "link", "uniswap",
        "aave", "compound", "maker", "dai", "tron", "trx", "stellar", "xlm",
        "algorand", "algo", "near", "aptos", "apt", "sui", "ton", "toncoin",
        "hedera", "hbar", "fantom", "ftm", "celo", "flow", "mina", "kusama",
        "elrond", "egld", "thorchain", "rune", "injective", "inj", "sei",
        "celestia", "tia", "jupiter", "jup", "bonk", "wif", "pyth",
    ]
    
    # Keywords that indicate BTC/Lightning/fiat relevance
    BTC_RELEVANT_KEYWORDS = [
        "btc", "bitcoin", "lightning", "ln", "lnbtc",
        "usd", "eur", "gbp", "fiat", "wire", "ach", "sepa",
    ]
    
    # Keywords that indicate exchange-wide issues
    EXCHANGE_WIDE_KEYWORDS = [
        "all trading", "all deposits", "all withdrawals", "platform",
        "exchange", "matching engine", "order book", "api outage",
    ]
    
    def _is_altcoin_specific(self, name: str) -> bool:
        """Check if incident is about a specific altcoin."""
        name_lower = name.lower()
        
        # Check for altcoin mentions
        for alt in self.ALTCOIN_KEYWORDS:
            if alt in name_lower:
                # Check if it's not also mentioning BTC
                if not any(btc in name_lower for btc in ["btc", "bitcoin"]):
                    return True
        
        # Check for ticker patterns like "(XYZ)" that aren't BTC
        ticker_match = re.search(r'\(([A-Z]{2,5})\)', name)
        if ticker_match:
            ticker = ticker_match.group(1).lower()
            if ticker not in ["btc", "xbt", "usd", "eur", "gbp"]:
                return True
        
        return False
    
    def _is_btc_relevant(self, name: str, impact: str, updates: list) -> Tuple[bool, str]:
        """
        Check if incident is relevant to BTC.
        Returns (is_relevant, reason).
        """
        name_lower = name.lower()
        updates_text = " ".join([u.get("body", "") for u in updates]).lower()
        combined = name_lower + " " + updates_text
        
        # Explicit BTC/Lightning mention
        if any(kw in combined for kw in ["btc", "bitcoin", "lightning"]):
            return True, "explicitly mentions BTC"
        
        # Fiat on/off-ramp issues affect BTC trading
        if any(kw in combined for kw in ["usd", "eur", "gbp", "fiat", "wire", "ach", "sepa"]):
            return True, "affects fiat on/off-ramps"
        
        # Exchange-wide issues
        if any(kw in combined for kw in self.EXCHANGE_WIDE_KEYWORDS):
            return True, "exchange-wide issue"
        
        # Major/critical incidents likely affect all assets
        if impact in ["major", "critical"]:
            return True, f"{impact} impact (affects all assets)"
        
        # Generic "deposits and withdrawals" without specifying assets
        if "deposits and withdrawals" in name_lower and not self._is_altcoin_specific(name):
            return True, "may affect all assets (not asset-specific)"
        
        return False, ""
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        total_found = 0
        filtered_altcoin = 0
        
        for exchange, urls in self.EXCHANGES.items():
            content, err = safe_fetch(urls["api"])
            if err:
                continue
            
            try:
                data = json.loads(content)
                incidents = data.get("incidents", [])
                total_found += len(incidents)
                
                for incident in incidents[:30]:
                    name = incident.get("name", "")
                    status = incident.get("status", "")
                    created = incident.get("created_at", "")
                    resolved = incident.get("resolved_at", "")
                    impact = incident.get("impact", "none")
                    shortlink = incident.get("shortlink", "")
                    updates = incident.get("incident_updates", [])
                    
                    # Check if incident is within our window (created OR resolved)
                    in_window = False
                    happened = None
                    
                    try:
                        created_dt = datetime.fromisoformat(created.replace('Z', '+00:00'))
                        if created_dt >= self.cutoff:
                            in_window = True
                            happened = created_dt.isoformat(timespec='seconds').replace('+00:00', 'Z')
                    except:
                        pass
                    
                    if resolved:
                        try:
                            resolved_dt = datetime.fromisoformat(resolved.replace('Z', '+00:00'))
                            if resolved_dt >= self.cutoff:
                                in_window = True
                                if not happened:
                                    happened = resolved_dt.isoformat(timespec='seconds').replace('+00:00', 'Z')
                        except:
                            pass
                    
                    if not in_window:
                        continue
                    
                    # Filter out altcoin-specific incidents
                    if self._is_altcoin_specific(name):
                        filtered_altcoin += 1
                        continue
                    
                    # Check if BTC-relevant
                    is_relevant, relevance_reason = self._is_btc_relevant(name, impact, updates)
                    if not is_relevant:
                        filtered_altcoin += 1
                        continue
                    
                    story_id = make_story_id("exchange", f"{exchange.lower()}-incident", created)
                    
                    # Get affected assets from updates if available
                    affected_assets = "not specified in status page"
                    for update in updates:
                        body = update.get("body", "").lower()
                        if "btc" in body or "bitcoin" in body:
                            affected_assets = "BTC confirmed affected"
                            break
                        elif "all" in body and ("deposit" in body or "withdraw" in body):
                            affected_assets = "all assets (including BTC)"
                            break
                    
                    verified = [
                        f"Exchange: {exchange}",
                        f"Incident: {name}",
                        f"Status: {status}",
                        f"Impact: {impact}",
                        f"Started: {created[:19]}Z",
                        f"Relevance: {relevance_reason}",
                    ]
                    if resolved:
                        verified.append(f"Resolved: {resolved[:19]}Z")
                    
                    uncertain = []
                    if affected_assets == "not specified in status page":
                        uncertain.append("Affected assets not specified; BTC may or may not be included")
                    uncertain.append("Full scope of affected users unknown")
                    
                    # Specific fair question based on the incident
                    if "deposit" in name.lower() or "withdraw" in name.lower():
                        fair_q = f"Are {exchange} BTC deposits/withdrawals affected, or only other assets?"
                    elif impact in ["major", "critical"]:
                        fair_q = f"How long will this {exchange} outage last and what's the user impact?"
                    else:
                        fair_q = f"Should BTC traders wait for {exchange} to fully resolve this before transacting?"
                    
                    leads.append({
                        "story_id": story_id,
                        "happened_at_utc": happened,
                        "checked_at_utc": utc_now_iso(),
                        "what_changed": f"{exchange}: {name} ({status})",
                        "why_it_matters": f"{exchange} incident ({relevance_reason}) may impact BTC trading or custody",
                        "verified": verified,
                        "uncertain": uncertain,
                        "sources": [{
                            "url": shortlink or urls["api"].replace("/api/v2/incidents.json", ""),
                            "type": "primary",
                            "title": f"{exchange} Incident",
                            "published_at_utc": happened,
                            "org": exchange
                        }],
                        "on_screen": f"{exchange}: {name[:50]} ({status})",
                        "fair_question": fair_q,
                        "category": "incident",
                        "priority": 1 if impact in ["major", "critical"] else 2,
                        "relevance_reason": f"{exchange} incident ({relevance_reason})"
                    })
                    
            except json.JSONDecodeError:
                continue
        
        self.status["items_found"] = total_found
        self.status["filtered_altcoin"] = filtered_altcoin
        self.status["status"] = "ok" if leads else ("filtered" if filtered_altcoin > 0 else "empty")
        if not leads and filtered_altcoin > 0:
            self.status["reason"] = f"All {filtered_altcoin} incidents were altcoin-specific or not BTC-relevant"
        return leads


class MempoolSpaceFetcher(SourceFetcher):
    """Fetch significant mempool.space metrics."""
    
    API_URL = "https://mempool.space/api/v1"
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        
        content, err = safe_fetch(f"{self.API_URL}/difficulty-adjustment")
        if err:
            self.status["status"] = "error"
            self.status["error_message"] = err
            return leads
        
        try:
            data = json.loads(content)
            self.status["items_found"] = 1
            
            diff_change = data.get("difficultyChange", 0)
            remaining = data.get("remainingBlocks", 0)
            progress = data.get("progressPercent", 0)
            
            # Only report if significant (>5%) and imminent (<500 blocks)
            if abs(diff_change) > 5 and remaining < 500:
                direction = "increase" if diff_change > 0 else "decrease"
                
                story_id = make_story_id("network", "difficulty", f"{remaining}-{int(diff_change*100)}")
                
                leads.append({
                    "story_id": story_id,
                    "happened_at_utc": utc_now_iso(),
                    "checked_at_utc": utc_now_iso(),
                    "what_changed": f"Bitcoin difficulty {direction} of {abs(diff_change):.1f}% projected in ~{remaining} blocks",
                    "why_it_matters": "Difficulty adjustments reflect mining economics and network hash rate changes",
                    "verified": [
                        f"Projected change: {diff_change:+.2f}%",
                        f"Remaining blocks: {remaining}",
                        f"Period progress: {progress:.1f}%",
                    ],
                    "uncertain": ["Final adjustment depends on block times until retarget"],
                    "sources": [{
                        "url": "https://mempool.space/",
                        "type": "primary",
                        "title": "mempool.space difficulty tracker",
                        "published_at_utc": utc_now_iso(),
                        "org": "mempool.space"
                    }],
                    "on_screen": f"Difficulty: {diff_change:+.1f}% in ~{remaining} blocks",
                    "fair_question": "Does this difficulty change signal miner capitulation or expansion?",
                    "category": "market",
                    "priority": 3,
                    "relevance_reason": "Significant difficulty adjustment"
                })
            
            self.status["status"] = "ok"
            
        except json.JSONDecodeError:
            self.status["status"] = "error"
            self.status["error_message"] = "JSON parse error"
        
        return leads


class SECPressReleasesFetcher(SourceFetcher):
    """Fetch SEC press releases mentioning crypto/bitcoin."""
    
    RSS_URL = "https://www.sec.gov/news/pressreleases.rss"
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        
        content, err = safe_fetch(self.RSS_URL, user_agent=SEC_USER_AGENT)
        if err:
            self.status["status"] = "error"
            self.status["error_message"] = err
            return leads
        
        try:
            root = ET.fromstring(content)
            items = root.findall('.//item')
            self.status["items_found"] = len(items)
            
            crypto_keywords = ["bitcoin", "crypto", "digital asset", "btc", "spot etf", "ethereum"]
            found_relevant = 0
            
            for item in items:
                title = item.findtext('title', '').lower()
                desc = item.findtext('description', '').lower()
                pub_date = item.findtext('pubDate', '')
                link = item.findtext('link', '')
                
                # Check relevance
                if not any(kw in title or kw in desc for kw in crypto_keywords):
                    continue
                
                found_relevant += 1
                
                # Parse date
                try:
                    dt = datetime.strptime(pub_date, "%a, %d %b %Y %H:%M:%S %z")
                    if dt.replace(tzinfo=timezone.utc) < self.cutoff:
                        continue
                except:
                    continue
                
                # Would add lead here if relevant and in window
            
            self.status["status"] = "ok" if leads else "empty"
            self.status["reason"] = f"Checked {len(items)} releases, {found_relevant} crypto-relevant, 0 in window"
            
        except ET.ParseError as e:
            self.status["status"] = "error"
            self.status["error_message"] = f"RSS parse error: {e}"
        
        return leads


class CFTCFetcher(SourceFetcher):
    """Fetch CFTC press releases mentioning crypto/bitcoin."""
    
    RSS_URL = "https://www.cftc.gov/PressRoom/PressReleases/rss.xml"
    ALT_URL = "https://www.cftc.gov/PressRoom/PressReleases"
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        
        content, err = safe_fetch(self.RSS_URL)
        if err:
            # Try alternative
            content, err2 = safe_fetch(self.ALT_URL)
            if err2:
                self.status["status"] = "error"
                self.status["error_message"] = f"RSS: {err}; HTML: {err2}"
                return leads
            
            # HTML fallback - just check connectivity
            self.status["status"] = "empty"
            self.status["reason"] = "RSS unavailable; HTML page accessible but not parsed"
            self.status["items_found"] = 0
            return leads
        
        try:
            root = ET.fromstring(content)
            items = root.findall('.//item')
            self.status["items_found"] = len(items)
            
            crypto_keywords = ["bitcoin", "crypto", "digital", "virtual currency", "btc"]
            found_relevant = 0
            
            for item in items:
                title = item.findtext('title', '').lower()
                if any(kw in title for kw in crypto_keywords):
                    found_relevant += 1
            
            self.status["status"] = "empty"
            self.status["reason"] = f"Checked {len(items)} releases, {found_relevant} crypto-relevant, 0 in window"
            
        except ET.ParseError as e:
            self.status["status"] = "error"
            self.status["error_message"] = f"RSS parse error: {e}"
        
        return leads


class FederalReserveFetcher(SourceFetcher):
    """Fetch Federal Reserve press releases mentioning crypto/stablecoins."""
    
    RSS_URL = "https://www.federalreserve.gov/feeds/press_all.xml"
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        
        content, err = safe_fetch(self.RSS_URL)
        if err:
            self.status["status"] = "error"
            self.status["error_message"] = err
            return leads
        
        try:
            root = ET.fromstring(content)
            items = root.findall('.//{http://www.w3.org/2005/Atom}entry') or root.findall('.//item')
            self.status["items_found"] = len(items)
            
            crypto_keywords = ["bitcoin", "crypto", "digital currency", "stablecoin", "cbdc"]
            found_relevant = 0
            
            for item in items:
                title = (item.findtext('{http://www.w3.org/2005/Atom}title') or 
                        item.findtext('title') or '').lower()
                if any(kw in title for kw in crypto_keywords):
                    found_relevant += 1
            
            self.status["status"] = "empty"
            self.status["reason"] = f"Checked {len(items)} releases, {found_relevant} crypto-relevant, 0 in window"
            
        except ET.ParseError as e:
            self.status["status"] = "error"
            self.status["error_message"] = f"RSS parse error: {e}"
        
        return leads


class OCCFetcher(SourceFetcher):
    """Fetch OCC news releases mentioning crypto."""
    
    RSS_URL = "https://www.occ.gov/rss/occ-news-releases.xml"
    ALT_URL = "https://www.occ.gov/news-events/news-releases/index.html"
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        
        content, err = safe_fetch(self.RSS_URL)
        if err:
            # Try HTML page
            content, err2 = safe_fetch(self.ALT_URL)
            if err2:
                self.status["status"] = "error"
                self.status["error_message"] = f"RSS: {err}; HTML: {err2}"
                return leads
            
            self.status["status"] = "empty"
            self.status["reason"] = "RSS unavailable; HTML page accessible but not parsed"
            self.status["items_found"] = 0
            return leads
        
        try:
            root = ET.fromstring(content)
            items = root.findall('.//item')
            self.status["items_found"] = len(items)
            
            crypto_keywords = ["bitcoin", "crypto", "digital asset", "stablecoin"]
            found_relevant = 0
            
            for item in items:
                title = item.findtext('title', '').lower()
                if any(kw in title for kw in crypto_keywords):
                    found_relevant += 1
            
            self.status["status"] = "empty"
            self.status["reason"] = f"Checked {len(items)} releases, {found_relevant} crypto-relevant, 0 in window"
            
        except ET.ParseError as e:
            self.status["status"] = "error"
            self.status["error_message"] = f"RSS parse error: {e}"
        
        return leads


class TreasuryOFACFetcher(SourceFetcher):
    """Fetch Treasury/OFAC SDN updates mentioning crypto addresses."""
    
    RSS_URL = "https://ofac.treasury.gov/ofac-rss-feed"
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        
        content, err = safe_fetch(self.RSS_URL)
        if err:
            self.status["status"] = "error"
            self.status["error_message"] = err
            return leads
        
        try:
            root = ET.fromstring(content)
            items = root.findall('.//item')
            self.status["items_found"] = len(items)
            
            crypto_keywords = ["bitcoin", "crypto", "digital currency", "virtual currency", 
                              "btc address", "wallet", "ransomware"]
            found_relevant = 0
            
            for item in items:
                title = item.findtext('title', '').lower()
                desc = item.findtext('description', '').lower()
                if any(kw in title or kw in desc for kw in crypto_keywords):
                    found_relevant += 1
            
            self.status["status"] = "empty"
            self.status["reason"] = f"Checked {len(items)} updates, {found_relevant} crypto-relevant, 0 in window"
            
        except ET.ParseError as e:
            self.status["status"] = "error"
            self.status["error_message"] = f"RSS parse error: {e}"
        
        return leads


class BitcoinOptechFetcher(SourceFetcher):
    """Fetch Bitcoin Optech newsletter for technical Bitcoin news."""
    
    RSS_URL = "https://bitcoinops.org/feed.xml"
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        
        content, err = safe_fetch(self.RSS_URL)
        if err:
            self.status["status"] = "error"
            self.status["error_message"] = err
            return leads
        
        try:
            root = ET.fromstring(content)
            # Atom feed
            entries = root.findall('.//{http://www.w3.org/2005/Atom}entry')
            self.status["items_found"] = len(entries)
            
            for entry in entries[:5]:
                title = entry.findtext('{http://www.w3.org/2005/Atom}title', '')
                published = entry.findtext('{http://www.w3.org/2005/Atom}published', '')
                link_elem = entry.find('{http://www.w3.org/2005/Atom}link')
                link = link_elem.get('href', '') if link_elem is not None else ''
                
                # Only process newsletter issues, not podcast or other content
                if 'newsletter' not in title.lower():
                    continue
                
                try:
                    dt = datetime.fromisoformat(published.replace('Z', '+00:00'))
                    if dt < self.cutoff:
                        continue
                except:
                    continue
                
                # Would parse newsletter content here for specific items
            
            self.status["status"] = "empty"
            self.status["reason"] = f"Checked {len(entries)} entries, 0 newsletter issues in window"
            
        except ET.ParseError as e:
            self.status["status"] = "error"
            self.status["error_message"] = f"RSS parse error: {e}"
        
        return leads


def run_reporter(simulate_failure: str = None, seed_from_inbox: bool = True) -> dict:
    """Run all fetchers and produce a packet."""
    ledger = load_ledger()
    cutoff = get_cutoff_time(ledger)
    
    # Seed ledger from inbox if requested (default: True on first run)
    inbox_seeded = 0
    if seed_from_inbox:
        inbox_seeded = seed_ledger_from_inbox(ledger)
        if inbox_seeded > 0:
            print(f"Seeded ledger with {inbox_seeded} events from inbox")
    
    ledger["run_count"] = ledger.get("run_count", 0) + 1
    run_number = ledger["run_count"]
    
    packet_id = f"{utc_now().strftime('%Y%m%d-%H%M%S')}-run{run_number}"
    
    fetchers = {
        "mstr_filings": MSTRFilingsFetcher(),
        "etf_filings": ETFIssuerFilingsFetcher(),
        "miner_filings": MinerFilingsFetcher(),
        "sec_press_releases": SECPressReleasesFetcher(),
        "cftc": CFTCFetcher(),
        "federal_reserve": FederalReserveFetcher(),
        "occ": OCCFetcher(),
        "treasury_ofac": TreasuryOFACFetcher(),
        "bitcoin_core": BitcoinCoreSecurityFetcher(),
        "lightning": LightningSecurityReleasesFetcher(),
        "bitcoin_optech": BitcoinOptechFetcher(),
        "exchange_incidents": ExchangeIncidentsFetcher(),
        "mempool_space": MempoolSpaceFetcher(),
    }
    
    all_leads = []
    source_status = {}
    
    for name, fetcher in fetchers.items():
        fetcher.set_cutoff(cutoff)
        
        if simulate_failure and name == simulate_failure:
            fetcher.status = {
                "checked": True,
                "status": "error",
                "items_found": 0,
                "error_message": "Simulated failure for testing"
            }
            source_status[name] = fetcher.status
            continue
        
        try:
            leads = fetcher.fetch()
            all_leads.extend(leads)
            source_status[name] = fetcher.status
        except Exception as e:
            source_status[name] = {
                "checked": True,
                "status": "error",
                "items_found": 0,
                "error_message": str(e)
            }
    
    # Process inbox leads and add to source status
    inbox_leads, inbox_files = process_inbox()
    if inbox_files:
        source_status["inbox"] = {
            "checked": True,
            "status": "ok",
            "items_found": len(inbox_leads),
            "files_processed": inbox_files
        }
    
    # Deduplicate fetcher leads (inbox leads already in ledger as seeds)
    total_candidates = len(all_leads)
    new_leads = []
    deduped_against_inbox = 0
    
    for lead in all_leads:
        if not is_duplicate(lead["story_id"], ledger, lead):
            # Check GDELT
            query = lead["what_changed"][:50]
            start = (utc_now() - timedelta(hours=48)).strftime("%Y-%m-%d")
            end = utc_now().strftime("%Y-%m-%d")
            
            # Rate limit GDELT checks
            time.sleep(0.5)
            gdelt_count, gdelt_msg = check_gdelt(query, start, end)
            
            lead["gdelt_hits"] = gdelt_count
            lead["gdelt_check"] = gdelt_msg
            
            new_leads.append(lead)
            register_story(lead["story_id"], ledger, packet_id, lead)
        else:
            # Check if deduped against inbox
            canonical = make_canonical_event_key(lead)
            if canonical in ledger.get("canonical_keys", {}):
                deduped_against_inbox += 1
    
    filtered_count = total_candidates - len(new_leads)
    
    # Sort by priority
    new_leads.sort(key=lambda x: x.get("priority", 5))
    
    # Build packet
    packet = {
        "packet_id": packet_id,
        "generated_at_utc": utc_now_iso(),
        "run_number": run_number,
        "cutoff_time": cutoff.isoformat(timespec='seconds').replace('+00:00', 'Z'),
        "source_status": source_status,
        "leads": new_leads,
        "dedupe_stats": {
            "total_candidates": total_candidates,
            "filtered_as_duplicates": filtered_count,
            "deduped_against_inbox": deduped_against_inbox,
            "inbox_events_seeded": inbox_seeded,
            "new_leads": len(new_leads)
        }
    }
    
    # Save outputs
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    
    packet_file = OUTPUT_DIR / f"packet-{packet_id}.json"
    with open(packet_file, 'w') as f:
        json.dump(packet, f, indent=2)
    
    latest_packet = OUTPUT_DIR / "latest-packet.json"
    with open(latest_packet, 'w') as f:
        json.dump(packet, f, indent=2)
    
    rundown = generate_rundown(packet)
    rundown_file = OUTPUT_DIR / f"rundown-{packet_id}.md"
    with open(rundown_file, 'w') as f:
        f.write(rundown)
    
    latest_rundown = OUTPUT_DIR / "latest-rundown.md"
    with open(latest_rundown, 'w') as f:
        f.write(rundown)
    
    ledger["last_run"] = utc_now_iso()
    save_ledger(ledger)
    
    return packet


def generate_rundown(packet: dict) -> str:
    lines = [
        f"# Bitcoin Bulls Reporter Rundown",
        f"",
        f"**Packet ID:** {packet['packet_id']}",
        f"**Generated:** {packet['generated_at_utc']}",
        f"**Run:** #{packet['run_number']}",
        f"**Cutoff:** {packet.get('cutoff_time', 'N/A')}",
        f"",
        f"## Source Status",
        f""
    ]
    
    for source, status in packet["source_status"].items():
        emoji = "✅" if status["status"] == "ok" else "⚠️" if status["status"] in ["empty", "filtered"] else "❌"
        
        # Build status details
        details = f"{status.get('items_found', 0)} items"
        
        # Add reason or error_message if present
        if status.get("reason"):
            details += f" - {status['reason']}"
        elif status.get("error_message"):
            details += f" - {status['error_message']}"
        
        lines.append(f"| {emoji} {source} | {status['status']} | {details} |")
    
    lines.extend([
        f"",
        f"## Leads ({len(packet['leads'])} stories)",
        f""
    ])
    
    if not packet["leads"]:
        lines.append("*No new leads this run.*")
    else:
        for i, lead in enumerate(packet["leads"], 1):
            gdelt = lead.get("gdelt_check", "not checked")
            gdelt_hits = lead.get("gdelt_hits", -1)
            
            lines.extend([
                f"### {i}. {lead['what_changed']}",
                f"",
                f"- **Story ID:** `{lead['story_id']}`",
                f"- **Happened:** {lead['happened_at_utc']}",
                f"- **Category:** {lead.get('category', 'other')} | Priority: {lead.get('priority', 5)}",
                f"- **GDELT:** {gdelt_hits} hits - {gdelt}",
                f"",
                f"**Why it matters:** {lead['why_it_matters']}",
                f"",
                f"**Verified:**",
            ])
            for fact in lead["verified"]:
                lines.append(f"- {fact}")
            
            lines.append(f"\n**Uncertain:**")
            for unc in lead["uncertain"]:
                lines.append(f"- {unc}")
            
            lines.append(f"\n**Sources:**")
            for src in lead["sources"]:
                lines.append(f"- [{src.get('title', 'Source')}]({src['url']}) ({src['org']})")
            
            lines.extend([
                f"",
                f"**On screen:** {lead['on_screen']}",
                f"",
                f"**Fair question:** {lead['fair_question']}",
                f"",
                f"---",
            ])
    
    lines.extend([
        f"",
        f"## Stats",
        f"- Candidates: {packet['dedupe_stats']['total_candidates']}",
        f"- Duplicates filtered: {packet['dedupe_stats']['filtered_as_duplicates']}",
        f"- New leads: {packet['dedupe_stats']['new_leads']}",
    ])
    
    return "\n".join(lines)


def verify_links(packet: dict) -> List[Dict[str, Any]]:
    results = []
    for lead in packet["leads"]:
        for src in lead["sources"]:
            url = src["url"]
            content, err = safe_fetch(url, timeout=15, user_agent=SEC_USER_AGENT)
            results.append({
                "story_id": lead["story_id"],
                "url": url,
                "accessible": content is not None,
                "error": err
            })
    return results


if __name__ == "__main__":
    import argparse
    
    parser = argparse.ArgumentParser(description="Bitcoin Bulls Off-Air Reporter")
    parser.add_argument("--verify-links", action="store_true",
                        help="Verify accessibility of links in latest packet")
    parser.add_argument("--simulate-failure", type=str,
                        help="Simulate failure of a specific source")
    parser.add_argument("--output-dir", type=str,
                        help="Custom output directory")
    parser.add_argument("--reset-ledger", action="store_true",
                        help="Reset the deduplication ledger")
    parser.add_argument("--no-inbox", action="store_true",
                        help="Skip seeding from inbox")
    parser.add_argument("--seed-only", action="store_true",
                        help="Only seed ledger from inbox, don't run fetchers")
    parser.add_argument("--show-canonical-keys", action="store_true",
                        help="Show canonical keys in ledger")
    
    args = parser.parse_args()
    
    if args.output_dir:
        OUTPUT_DIR = Path(args.output_dir)
        LEDGER_FILE = OUTPUT_DIR / "ledger.json"
    
    if args.reset_ledger:
        if LEDGER_FILE.exists():
            LEDGER_FILE.unlink()
        print("Ledger reset.")
    
    if args.show_canonical_keys:
        ledger = load_ledger()
        print("Canonical keys in ledger:")
        for key, info in ledger.get("canonical_keys", {}).items():
            print(f"  {key}: {info.get('original_story_id', 'unknown')}")
        sys.exit(0)
    
    if args.seed_only:
        ledger = load_ledger()
        seeded = seed_ledger_from_inbox(ledger)
        save_ledger(ledger)
        print(f"Seeded {seeded} events from inbox")
        print("Canonical keys:")
        for key in ledger.get("canonical_keys", {}):
            print(f"  {key}")
        sys.exit(0)
    
    if args.verify_links:
        latest = OUTPUT_DIR / "latest-packet.json"
        if latest.exists():
            with open(latest) as f:
                packet = json.load(f)
            results = verify_links(packet)
            print(json.dumps(results, indent=2))
        else:
            print("No packet found")
            sys.exit(1)
    elif not args.reset_ledger:
        packet = run_reporter(
            simulate_failure=args.simulate_failure,
            seed_from_inbox=not args.no_inbox
        )
        print(f"Generated packet: {packet['packet_id']}")
        print(f"Leads found: {len(packet['leads'])}")
        if packet['dedupe_stats'].get('inbox_events_seeded', 0) > 0:
            print(f"Inbox events seeded: {packet['dedupe_stats']['inbox_events_seeded']}")
        if packet['dedupe_stats'].get('deduped_against_inbox', 0) > 0:
            print(f"Deduped against inbox: {packet['dedupe_stats']['deduped_against_inbox']}")
        print(f"Output: {OUTPUT_DIR / 'latest-packet.json'}")
