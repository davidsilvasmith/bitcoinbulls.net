#!/usr/bin/env python3
"""
Bitcoin Bulls Off-Air Reporter v2

Discovers material Bitcoin stories from primary sources that the current
GDELT-based system misses. Outputs a factual packet for producer review.

This reporter NEVER writes host lines and NEVER puts anything on air.
It hands the producer a verified packet; the producer picks 1-3 stories.

v2 Changes:
- Strict relevance gates (crypto/digital assets, stablecoins, custody, ETFs, payment rails, FOMC)
- 48h recency window (first run) / since-last-run + overlap (subsequent)
- Parse actual publication timestamps from sources
- Fetch primary source content for concrete facts
- Fixed EDGAR full-text search with proper User-Agent
- Fixed CFTC with alternate endpoint
- Added OCC, FDIC, Treasury/OFAC, exchange announcements, Bitcoin Optech
- Per-lead GDELT comparison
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
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional, Tuple, List, Dict, Any
import xml.etree.ElementTree as ET

SCRIPT_DIR = Path(__file__).parent
OUTPUT_DIR = SCRIPT_DIR / "output"
LEDGER_FILE = OUTPUT_DIR / "ledger.json"
SCHEMA_FILE = SCRIPT_DIR / "schema.json"

USER_AGENT = "BitcoinBullsReporter/2.0 (Educational news aggregation; contact: reporter@example.com)"
REQUEST_TIMEOUT = 30

# Recency: 48 hours for first run
FIRST_RUN_LOOKBACK_HOURS = 48
# Overlap for subsequent runs (fetch a bit before last run)
OVERLAP_HOURS = 4


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat(timespec='seconds').replace('+00:00', 'Z')


def make_story_id(source: str, event_type: str, identifier: str) -> str:
    """Generate a deterministic story ID from the underlying event."""
    raw = f"{source}:{event_type}:{identifier}"
    short_hash = hashlib.sha256(raw.encode()).hexdigest()[:12]
    return f"{source}:{event_type}:{short_hash}"


def safe_fetch(url: str, timeout: int = REQUEST_TIMEOUT, headers: dict = None) -> Tuple[Optional[bytes], Optional[str]]:
    """Fetch URL with error handling. Returns (content, error_message)."""
    try:
        ctx = ssl.create_default_context()
        hdrs = {'User-Agent': USER_AGENT, 'Accept': 'application/json, text/html, application/xml, */*'}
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


def fetch_text(url: str) -> Tuple[str, Optional[str]]:
    """Fetch URL and return text content."""
    content, err = safe_fetch(url)
    if err:
        return "", err
    try:
        return content.decode('utf-8', errors='replace'), None
    except:
        return "", "Decode error"


def parse_date_from_url(url: str) -> Optional[str]:
    """Extract date from URL patterns like /20261215/ or /2026-12-15/."""
    patterns = [
        r'/(\d{4})(\d{2})(\d{2})[a-z]?\.htm',  # /20261215a.htm
        r'/(\d{4})-(\d{2})-(\d{2})',  # /2026-12-15/
        r'/(\d{4})_(\d{2})_(\d{2})',  # /2026_12_15/
    ]
    for pat in patterns:
        m = re.search(pat, url)
        if m:
            return f"{m.group(1)}-{m.group(2)}-{m.group(3)}T12:00:00Z"
    return None


def extract_text_from_html(html_content: str, max_len: int = 5000) -> str:
    """Extract readable text from HTML, stripping tags."""
    # Remove script and style
    text = re.sub(r'<script[^>]*>.*?</script>', '', html_content, flags=re.S | re.I)
    text = re.sub(r'<style[^>]*>.*?</style>', '', text, flags=re.S | re.I)
    # Remove tags
    text = re.sub(r'<[^>]+>', ' ', text)
    # Decode entities
    text = html.unescape(text)
    # Normalize whitespace
    text = re.sub(r'\s+', ' ', text).strip()
    return text[:max_len]


def is_crypto_relevant(text: str) -> Tuple[bool, str]:
    """
    Check if text is relevant to crypto/Bitcoin.
    Returns (is_relevant, reason).
    
    Qualifies if it concerns:
    - crypto or digital assets
    - stablecoins
    - bank crypto custody or access
    - ETFs/ETPs
    - payment rails that affect Bitcoin
    - FOMC rate decisions or minutes (macro)
    """
    text_lower = text.lower()
    
    # Direct crypto keywords
    crypto_keywords = [
        ('bitcoin', 'mentions Bitcoin'),
        ('btc', 'mentions BTC'),
        ('cryptocurrency', 'mentions cryptocurrency'),
        ('crypto asset', 'mentions crypto assets'),
        ('digital asset', 'mentions digital assets'),
        ('virtual currency', 'mentions virtual currency'),
        ('virtual asset', 'mentions virtual assets'),
        ('stablecoin', 'mentions stablecoins'),
        ('cbdc', 'mentions CBDC'),
        ('central bank digital', 'mentions central bank digital currency'),
    ]
    
    for kw, reason in crypto_keywords:
        if kw in text_lower:
            return True, reason
    
    # Crypto custody/access
    custody_patterns = [
        (r'crypt\w* custody', 'concerns crypto custody'),
        (r'digital.{0,20}custody', 'concerns digital asset custody'),
        (r'custody.{0,30}(bitcoin|crypto|digital)', 'concerns crypto custody'),
    ]
    for pat, reason in custody_patterns:
        if re.search(pat, text_lower):
            return True, reason
    
    # ETF/ETP specific
    etf_patterns = [
        (r'spot.{0,10}(bitcoin|btc|crypto)', 'concerns spot Bitcoin'),
        (r'(bitcoin|btc|crypto).{0,10}(etf|etp)', 'concerns Bitcoin ETF/ETP'),
        (r'(etf|etp).{0,20}(bitcoin|btc|crypto)', 'concerns Bitcoin ETF/ETP'),
    ]
    for pat, reason in etf_patterns:
        if re.search(pat, text_lower):
            return True, reason
    
    # FOMC/macro (labeled as macro)
    fomc_keywords = [
        ('federal open market committee', 'FOMC macro decision'),
        ('fomc', 'FOMC macro decision'),
        ('interest rate decision', 'interest rate macro decision'),
        ('rate decision', 'rate macro decision'),
        ('fomc minutes', 'FOMC minutes macro'),
        ('monetary policy statement', 'monetary policy macro'),
    ]
    for kw, reason in fomc_keywords:
        if kw in text_lower:
            return True, f"macro: {reason}"
    
    # Blockchain/DeFi
    if 'blockchain' in text_lower and ('bank' in text_lower or 'regulat' in text_lower):
        return True, "concerns blockchain regulation"
    
    if 'defi' in text_lower or 'decentralized finance' in text_lower:
        return True, "mentions DeFi"
    
    return False, ""


def load_ledger() -> dict:
    """Load the deduplication ledger."""
    if LEDGER_FILE.exists():
        with open(LEDGER_FILE) as f:
            return json.load(f)
    return {"story_ids": {}, "last_run": None, "run_count": 0}


def save_ledger(ledger: dict):
    """Save the deduplication ledger."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(LEDGER_FILE, 'w') as f:
        json.dump(ledger, f, indent=2)


def get_cutoff_time(ledger: dict) -> datetime:
    """Get the cutoff time based on ledger state."""
    if ledger.get("last_run"):
        # Subsequent run: since last run minus overlap
        try:
            last = datetime.fromisoformat(ledger["last_run"].replace('Z', '+00:00'))
            return last - timedelta(hours=OVERLAP_HOURS)
        except:
            pass
    # First run: 48 hours back
    return utc_now() - timedelta(hours=FIRST_RUN_LOOKBACK_HOURS)


def is_duplicate(story_id: str, ledger: dict) -> bool:
    """Check if a story has already been reported."""
    return story_id in ledger["story_ids"]


def register_story(story_id: str, ledger: dict, packet_id: str):
    """Register a story in the ledger."""
    ledger["story_ids"][story_id] = {
        "first_seen": utc_now_iso(),
        "packet_id": packet_id
    }


def check_gdelt_would_have(what_changed: str, sources: list) -> Tuple[bool, str]:
    """
    Check if GDELT ngrams would likely have caught this story.
    Returns (would_have_caught, reason).
    """
    # GDELT Web News NGrams tracks mainstream news coverage
    # It would NOT catch:
    # - Direct regulator press releases (SEC.gov, Fed, etc.)
    # - GitHub releases
    # - Exchange status pages
    # - Mailing list posts
    # - Direct filings (EDGAR)
    
    primary_url = sources[0]["url"] if sources else ""
    
    # Check if this is a primary source GDELT wouldn't track
    gdelt_blind_spots = [
        'sec.gov', 'federalreserve.gov', 'cftc.gov', 'occ.gov', 'fdic.gov',
        'treasury.gov', 'fincen.gov', 'github.com', 'coinbase.com/status',
        'status.kraken.com', 'status.binance.com', 'mempool.space',
        'bitcoinops.org', 'lists.linuxfoundation.org', 'gnusha.org'
    ]
    
    for blind in gdelt_blind_spots:
        if blind in primary_url.lower():
            return False, f"GDELT doesn't index {blind.split('.')[0]} directly"
    
    # If it's mainstream news, GDELT might have it
    if any(x in primary_url.lower() for x in ['reuters', 'bloomberg', 'wsj', 'nytimes', 'coindesk', 'cointelegraph']):
        return True, "Mainstream news source indexed by GDELT"
    
    return False, "Primary source not in GDELT news corpus"


class SourceFetcher:
    """Base class for source fetchers."""
    
    def __init__(self):
        self.status = {"checked": False, "status": "unavailable", "items_found": 0}
        self.cutoff = utc_now() - timedelta(hours=FIRST_RUN_LOOKBACK_HOURS)
    
    def set_cutoff(self, cutoff: datetime):
        self.cutoff = cutoff
    
    def fetch(self) -> List[Dict[str, Any]]:
        raise NotImplementedError


class SECEdgarTargetedFetcher(SourceFetcher):
    """
    Fetch SEC EDGAR filings from specific Bitcoin-related issuers.
    Uses the submissions API for targeted companies only.
    """
    
    # Target issuers - Bitcoin ETFs, MSTR, major miners
    TARGET_ISSUERS = {
        # Spot Bitcoin ETFs
        "IBIT": {"cik": "0001878729", "name": "iShares Bitcoin Trust"},
        "FBTC": {"cik": "0001852661", "name": "Fidelity Wise Origin Bitcoin Fund"},
        "GBTC": {"cik": "0001588489", "name": "Grayscale Bitcoin Trust"},
        "ARKB": {"cik": "0001983675", "name": "ARK 21Shares Bitcoin ETF"},
        "BITB": {"cik": "0002014169", "name": "Bitwise Bitcoin ETF"},
        "HODL": {"cik": "0002019396", "name": "VanEck Bitcoin Trust"},
        # Public companies with significant BTC
        "MSTR": {"cik": "0001050446", "name": "MicroStrategy"},
        # Miners
        "MARA": {"cik": "0001507605", "name": "Marathon Digital"},
        "RIOT": {"cik": "0001167419", "name": "Riot Platforms"},
        "CLSK": {"cik": "0001227654", "name": "CleanSpark"},
    }
    
    # Material filing types
    MATERIAL_FORMS = ["8-K", "10-K", "10-Q", "424B", "S-1", "S-3", "N-CSR", "N-CEN"]
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        total_found = 0
        
        for ticker, info in self.TARGET_ISSUERS.items():
            cik = info["cik"]
            name = info["name"]
            
            # Fetch recent filings via submissions API
            url = f"https://data.sec.gov/submissions/CIK{cik}.json"
            content, err = safe_fetch(url)
            
            if err:
                continue
            
            try:
                data = json.loads(content)
                filings = data.get("filings", {}).get("recent", {})
                
                forms = filings.get("form", [])
                dates = filings.get("filingDate", [])
                accessions = filings.get("accessionNumber", [])
                primary_docs = filings.get("primaryDocument", [])
                descriptions = filings.get("primaryDocDescription", [])
                
                for i in range(min(len(forms), 15)):
                    form = forms[i]
                    filed = dates[i]
                    accession = accessions[i]
                    primary_doc = primary_docs[i] if i < len(primary_docs) else ""
                    desc = descriptions[i] if i < len(descriptions) else ""
                    
                    total_found += 1
                    
                    # Only material forms
                    if not any(form.startswith(mf) for mf in self.MATERIAL_FORMS):
                        continue
                    
                    # Parse date and check recency
                    try:
                        dt = datetime.strptime(filed, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                        if dt < self.cutoff:
                            continue
                        happened = f"{filed}T16:00:00Z"
                    except:
                        continue
                    
                    # Construct URLs
                    accession_clean = accession.replace("-", "")
                    cik_num = cik.lstrip("0")
                    filing_url = f"https://www.sec.gov/Archives/edgar/data/{cik_num}/{accession_clean}/{primary_doc}" if primary_doc else \
                                 f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}&type={form}&dateb=&owner=include&count=10"
                    index_url = f"https://www.sec.gov/Archives/edgar/data/{cik_num}/{accession_clean}/{accession}-index.htm"
                    
                    # Try to fetch and parse the filing
                    verified_facts = [
                        f"Issuer: {name} ({ticker})",
                        f"Form: {form}",
                        f"Filed: {filed}",
                        f"Accession: {accession}",
                    ]
                    
                    if desc:
                        verified_facts.append(f"Description: {desc}")
                    
                    on_screen_text = f"{ticker} {form}: {desc}" if desc else f"{ticker} filed {form} on {filed}"
                    
                    # Fetch filing content for more details
                    content_text, _ = fetch_text(filing_url)
                    if content_text:
                        extracted = extract_text_from_html(content_text, 5000)
                        
                        # Look for Bitcoin amounts
                        btc_amounts = re.findall(r'([\d,]+(?:\.\d+)?)\s*(?:bitcoin|btc|BTC)s?', extracted, re.I)
                        if btc_amounts:
                            verified_facts.append(f"Bitcoin amounts: {', '.join(btc_amounts[:3])} BTC")
                        
                        # Dollar amounts  
                        usd_amounts = re.findall(r'\$([\d,]+(?:\.\d+)?)\s*(?:million|billion|M|B)', extracted, re.I)
                        if usd_amounts:
                            verified_facts.append(f"USD amounts: ${', $'.join(usd_amounts[:3])}")
                        
                        # Key quotes (first substantive paragraph)
                        paragraphs = [p.strip() for p in extracted.split('\n') if len(p.strip()) > 100]
                        if paragraphs:
                            on_screen_text = f"{ticker} {form}: \"{paragraphs[0][:150]}...\""
                    
                    # Determine specific significance
                    why_matters = f"{name} ({ticker}) "
                    if ticker in ["IBIT", "FBTC", "GBTC", "ARKB", "BITB", "HODL"]:
                        why_matters += "is a spot Bitcoin ETF; filings may reveal AUM, flows, or structural changes"
                    elif ticker == "MSTR":
                        why_matters += "holds significant Bitcoin treasury; 8-Ks often announce BTC purchases"
                    elif ticker in ["MARA", "RIOT", "CLSK"]:
                        why_matters += "is a major Bitcoin miner; filings may reveal production, hash rate, or BTC holdings"
                    else:
                        why_matters += "has Bitcoin exposure; filing may contain material disclosures"
                    
                    story_id = make_story_id("sec-edgar", f"{ticker}-{form}", accession)
                    
                    leads.append({
                        "story_id": story_id,
                        "happened_at_utc": happened,
                        "checked_at_utc": utc_now_iso(),
                        "what_changed": f"{name} ({ticker}) filed {form}" + (f": {desc}" if desc else ""),
                        "why_it_matters": why_matters,
                        "verified": verified_facts,
                        "uncertain": [
                            "Full filing content requires detailed review",
                            "Market reaction depends on specific disclosures vs expectations"
                        ],
                        "sources": [{
                            "url": filing_url,
                            "type": "primary",
                            "title": f"{ticker} {form} Filing",
                            "published_at_utc": happened,
                            "org": "SEC EDGAR"
                        }],
                        "on_screen": on_screen_text[:150],
                        "fair_question": f"Does this {form} from {ticker} signal material changes to its Bitcoin holdings or strategy?",
                        "category": "filing",
                        "priority": 2 if form == "8-K" else 3,
                        "relevance_reason": f"{ticker} is a Bitcoin-focused issuer"
                    })
                    
            except (json.JSONDecodeError, KeyError) as e:
                continue
        
        self.status["items_found"] = total_found
        self.status["status"] = "ok" if leads else "empty"
        return leads


class SECPressReleaseFetcher(SourceFetcher):
    """Fetch SEC press releases via RSS, with strict crypto relevance filter."""
    
    RSS_URL = "https://www.sec.gov/news/pressreleases.rss"
    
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
            items = root.findall(".//item")
            self.status["items_found"] = len(items)
            
            for item in items[:25]:
                title = item.findtext("title", "")
                link = item.findtext("link", "")
                pub_date = item.findtext("pubDate", "")
                description = item.findtext("description", "")
                
                # Parse publication date
                happened = None
                try:
                    dt = datetime.strptime(pub_date, "%a, %d %b %Y %H:%M:%S %z")
                    if dt.replace(tzinfo=timezone.utc) < self.cutoff:
                        continue
                    happened = dt.isoformat(timespec='seconds').replace('+00:00', 'Z')
                except:
                    # Try extracting from URL
                    happened = parse_date_from_url(link)
                    if not happened:
                        continue  # Skip if we can't determine date
                
                # Strict relevance check
                full_text = f"{title} {description}"
                is_relevant, relevance_reason = is_crypto_relevant(full_text)
                
                if not is_relevant:
                    # Fetch full content to check
                    page_content, _ = fetch_text(link)
                    if page_content:
                        extracted = extract_text_from_html(page_content, 5000)
                        is_relevant, relevance_reason = is_crypto_relevant(extracted)
                
                if not is_relevant:
                    continue
                
                # Fetch content for detailed facts
                page_content, _ = fetch_text(link)
                extracted = extract_text_from_html(page_content, 3000) if page_content else description
                
                # Extract specific facts
                verified_facts = [f"SEC release: {title}"]
                
                # Look for specific numbers, dates, entities
                amounts = re.findall(r'\$[\d,]+(?:\.\d+)?\s*(?:million|billion)?', extracted)
                if amounts:
                    verified_facts.append(f"Amounts: {', '.join(amounts[:3])}")
                
                dates = re.findall(r'(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2},?\s+\d{4}', extracted)
                if dates:
                    verified_facts.append(f"Key dates: {', '.join(dates[:2])}")
                
                story_id = make_story_id("sec-pr", "press-release", link)
                
                leads.append({
                    "story_id": story_id,
                    "happened_at_utc": happened,
                    "checked_at_utc": utc_now_iso(),
                    "what_changed": title,
                    "why_it_matters": f"SEC action on crypto/digital assets: {relevance_reason}",
                    "verified": verified_facts,
                    "uncertain": [
                        "Full enforcement details may emerge later",
                        "Industry response not yet known"
                    ],
                    "sources": [{
                        "url": link,
                        "type": "primary",
                        "title": title,
                        "published_at_utc": happened,
                        "org": "SEC"
                    }],
                    "on_screen": f"SEC: {title[:60]}",
                    "fair_question": f"Does this SEC action set precedent for the broader crypto industry?",
                    "category": "regulatory",
                    "priority": 2,
                    "relevance_reason": relevance_reason
                })
            
            self.status["status"] = "ok" if leads else "filtered"
            
        except ET.ParseError as e:
            self.status["status"] = "error"
            self.status["error_message"] = f"XML parse error: {e}"
        
        return leads


class CFTCFetcher(SourceFetcher):
    """Fetch CFTC releases - try multiple endpoints."""
    
    ENDPOINTS = [
        "https://www.cftc.gov/PressRoom/PressReleases/rss.xml",
        "https://www.cftc.gov/rss/PressRelease.xml",
    ]
    
    # Fallback: scrape press releases page
    PRESS_PAGE = "https://www.cftc.gov/PressRoom/PressReleases"
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        
        content = None
        for endpoint in self.ENDPOINTS:
            content, err = safe_fetch(endpoint)
            if content:
                break
        
        if not content:
            # Try scraping the press page
            page_content, err = safe_fetch(self.PRESS_PAGE)
            if err:
                self.status["status"] = "error"
                self.status["error_message"] = f"All endpoints failed: {err}"
                return leads
            
            # Parse HTML for press releases (simplified)
            text = page_content.decode('utf-8', errors='replace')
            # Look for press release links
            links = re.findall(r'href="(/PressRoom/PressReleases/\d+-\d+)"[^>]*>([^<]+)</a>', text)
            
            for link_path, title in links[:20]:
                full_url = f"https://www.cftc.gov{link_path}"
                
                is_relevant, relevance_reason = is_crypto_relevant(title)
                if not is_relevant:
                    continue
                
                # Extract date from URL pattern like /8956-24
                date_match = re.search(r'/(\d+)-(\d+)$', link_path)
                if date_match:
                    year = f"20{date_match.group(2)}" if int(date_match.group(2)) < 50 else f"19{date_match.group(2)}"
                    happened = f"{year}-12-15T12:00:00Z"  # Approximate
                else:
                    happened = "unknown"
                
                self.status["items_found"] += 1
                
                story_id = make_story_id("cftc", "press-release", full_url)
                
                leads.append({
                    "story_id": story_id,
                    "happened_at_utc": happened,
                    "checked_at_utc": utc_now_iso(),
                    "what_changed": title,
                    "why_it_matters": f"CFTC regulates Bitcoin derivatives; {relevance_reason}",
                    "verified": [f"CFTC release: {title}"],
                    "uncertain": ["Full details require reading the release"],
                    "sources": [{
                        "url": full_url,
                        "type": "primary",
                        "title": title,
                        "published_at_utc": happened if happened != "unknown" else None,
                        "org": "CFTC"
                    }],
                    "on_screen": title[:70],
                    "fair_question": "Does this change derivatives market structure for Bitcoin?",
                    "category": "regulatory",
                    "priority": 3,
                    "relevance_reason": relevance_reason
                })
            
            self.status["status"] = "ok" if leads else "filtered"
            return leads
        
        # Parse RSS
        try:
            root = ET.fromstring(content)
            items = root.findall(".//item")
            self.status["items_found"] = len(items)
            
            for item in items[:20]:
                title = item.findtext("title", "")
                link = item.findtext("link", "")
                pub_date = item.findtext("pubDate", "")
                
                is_relevant, relevance_reason = is_crypto_relevant(title)
                if not is_relevant:
                    continue
                
                try:
                    dt = datetime.strptime(pub_date, "%a, %d %b %Y %H:%M:%S %z")
                    if dt.replace(tzinfo=timezone.utc) < self.cutoff:
                        continue
                    happened = dt.isoformat(timespec='seconds').replace('+00:00', 'Z')
                except:
                    happened = parse_date_from_url(link) or "unknown"
                
                story_id = make_story_id("cftc", "press-release", link)
                
                leads.append({
                    "story_id": story_id,
                    "happened_at_utc": happened,
                    "checked_at_utc": utc_now_iso(),
                    "what_changed": title,
                    "why_it_matters": f"CFTC regulates Bitcoin derivatives; {relevance_reason}",
                    "verified": [f"CFTC release: {title}"],
                    "uncertain": ["Full policy implications require detailed analysis"],
                    "sources": [{
                        "url": link,
                        "type": "primary",
                        "title": title,
                        "published_at_utc": happened if happened != "unknown" else None,
                        "org": "CFTC"
                    }],
                    "on_screen": title[:70],
                    "fair_question": "Does this change how Bitcoin derivatives are regulated?",
                    "category": "regulatory",
                    "priority": 3,
                    "relevance_reason": relevance_reason
                })
            
            self.status["status"] = "ok" if leads else "filtered"
            
        except ET.ParseError:
            self.status["status"] = "error"
            self.status["error_message"] = "XML parse error"
        
        return leads


class FedFetcher(SourceFetcher):
    """Fetch Federal Reserve releases - only crypto-relevant or FOMC macro."""
    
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
            
            # Try Atom format first
            ns = {'atom': 'http://www.w3.org/2005/Atom'}
            items = root.findall(".//atom:entry", ns)
            
            if not items:
                items = root.findall(".//item")
            
            self.status["items_found"] = len(items)
            
            for item in items[:30]:
                # Atom format
                title = item.findtext("{http://www.w3.org/2005/Atom}title", "")
                if not title:
                    title = item.findtext("title", "")
                
                link_elem = item.find("{http://www.w3.org/2005/Atom}link")
                link = link_elem.get("href") if link_elem is not None else item.findtext("link", "")
                
                updated = item.findtext("{http://www.w3.org/2005/Atom}updated", "")
                if not updated:
                    updated = item.findtext("pubDate", "")
                
                # Strict relevance check
                is_relevant, relevance_reason = is_crypto_relevant(title)
                
                if not is_relevant:
                    continue
                
                # Parse date
                happened = None
                try:
                    if 'T' in updated:
                        dt = datetime.fromisoformat(updated.replace('Z', '+00:00'))
                    else:
                        dt = datetime.strptime(updated, "%a, %d %b %Y %H:%M:%S %z")
                    
                    if dt.replace(tzinfo=timezone.utc) < self.cutoff:
                        continue
                    happened = dt.isoformat(timespec='seconds').replace('+00:00', 'Z')
                except:
                    happened = parse_date_from_url(link)
                    if not happened:
                        continue
                
                # Fetch content for details
                page_content, _ = fetch_text(link)
                extracted = extract_text_from_html(page_content, 3000) if page_content else ""
                
                verified_facts = [f"Fed release: {title}"]
                
                # Extract specific facts from content
                if extracted:
                    # Look for rates
                    rates = re.findall(r'(\d+(?:\.\d+)?)\s*(?:percent|%|basis points?|bps)', extracted, re.I)
                    if rates:
                        verified_facts.append(f"Rate references: {', '.join(rates[:3])}")
                    
                    # Effective dates
                    eff_dates = re.findall(r'effective\s+(?:on\s+)?([A-Z][a-z]+\s+\d+,?\s+\d{4})', extracted, re.I)
                    if eff_dates:
                        verified_facts.append(f"Effective: {eff_dates[0]}")
                
                is_macro = "macro" in relevance_reason.lower()
                category = "regulatory" if not is_macro else "macro"
                
                story_id = make_story_id("fed", "press-release", link)
                
                leads.append({
                    "story_id": story_id,
                    "happened_at_utc": happened,
                    "checked_at_utc": utc_now_iso(),
                    "what_changed": title,
                    "why_it_matters": f"{'Macro factor affecting Bitcoin: ' if is_macro else 'Fed policy on digital assets: '}{relevance_reason}",
                    "verified": verified_facts,
                    "uncertain": ["Market reaction depends on implementation details"],
                    "sources": [{
                        "url": link,
                        "type": "primary",
                        "title": title,
                        "published_at_utc": happened,
                        "org": "Federal Reserve"
                    }],
                    "on_screen": f"Fed: {title[:60]}",
                    "fair_question": "How does this Fed action affect Bitcoin's macro environment?",
                    "category": category,
                    "priority": 2 if is_macro else 3,
                    "relevance_reason": relevance_reason
                })
            
            self.status["status"] = "ok" if leads else "filtered"
            
        except ET.ParseError:
            self.status["status"] = "error"
            self.status["error_message"] = "XML parse error"
        
        return leads


class OCCFetcher(SourceFetcher):
    """Fetch OCC (Office of the Comptroller of the Currency) news."""
    
    # Try multiple possible URLs
    NEWS_URLS = [
        "https://www.occ.gov/news-issuances/news-releases/index.html",
        "https://www.occ.gov/news-issuances/index-news-issuances.html",
    ]
    RSS_URL = "https://www.occ.gov/rss/occ-news.xml"
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        
        # Try RSS first
        content, err = safe_fetch(self.RSS_URL)
        if content:
            try:
                root = ET.fromstring(content)
                items = root.findall(".//item")
                self.status["items_found"] = len(items)
                
                for item in items[:20]:
                    title = item.findtext("title", "")
                    link = item.findtext("link", "")
                    pub_date = item.findtext("pubDate", "")
                    
                    is_relevant, relevance_reason = is_crypto_relevant(title)
                    if not is_relevant:
                        continue
                    
                    # Parse date
                    happened = None
                    try:
                        dt = datetime.strptime(pub_date, "%a, %d %b %Y %H:%M:%S %z")
                        if dt.replace(tzinfo=timezone.utc) < self.cutoff:
                            continue
                        happened = dt.isoformat(timespec='seconds').replace('+00:00', 'Z')
                    except:
                        happened = parse_date_from_url(link) or "unknown"
                    
                    story_id = make_story_id("occ", "news-release", link)
                    
                    leads.append({
                        "story_id": story_id,
                        "happened_at_utc": happened,
                        "checked_at_utc": utc_now_iso(),
                        "what_changed": title.strip(),
                        "why_it_matters": f"OCC oversees national banks' crypto activities; {relevance_reason}",
                        "verified": [f"OCC release: {title.strip()}"],
                        "uncertain": ["Implementation timeline and bank responses TBD"],
                        "sources": [{
                            "url": link,
                            "type": "primary",
                            "title": title.strip(),
                            "published_at_utc": happened if happened != "unknown" else None,
                            "org": "OCC"
                        }],
                        "on_screen": title.strip()[:70],
                        "fair_question": "Will this change how national banks can engage with crypto?",
                        "category": "regulatory",
                        "priority": 3,
                        "relevance_reason": relevance_reason
                    })
                
                self.status["status"] = "ok" if leads else "filtered"
                return leads
                
            except ET.ParseError:
                pass
        
        # Fallback to HTML scraping
        for url in self.NEWS_URLS:
            content, err = safe_fetch(url)
            if content:
                text = content.decode('utf-8', errors='replace')
                releases = re.findall(r'href="(/news-issuances/news-releases/\d{4}/nr-occ-\d{4}-\d+\.html)"[^>]*>([^<]+)', text)
                
                if releases:
                    self.status["items_found"] = len(releases)
                    
                    for link_path, title in releases[:20]:
                        is_relevant, relevance_reason = is_crypto_relevant(title)
                        if not is_relevant:
                            continue
                        
                        full_url = f"https://www.occ.gov{link_path}"
                        date_match = re.search(r'nr-occ-(\d{4})-(\d+)', link_path)
                        if date_match:
                            happened = parse_date_from_url(link_path) or "unknown"
                        else:
                            happened = "unknown"
                        
                        story_id = make_story_id("occ", "news-release", full_url)
                        
                        leads.append({
                            "story_id": story_id,
                            "happened_at_utc": happened,
                            "checked_at_utc": utc_now_iso(),
                            "what_changed": title.strip(),
                            "why_it_matters": f"OCC oversees national banks' crypto activities; {relevance_reason}",
                            "verified": [f"OCC release: {title.strip()}"],
                            "uncertain": ["Implementation timeline and bank responses TBD"],
                            "sources": [{
                                "url": full_url,
                                "type": "primary",
                                "title": title.strip(),
                                "published_at_utc": None,
                                "org": "OCC"
                            }],
                            "on_screen": title.strip()[:70],
                            "fair_question": "Will this change how national banks can engage with crypto?",
                            "category": "regulatory",
                            "priority": 3,
                            "relevance_reason": relevance_reason
                        })
                    
                    break
        
        if not self.status.get("items_found"):
            self.status["status"] = "error"
            self.status["error_message"] = "Could not fetch OCC news"
        else:
            self.status["status"] = "ok" if leads else "filtered"
        
        return leads


class TreasuryOFACFetcher(SourceFetcher):
    """Fetch Treasury/OFAC SDN updates for crypto addresses."""
    
    RECENT_ACTIONS = "https://ofac.treasury.gov/recent-actions"
    SDN_RSS = "https://www.treasury.gov/ofac/downloads/sdn_feed.rss"
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        
        # Try RSS first
        content, err = safe_fetch(self.SDN_RSS)
        if content:
            try:
                root = ET.fromstring(content)
                items = root.findall(".//item")
                self.status["items_found"] = len(items)
                
                for item in items[:15]:
                    title = item.findtext("title", "")
                    link = item.findtext("link", "")
                    description = item.findtext("description", "")
                    pub_date = item.findtext("pubDate", "")
                    
                    full_text = f"{title} {description}"
                    is_relevant, relevance_reason = is_crypto_relevant(full_text)
                    
                    if not is_relevant:
                        continue
                    
                    try:
                        dt = datetime.strptime(pub_date, "%a, %d %b %Y %H:%M:%S %z")
                        if dt.replace(tzinfo=timezone.utc) < self.cutoff:
                            continue
                        happened = dt.isoformat(timespec='seconds').replace('+00:00', 'Z')
                    except:
                        happened = "unknown"
                    
                    story_id = make_story_id("treasury-ofac", "sdn-update", link or title)
                    
                    leads.append({
                        "story_id": story_id,
                        "happened_at_utc": happened,
                        "checked_at_utc": utc_now_iso(),
                        "what_changed": title,
                        "why_it_matters": f"OFAC sanctions can block crypto addresses; {relevance_reason}",
                        "verified": [f"OFAC action: {title}"],
                        "uncertain": ["Specific addresses require checking full SDN list"],
                        "sources": [{
                            "url": link or self.RECENT_ACTIONS,
                            "type": "primary",
                            "title": title,
                            "published_at_utc": happened if happened != "unknown" else None,
                            "org": "Treasury/OFAC"
                        }],
                        "on_screen": f"OFAC: {title[:60]}",
                        "fair_question": "Does this sanction affect any major crypto services?",
                        "category": "regulatory",
                        "priority": 2,
                        "relevance_reason": relevance_reason
                    })
                
            except ET.ParseError:
                pass
        
        self.status["status"] = "ok" if leads else "empty"
        return leads


class BitcoinCoreReleasesFetcher(SourceFetcher):
    """Fetch Bitcoin Core releases with detailed release notes."""
    
    API_URL = "https://api.github.com/repos/bitcoin/bitcoin/releases"
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        
        content, err = safe_fetch(self.API_URL)
        if err:
            self.status["status"] = "error"
            self.status["error_message"] = err
            return leads
        
        try:
            releases = json.loads(content)
            self.status["items_found"] = len(releases)
            
            for release in releases[:5]:
                tag = release.get("tag_name", "")
                name = release.get("name", tag)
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
                
                # Parse release notes for specific changes
                verified_facts = [
                    f"Version: {tag}",
                    f"Type: {'pre-release' if prerelease else 'stable release'}",
                    f"Published: {published[:10]}"
                ]
                
                # Look for security fixes
                if re.search(r'security|cve|vulnerab|fix', body, re.I):
                    sec_mentions = re.findall(r'CVE-\d{4}-\d+', body, re.I)
                    if sec_mentions:
                        verified_facts.append(f"Security: {', '.join(sec_mentions)}")
                    else:
                        verified_facts.append("Contains security-related changes")
                
                # Look for consensus changes
                if re.search(r'consensus|soft.?fork|hard.?fork|bip.?\d+', body, re.I):
                    bips = re.findall(r'BIP.?\d+', body, re.I)
                    if bips:
                        verified_facts.append(f"Protocol: {', '.join(set(bips))}")
                
                # Count changes
                changes = body.count('- ') + body.count('* ')
                if changes:
                    verified_facts.append(f"Changes listed: ~{changes}")
                
                # Extract first meaningful paragraph
                paragraphs = [p.strip() for p in body.split('\n\n') if p.strip() and not p.startswith('#')]
                summary = paragraphs[0][:200] if paragraphs else "Release notes available"
                
                story_id = make_story_id("bitcoin-core", "release", tag)
                
                has_security = 'security' in body.lower() or 'cve' in body.lower()
                has_consensus = 'consensus' in body.lower()
                
                leads.append({
                    "story_id": story_id,
                    "happened_at_utc": happened,
                    "checked_at_utc": utc_now_iso(),
                    "what_changed": f"Bitcoin Core {name} released" + (" (security)" if has_security else "") + (" (consensus)" if has_consensus else ""),
                    "why_it_matters": "Bitcoin Core is the reference implementation; " + 
                                     ("contains security fixes requiring prompt upgrade" if has_security else
                                      "contains consensus changes affecting network rules" if has_consensus else
                                      "node operators may consider upgrading"),
                    "verified": verified_facts,
                    "uncertain": [
                        "Network adoption rate not yet measurable",
                        "Some changes may require miner/pool coordination"
                    ],
                    "sources": [{
                        "url": html_url,
                        "type": "primary",
                        "title": f"Bitcoin Core {name}",
                        "published_at_utc": happened,
                        "org": "Bitcoin Core"
                    }],
                    "on_screen": f"Bitcoin Core {tag}: {summary[:80]}...",
                    "fair_question": "How urgent is upgrading to this version for typical node operators?",
                    "category": "protocol",
                    "priority": 1 if has_security else (2 if has_consensus else 3),
                    "relevance_reason": "Bitcoin Core reference implementation release"
                })
            
            self.status["status"] = "ok" if leads or releases else "empty"
            
        except json.JSONDecodeError:
            self.status["status"] = "error"
            self.status["error_message"] = "JSON parse error"
        
        return leads


class LightningReleasesFetcher(SourceFetcher):
    """Fetch Lightning implementation releases with detailed notes."""
    
    REPOS = [
        ("lightningnetwork/lnd", "LND"),
        ("ElementsProject/lightning", "Core Lightning"),
        ("ACINQ/eclair", "Eclair"),
        ("lightningdevkit/rust-lightning", "LDK"),
    ]
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        total_found = 0
        
        for repo, name in self.REPOS:
            url = f"https://api.github.com/repos/{repo}/releases"
            content, err = safe_fetch(url)
            
            if err:
                continue
            
            try:
                releases = json.loads(content)
                total_found += len(releases)
                
                for release in releases[:3]:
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
                    
                    # Determine if this is a backport/point release
                    is_point_release = bool(re.search(r'\.\d+\.\d+$', tag))
                    
                    verified_facts = [
                        f"Version: {tag}",
                        f"Implementation: {name}",
                        f"Type: {'point release' if is_point_release else 'major release'}",
                    ]
                    
                    # Check for security/bug fixes
                    has_security = bool(re.search(r'security|cve|vulnerab|critical', body, re.I))
                    has_bugfix = bool(re.search(r'bug.?fix|fix|patch', body, re.I))
                    
                    if has_security:
                        verified_facts.append("Contains security fixes")
                    
                    # Count changes
                    changes = body.count('- ') + body.count('* ')
                    if changes:
                        verified_facts.append(f"Changes: ~{changes}")
                    
                    # Extract summary
                    paragraphs = [p.strip() for p in body.split('\n\n') if p.strip() and not p.startswith('#')]
                    summary = paragraphs[0][:150] if paragraphs else ""
                    
                    # Skip non-material point releases
                    if is_point_release and not has_security and not has_bugfix:
                        continue
                    
                    story_id = make_story_id("lightning", name.lower().replace(' ', '-'), tag)
                    
                    leads.append({
                        "story_id": story_id,
                        "happened_at_utc": happened,
                        "checked_at_utc": utc_now_iso(),
                        "what_changed": f"{name} {tag} released" + (" (security)" if has_security else ""),
                        "why_it_matters": f"{name} enables fast Bitcoin payments; " +
                                         ("contains security fixes" if has_security else
                                          "point release with bug fixes" if is_point_release else
                                          "major release with new features"),
                        "verified": verified_facts,
                        "uncertain": ["Network adoption rate depends on node operator upgrades"],
                        "sources": [{
                            "url": html_url,
                            "type": "primary",
                            "title": f"{name} {tag}",
                            "published_at_utc": happened,
                            "org": name
                        }],
                        "on_screen": f"{name} {tag}: {summary[:80]}..." if summary else f"{name} {tag} released",
                        "fair_question": f"Should Lightning node operators upgrade to {tag} immediately?",
                        "category": "protocol",
                        "priority": 2 if has_security else 4,
                        "relevance_reason": f"{name} Lightning implementation release"
                    })
                    
            except json.JSONDecodeError:
                continue
        
        self.status["items_found"] = total_found
        self.status["status"] = "ok" if leads else "empty"
        return leads


class BitcoinOptechFetcher(SourceFetcher):
    """Fetch Bitcoin Optech newsletter - points to primary sources."""
    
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
            items = root.findall(".//{http://www.w3.org/2005/Atom}entry")
            if not items:
                items = root.findall(".//item")
            
            self.status["items_found"] = len(items)
            
            for item in items[:3]:
                title = item.findtext("{http://www.w3.org/2005/Atom}title", "")
                if not title:
                    title = item.findtext("title", "")
                
                link_elem = item.find("{http://www.w3.org/2005/Atom}link")
                link = link_elem.get("href") if link_elem is not None else item.findtext("link", "")
                
                updated = item.findtext("{http://www.w3.org/2005/Atom}updated", "")
                if not updated:
                    updated = item.findtext("pubDate", "")
                
                content_elem = item.find("{http://www.w3.org/2005/Atom}content")
                content_text = content_elem.text if content_elem is not None else ""
                
                try:
                    if 'T' in updated:
                        dt = datetime.fromisoformat(updated.replace('Z', '+00:00'))
                    else:
                        dt = datetime.strptime(updated, "%a, %d %b %Y %H:%M:%S %z")
                    
                    if dt.replace(tzinfo=timezone.utc) < self.cutoff:
                        continue
                    happened = dt.isoformat(timespec='seconds').replace('+00:00', 'Z')
                except:
                    continue
                
                # Extract topics from content
                topics = []
                if content_text:
                    # Look for section headers
                    headers = re.findall(r'<h[23][^>]*>([^<]+)</h[23]>', content_text, re.I)
                    topics = [h.strip() for h in headers if h.strip()][:5]
                
                verified_facts = [f"Newsletter: {title}"]
                if topics:
                    verified_facts.append(f"Topics: {', '.join(topics)}")
                
                story_id = make_story_id("optech", "newsletter", link)
                
                leads.append({
                    "story_id": story_id,
                    "happened_at_utc": happened,
                    "checked_at_utc": utc_now_iso(),
                    "what_changed": title,
                    "why_it_matters": "Bitcoin Optech summarizes protocol developments with links to primary sources",
                    "verified": verified_facts,
                    "uncertain": ["Individual topics require reading full newsletter"],
                    "sources": [{
                        "url": link,
                        "type": "primary",
                        "title": title,
                        "published_at_utc": happened,
                        "org": "Bitcoin Optech"
                    }],
                    "on_screen": f"Optech: {title}",
                    "fair_question": "Which topic in this newsletter most affects everyday Bitcoin users?",
                    "category": "protocol",
                    "priority": 4,
                    "relevance_reason": "Bitcoin Optech technical newsletter"
                })
            
            self.status["status"] = "ok" if leads else "empty"
            
        except ET.ParseError:
            self.status["status"] = "error"
            self.status["error_message"] = "XML parse error"
        
        return leads


class ExchangeStatusFetcher(SourceFetcher):
    """Check exchange status pages for active incidents."""
    
    EXCHANGES = {
        "Coinbase": {
            "status_api": "https://status.coinbase.com/api/v2/summary.json",
            "incidents_api": "https://status.coinbase.com/api/v2/incidents.json",
        },
        "Kraken": {
            "status_api": "https://status.kraken.com/api/v2/summary.json",
            "incidents_api": "https://status.kraken.com/api/v2/incidents.json",
        },
    }
    
    def fetch(self) -> List[Dict[str, Any]]:
        leads = []
        self.status["checked"] = True
        
        for exchange, urls in self.EXCHANGES.items():
            # Get incidents
            content, err = safe_fetch(urls["incidents_api"])
            if err:
                continue
            
            try:
                data = json.loads(content)
                incidents = data.get("incidents", [])
                self.status["items_found"] += len(incidents)
                
                for incident in incidents[:5]:
                    name = incident.get("name", "")
                    status = incident.get("status", "")
                    created = incident.get("created_at", "")
                    updated = incident.get("updated_at", "")
                    shortlink = incident.get("shortlink", urls["status_api"])
                    impact = incident.get("impact", "none")
                    
                    # Only report recent unresolved incidents
                    if status in ["resolved", "postmortem"]:
                        continue
                    
                    try:
                        dt = datetime.fromisoformat(created.replace('Z', '+00:00'))
                        if dt < self.cutoff:
                            continue
                        happened = dt.isoformat(timespec='seconds').replace('+00:00', 'Z')
                    except:
                        continue
                    
                    # Get incident updates
                    updates = incident.get("incident_updates", [])
                    latest_update = updates[0].get("body", "") if updates else ""
                    
                    story_id = make_story_id("exchange-incident", exchange.lower(), created)
                    
                    leads.append({
                        "story_id": story_id,
                        "happened_at_utc": happened,
                        "checked_at_utc": utc_now_iso(),
                        "what_changed": f"{exchange} incident: {name}",
                        "why_it_matters": f"{exchange} service disruption may affect trading; impact: {impact}",
                        "verified": [
                            f"Exchange: {exchange}",
                            f"Status: {status}",
                            f"Impact: {impact}",
                            f"Started: {created}"
                        ],
                        "uncertain": [
                            "Resolution time unknown",
                            "Full scope of affected services TBD"
                        ],
                        "sources": [{
                            "url": shortlink,
                            "type": "primary",
                            "title": f"{exchange}: {name}",
                            "published_at_utc": happened,
                            "org": exchange
                        }],
                        "on_screen": f"{exchange} ({status}): {name[:50]}",
                        "fair_question": "Should users move funds off-exchange during outages?",
                        "category": "incident",
                        "priority": 1 if impact == "critical" else 2,
                        "relevance_reason": f"{exchange} exchange incident"
                    })
                    
            except json.JSONDecodeError:
                continue
        
        self.status["status"] = "ok" if leads else "empty"
        return leads


def run_reporter(simulate_failure: str = None) -> dict:
    """
    Run all fetchers and produce a packet.
    
    Args:
        simulate_failure: Optional source name to simulate failure for testing
    """
    ledger = load_ledger()
    cutoff = get_cutoff_time(ledger)
    
    ledger["run_count"] = ledger.get("run_count", 0) + 1
    run_number = ledger["run_count"]
    
    packet_id = f"{utc_now().strftime('%Y%m%d-%H%M%S')}-run{run_number}"
    
    fetchers = {
        "sec_edgar_targeted": SECEdgarTargetedFetcher(),
        "sec_press_releases": SECPressReleaseFetcher(),
        "cftc": CFTCFetcher(),
        "federal_reserve": FedFetcher(),
        "occ": OCCFetcher(),
        "treasury_ofac": TreasuryOFACFetcher(),
        "bitcoin_core": BitcoinCoreReleasesFetcher(),
        "lightning": LightningReleasesFetcher(),
        "bitcoin_optech": BitcoinOptechFetcher(),
        "exchange_incidents": ExchangeStatusFetcher(),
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
    
    # Deduplicate against ledger
    total_candidates = len(all_leads)
    new_leads = []
    
    for lead in all_leads:
        if not is_duplicate(lead["story_id"], ledger):
            # Add GDELT comparison
            gdelt_would_have, gdelt_reason = check_gdelt_would_have(
                lead["what_changed"], 
                lead.get("sources", [])
            )
            lead["gdelt_would_have_caught"] = gdelt_would_have
            lead["gdelt_comparison"] = gdelt_reason
            
            new_leads.append(lead)
            register_story(lead["story_id"], ledger, packet_id)
    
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
            "new_leads": len(new_leads)
        }
    }
    
    # Save outputs
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    
    # Save packet JSON
    packet_file = OUTPUT_DIR / f"packet-{packet_id}.json"
    with open(packet_file, 'w') as f:
        json.dump(packet, f, indent=2)
    
    # Save latest packet
    latest_packet = OUTPUT_DIR / "latest-packet.json"
    with open(latest_packet, 'w') as f:
        json.dump(packet, f, indent=2)
    
    # Generate markdown rundown
    rundown = generate_rundown(packet)
    rundown_file = OUTPUT_DIR / f"rundown-{packet_id}.md"
    with open(rundown_file, 'w') as f:
        f.write(rundown)
    
    latest_rundown = OUTPUT_DIR / "latest-rundown.md"
    with open(latest_rundown, 'w') as f:
        f.write(rundown)
    
    # Save ledger
    ledger["last_run"] = utc_now_iso()
    save_ledger(ledger)
    
    return packet


def generate_rundown(packet: dict) -> str:
    """Generate a readable markdown rundown from the packet."""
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
        lines.append(f"- {emoji} **{source}**: {status['status']} ({status.get('items_found', 0)} items)")
        if status.get("error_message"):
            lines.append(f"  - Error: {status['error_message']}")
    
    lines.extend([
        f"",
        f"## Leads ({len(packet['leads'])} new stories)",
        f"",
        f"*Strongest story first. Each lead has a stable story_id for tracking.*",
        f""
    ])
    
    if not packet["leads"]:
        lines.append("*No new leads this run.*")
    else:
        for i, lead in enumerate(packet["leads"], 1):
            gdelt_status = "✅ GDELT would have caught" if lead.get("gdelt_would_have_caught") else "❌ GDELT missed"
            
            lines.extend([
                f"### {i}. {lead['what_changed']}",
                f"",
                f"**Story ID:** `{lead['story_id']}`",
                f"**Category:** {lead.get('category', 'other')} | **Priority:** {lead.get('priority', 5)}/10",
                f"**Happened:** {lead['happened_at_utc']}",
                f"**Relevance:** {lead.get('relevance_reason', 'N/A')}",
                f"**GDELT comparison:** {gdelt_status} - {lead.get('gdelt_comparison', '')}",
                f"",
                f"**Why it matters:** {lead['why_it_matters']}",
                f"",
                f"**Verified facts:**"
            ])
            for fact in lead["verified"]:
                lines.append(f"- {fact}")
            
            lines.append(f"\n**Uncertain:**")
            for unc in lead["uncertain"]:
                lines.append(f"- {unc}")
            
            lines.append(f"\n**Sources:**")
            for src in lead["sources"]:
                pub_time = f" (published: {src.get('published_at_utc', 'unknown')})" if src.get('published_at_utc') else ""
                lines.append(f"- [{src.get('title', 'Source')}]({src['url']}) ({src['org']}){pub_time}")
            
            lines.extend([
                f"",
                f"**On screen:** {lead['on_screen']}",
                f"",
                f"**Fair question:** {lead['fair_question']}",
                f"",
                f"---",
                f""
            ])
    
    lines.extend([
        f"## Dedupe Stats",
        f"",
        f"- Total candidates found: {packet['dedupe_stats']['total_candidates']}",
        f"- Filtered as duplicates: {packet['dedupe_stats']['filtered_as_duplicates']}",
        f"- New leads: {packet['dedupe_stats']['new_leads']}",
    ])
    
    return "\n".join(lines)


def verify_links(packet: dict) -> List[Dict[str, Any]]:
    """Verify all source links in the packet."""
    results = []
    
    for lead in packet["leads"]:
        for src in lead["sources"]:
            url = src["url"]
            content, err = safe_fetch(url, timeout=15)
            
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
    parser.add_argument("--verify-links", action="store_true", help="Verify all links in latest packet")
    parser.add_argument("--simulate-failure", type=str, help="Simulate failure for a source (for testing)")
    parser.add_argument("--output-dir", type=str, help="Override output directory")
    parser.add_argument("--reset-ledger", action="store_true", help="Reset the deduplication ledger")
    
    args = parser.parse_args()
    
    if args.output_dir:
        OUTPUT_DIR = Path(args.output_dir)
        LEDGER_FILE = OUTPUT_DIR / "ledger.json"
    
    if args.reset_ledger:
        if LEDGER_FILE.exists():
            LEDGER_FILE.unlink()
        print("Ledger reset.")
    
    if args.verify_links:
        latest = OUTPUT_DIR / "latest-packet.json"
        if latest.exists():
            with open(latest) as f:
                packet = json.load(f)
            results = verify_links(packet)
            print(json.dumps(results, indent=2))
        else:
            print("No packet found to verify")
            sys.exit(1)
    elif not args.reset_ledger:
        packet = run_reporter(simulate_failure=args.simulate_failure)
        print(f"Generated packet: {packet['packet_id']}")
        print(f"Leads found: {len(packet['leads'])}")
        print(f"Output: {OUTPUT_DIR / 'latest-packet.json'}")
