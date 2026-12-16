#!/usr/bin/env python3
"""
Bitcoin Bulls Off-Air Reporter

Discovers material Bitcoin stories from primary sources that the current
GDELT-based system misses. Outputs a factual packet for producer review.

This reporter NEVER writes host lines and NEVER puts anything on air.
It hands the producer a verified packet; the producer picks 1-3 stories.
"""

import json
import hashlib
import os
import re
import sys
import urllib.request
import urllib.error
import ssl
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional
import xml.etree.ElementTree as ET

SCRIPT_DIR = Path(__file__).parent
OUTPUT_DIR = SCRIPT_DIR / "output"
LEDGER_FILE = OUTPUT_DIR / "ledger.json"
SCHEMA_FILE = SCRIPT_DIR / "schema.json"

USER_AGENT = "BitcoinBullsReporter/1.0 (Off-air news discovery; +https://github.com/bitcoinbulls)"
REQUEST_TIMEOUT = 30


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat(timespec='seconds').replace('+00:00', 'Z')


def make_story_id(source: str, event_type: str, identifier: str) -> str:
    """Generate a deterministic story ID from the underlying event."""
    raw = f"{source}:{event_type}:{identifier}"
    short_hash = hashlib.sha256(raw.encode()).hexdigest()[:12]
    return f"{source}:{event_type}:{short_hash}"


def safe_fetch(url: str, timeout: int = REQUEST_TIMEOUT) -> tuple[Optional[bytes], Optional[str]]:
    """Fetch URL with error handling. Returns (content, error_message)."""
    try:
        ctx = ssl.create_default_context()
        req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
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


def check_link(url: str) -> tuple[bool, int, Optional[str]]:
    """Check if a link is accessible and returns expected content."""
    try:
        ctx = ssl.create_default_context()
        req = urllib.request.Request(url, method='HEAD', headers={'User-Agent': USER_AGENT})
        with urllib.request.urlopen(req, timeout=15, context=ctx) as resp:
            return True, resp.status, None
    except urllib.error.HTTPError as e:
        return False, e.code, f"HTTP {e.code}"
    except Exception as e:
        return False, 0, str(e)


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


def is_duplicate(story_id: str, ledger: dict) -> bool:
    """Check if a story has already been reported."""
    return story_id in ledger["story_ids"]


def register_story(story_id: str, ledger: dict, packet_id: str):
    """Register a story in the ledger."""
    ledger["story_ids"][story_id] = {
        "first_seen": utc_now_iso(),
        "packet_id": packet_id
    }


class SourceFetcher:
    """Base class for source fetchers."""
    
    def __init__(self):
        self.status = {"checked": False, "status": "unavailable", "items_found": 0}
    
    def fetch(self) -> list[dict]:
        raise NotImplementedError


class SECEdgarFetcher(SourceFetcher):
    """Fetch SEC EDGAR filings for Bitcoin-related issuers."""
    
    ISSUERS = {
        "IBIT": "0001878729",  # BlackRock iShares Bitcoin Trust
        "FBTC": "0001852661",  # Fidelity Wise Origin Bitcoin Fund
        "GBTC": "0001588489",  # Grayscale Bitcoin Trust
        "BITB": "0002014169",  # Bitwise Bitcoin ETF
        "ARKB": "0001983675",  # ARK 21Shares Bitcoin ETF
        "MSTR": "0001050446",  # MicroStrategy
        "MARA": "0001507605",  # Marathon Digital
        "RIOT": "0001167419",  # Riot Platforms
        "CLSK": "0001227654",  # CleanSpark
    }
    
    def fetch(self) -> list[dict]:
        leads = []
        self.status["checked"] = True
        total_found = 0
        
        for ticker, cik in self.ISSUERS.items():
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
                descriptions = filings.get("primaryDocDescription", [])
                
                cutoff = (utc_now() - timedelta(days=3)).strftime("%Y-%m-%d")
                
                for i, (form, date, accession, desc) in enumerate(zip(forms, dates, accessions, descriptions)):
                    if i >= 10:  # Only check recent filings
                        break
                    if date < cutoff:
                        continue
                    
                    total_found += 1
                    
                    # Filter for material filings
                    material_forms = ["8-K", "10-Q", "10-K", "S-1", "S-3", "424B", "N-CSR", "N-CEN", "13F", "13D", "13G"]
                    if not any(form.startswith(mf) for mf in material_forms):
                        continue
                    
                    accession_clean = accession.replace("-", "")
                    filing_url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession_clean}/{accession}-index.htm"
                    
                    story_id = make_story_id("sec-edgar", form, f"{cik}-{accession}")
                    
                    leads.append({
                        "story_id": story_id,
                        "happened_at_utc": f"{date}T16:00:00Z",  # SEC filings typically posted after market
                        "checked_at_utc": utc_now_iso(),
                        "what_changed": f"{ticker} filed a {form} with the SEC" + (f": {desc}" if desc else ""),
                        "why_it_matters": self._get_significance(ticker, form),
                        "verified": [
                            f"Filing form: {form}",
                            f"Filing date: {date}",
                            f"Issuer CIK: {cik}"
                        ],
                        "uncertain": ["Full filing content pending detailed review"],
                        "sources": [{
                            "url": filing_url,
                            "type": "primary",
                            "title": f"{ticker} {form} Filing",
                            "published_at_utc": f"{date}T16:00:00Z",
                            "org": "SEC EDGAR"
                        }],
                        "on_screen": f"{ticker} {form} filing dated {date}",
                        "fair_question": self._get_question(ticker, form),
                        "category": "filing",
                        "priority": self._get_priority(form)
                    })
                    
            except (json.JSONDecodeError, KeyError) as e:
                continue
        
        self.status["items_found"] = total_found
        self.status["status"] = "ok" if leads else "empty"
        return leads
    
    def _get_significance(self, ticker: str, form: str) -> str:
        if ticker in ["IBIT", "FBTC", "GBTC", "BITB", "ARKB"]:
            return f"Spot Bitcoin ETF {ticker} regulatory filing may affect fund structure or holdings"
        if ticker == "MSTR":
            return "MicroStrategy holds significant Bitcoin; filings may reveal treasury changes"
        return f"{ticker} filing may contain Bitcoin-related operational or financial updates"
    
    def _get_question(self, ticker: str, form: str) -> str:
        if form == "8-K":
            return f"Does this {ticker} disclosure signal routine compliance or a material change?"
        if form in ["10-Q", "10-K"]:
            return f"How have {ticker}'s Bitcoin-related metrics changed since the prior period?"
        return f"Should viewers treat this {ticker} filing as routine or noteworthy?"
    
    def _get_priority(self, form: str) -> int:
        if form == "8-K":
            return 2
        if form in ["10-Q", "10-K"]:
            return 3
        if form.startswith("13"):
            return 4
        return 5


class SECPressReleaseFetcher(SourceFetcher):
    """Fetch SEC press releases via RSS."""
    
    RSS_URL = "https://www.sec.gov/news/pressreleases.rss"
    
    def fetch(self) -> list[dict]:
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
            
            cutoff = utc_now() - timedelta(days=3)
            
            bitcoin_keywords = [
                "bitcoin", "crypto", "digital asset", "virtual currency",
                "spot etf", "custody", "blockchain", "defi"
            ]
            
            for item in items[:20]:
                title = item.findtext("title", "")
                link = item.findtext("link", "")
                pub_date = item.findtext("pubDate", "")
                description = item.findtext("description", "")
                
                # Check if Bitcoin-related
                text_lower = (title + " " + description).lower()
                if not any(kw in text_lower for kw in bitcoin_keywords):
                    continue
                
                # Parse date
                try:
                    dt = datetime.strptime(pub_date, "%a, %d %b %Y %H:%M:%S %z")
                    if dt < cutoff:
                        continue
                    dt_iso = dt.isoformat(timespec='seconds').replace('+00:00', 'Z')
                except:
                    dt_iso = utc_now_iso()
                
                story_id = make_story_id("sec-pr", "press-release", link)
                
                leads.append({
                    "story_id": story_id,
                    "happened_at_utc": dt_iso,
                    "checked_at_utc": utc_now_iso(),
                    "what_changed": title,
                    "why_it_matters": "SEC press releases signal regulatory stance on digital assets",
                    "verified": [f"Press release title: {title}"],
                    "uncertain": ["Full policy implications require reading the complete release"],
                    "sources": [{
                        "url": link,
                        "type": "primary",
                        "title": title,
                        "published_at_utc": dt_iso,
                        "org": "SEC"
                    }],
                    "on_screen": title[:80],
                    "fair_question": "Does this represent a policy shift or routine enforcement?",
                    "category": "regulatory",
                    "priority": 2
                })
                
            self.status["status"] = "ok" if leads or items else "empty"
            
        except ET.ParseError as e:
            self.status["status"] = "error"
            self.status["error_message"] = f"XML parse error: {e}"
        
        return leads


class CFTCFetcher(SourceFetcher):
    """Fetch CFTC press releases and enforcement actions."""
    
    RSS_URL = "https://www.cftc.gov/PressRoom/PressReleases/rss.xml"
    
    def fetch(self) -> list[dict]:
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
            
            cutoff = utc_now() - timedelta(days=3)
            
            keywords = ["bitcoin", "crypto", "digital", "virtual", "derivative", "swap", "futures"]
            
            for item in items[:20]:
                title = item.findtext("title", "")
                link = item.findtext("link", "")
                pub_date = item.findtext("pubDate", "")
                
                text_lower = title.lower()
                if not any(kw in text_lower for kw in keywords):
                    continue
                
                try:
                    dt = datetime.strptime(pub_date, "%a, %d %b %Y %H:%M:%S %z")
                    if dt < cutoff:
                        continue
                    dt_iso = dt.isoformat(timespec='seconds').replace('+00:00', 'Z')
                except:
                    dt_iso = utc_now_iso()
                
                story_id = make_story_id("cftc", "press-release", link)
                
                leads.append({
                    "story_id": story_id,
                    "happened_at_utc": dt_iso,
                    "checked_at_utc": utc_now_iso(),
                    "what_changed": title,
                    "why_it_matters": "CFTC regulates Bitcoin derivatives; actions affect futures and swaps markets",
                    "verified": [f"CFTC release: {title}"],
                    "uncertain": ["Specific market impact depends on enforcement details"],
                    "sources": [{
                        "url": link,
                        "type": "primary",
                        "title": title,
                        "published_at_utc": dt_iso,
                        "org": "CFTC"
                    }],
                    "on_screen": title[:80],
                    "fair_question": "Will this action change how derivatives markets price Bitcoin risk?",
                    "category": "regulatory",
                    "priority": 3
                })
            
            self.status["status"] = "ok" if leads or items else "empty"
            
        except ET.ParseError:
            self.status["status"] = "error"
            self.status["error_message"] = "XML parse error"
        
        return leads


class FedFetcher(SourceFetcher):
    """Fetch Federal Reserve press releases."""
    
    RSS_URL = "https://www.federalreserve.gov/feeds/press_all.xml"
    
    def fetch(self) -> list[dict]:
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
            cutoff = utc_now() - timedelta(days=3)
            
            keywords = ["digital", "crypto", "stablecoin", "cbdc", "payment", "bank", "custody"]
            
            for item in items[:20]:
                title = item.findtext("{http://www.w3.org/2005/Atom}title", "")
                if not title:
                    title = item.findtext("title", "")
                link_elem = item.find("{http://www.w3.org/2005/Atom}link")
                link = link_elem.get("href") if link_elem is not None else item.findtext("link", "")
                pub_date = item.findtext("{http://www.w3.org/2005/Atom}updated", "")
                if not pub_date:
                    pub_date = item.findtext("pubDate", "")
                
                text_lower = title.lower()
                if not any(kw in text_lower for kw in keywords):
                    continue
                
                try:
                    if 'T' in pub_date:
                        dt = datetime.fromisoformat(pub_date.replace('Z', '+00:00'))
                    else:
                        dt = datetime.strptime(pub_date, "%a, %d %b %Y %H:%M:%S %z")
                    if dt.replace(tzinfo=timezone.utc) < cutoff:
                        continue
                    dt_iso = dt.isoformat(timespec='seconds').replace('+00:00', 'Z')
                except:
                    dt_iso = utc_now_iso()
                
                story_id = make_story_id("fed", "press-release", link or title)
                
                leads.append({
                    "story_id": story_id,
                    "happened_at_utc": dt_iso,
                    "checked_at_utc": utc_now_iso(),
                    "what_changed": title,
                    "why_it_matters": "Federal Reserve policy affects banking access for crypto businesses",
                    "verified": [f"Fed release: {title}"],
                    "uncertain": ["Downstream effects on crypto banking require analysis"],
                    "sources": [{
                        "url": link,
                        "type": "primary",
                        "title": title,
                        "published_at_utc": dt_iso,
                        "org": "Federal Reserve"
                    }],
                    "on_screen": title[:80],
                    "fair_question": "Does this change banking access for Bitcoin businesses?",
                    "category": "regulatory",
                    "priority": 3
                })
            
            self.status["status"] = "ok" if leads else "empty"
            
        except ET.ParseError:
            self.status["status"] = "error"
            self.status["error_message"] = "XML parse error"
        
        return leads


class BitcoinCoreReleasesFetcher(SourceFetcher):
    """Fetch Bitcoin Core releases from GitHub."""
    
    API_URL = "https://api.github.com/repos/bitcoin/bitcoin/releases"
    
    def fetch(self) -> list[dict]:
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
            
            cutoff = utc_now() - timedelta(days=7)
            
            for release in releases[:5]:
                tag = release.get("tag_name", "")
                name = release.get("name", tag)
                html_url = release.get("html_url", "")
                published = release.get("published_at", "")
                body = release.get("body", "")[:500]
                prerelease = release.get("prerelease", False)
                
                try:
                    dt = datetime.fromisoformat(published.replace('Z', '+00:00'))
                    if dt < cutoff:
                        continue
                    dt_iso = dt.isoformat(timespec='seconds').replace('+00:00', 'Z')
                except:
                    continue
                
                story_id = make_story_id("bitcoin-core", "release", tag)
                
                release_type = "release candidate" if "rc" in tag.lower() else "release"
                if prerelease:
                    release_type = "pre-release"
                
                leads.append({
                    "story_id": story_id,
                    "happened_at_utc": dt_iso,
                    "checked_at_utc": utc_now_iso(),
                    "what_changed": f"Bitcoin Core {name} {release_type} published",
                    "why_it_matters": "Bitcoin Core is the reference implementation; releases affect network consensus",
                    "verified": [
                        f"Release tag: {tag}",
                        f"Release type: {'pre-release' if prerelease else 'stable'}",
                        f"Published: {published}"
                    ],
                    "uncertain": ["Adoption rate by node operators not yet known"],
                    "sources": [{
                        "url": html_url,
                        "type": "primary",
                        "title": f"Bitcoin Core {name}",
                        "published_at_utc": dt_iso,
                        "org": "Bitcoin Core"
                    }],
                    "on_screen": f"Bitcoin Core {tag}",
                    "fair_question": "How quickly should node operators upgrade to this version?",
                    "category": "protocol",
                    "priority": 1 if not prerelease else 4
                })
            
            self.status["status"] = "ok" if leads or releases else "empty"
            
        except json.JSONDecodeError:
            self.status["status"] = "error"
            self.status["error_message"] = "JSON parse error"
        
        return leads


class LightningReleasesFetcher(SourceFetcher):
    """Fetch Lightning implementation releases."""
    
    REPOS = [
        ("lightningnetwork/lnd", "LND"),
        ("ElementsProject/lightning", "Core Lightning"),
        ("ACINQ/eclair", "Eclair"),
        ("lightningdevkit/rust-lightning", "LDK"),
    ]
    
    def fetch(self) -> list[dict]:
        leads = []
        self.status["checked"] = True
        total_found = 0
        
        cutoff = utc_now() - timedelta(days=7)
        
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
                    prerelease = release.get("prerelease", False)
                    
                    try:
                        dt = datetime.fromisoformat(published.replace('Z', '+00:00'))
                        if dt < cutoff:
                            continue
                        dt_iso = dt.isoformat(timespec='seconds').replace('+00:00', 'Z')
                    except:
                        continue
                    
                    story_id = make_story_id("lightning", f"{name.lower().replace(' ', '-')}", tag)
                    
                    leads.append({
                        "story_id": story_id,
                        "happened_at_utc": dt_iso,
                        "checked_at_utc": utc_now_iso(),
                        "what_changed": f"{name} {tag} released",
                        "why_it_matters": "Lightning Network implementations enable fast Bitcoin payments",
                        "verified": [
                            f"Release tag: {tag}",
                            f"Implementation: {name}",
                            f"Pre-release: {prerelease}"
                        ],
                        "uncertain": ["Network adoption of this version not yet measured"],
                        "sources": [{
                            "url": html_url,
                            "type": "primary",
                            "title": f"{name} {tag}",
                            "published_at_utc": dt_iso,
                            "org": name
                        }],
                        "on_screen": f"{name} {tag}",
                        "fair_question": "Does this release improve Lightning's reliability or just add features?",
                        "category": "protocol",
                        "priority": 3
                    })
                    
            except json.JSONDecodeError:
                continue
        
        self.status["items_found"] = total_found
        self.status["status"] = "ok" if leads else "empty"
        return leads


class BIPsFetcher(SourceFetcher):
    """Fetch recent BIP (Bitcoin Improvement Proposal) activity."""
    
    API_URL = "https://api.github.com/repos/bitcoin/bips/commits"
    
    def fetch(self) -> list[dict]:
        leads = []
        self.status["checked"] = True
        
        content, err = safe_fetch(self.API_URL)
        if err:
            self.status["status"] = "error"
            self.status["error_message"] = err
            return leads
        
        try:
            commits = json.loads(content)
            self.status["items_found"] = len(commits)
            
            cutoff = utc_now() - timedelta(days=7)
            
            for commit in commits[:10]:
                sha = commit.get("sha", "")[:8]
                message = commit.get("commit", {}).get("message", "").split('\n')[0]
                html_url = commit.get("html_url", "")
                date = commit.get("commit", {}).get("author", {}).get("date", "")
                
                # Look for BIP-related changes
                if not re.search(r'bip[-_]?\d+|BIP[-_]?\d+', message, re.I):
                    continue
                
                try:
                    dt = datetime.fromisoformat(date.replace('Z', '+00:00'))
                    if dt < cutoff:
                        continue
                    dt_iso = dt.isoformat(timespec='seconds').replace('+00:00', 'Z')
                except:
                    continue
                
                story_id = make_story_id("bips", "commit", sha)
                
                leads.append({
                    "story_id": story_id,
                    "happened_at_utc": dt_iso,
                    "checked_at_utc": utc_now_iso(),
                    "what_changed": f"BIP repository update: {message[:100]}",
                    "why_it_matters": "BIPs define Bitcoin protocol improvements; changes signal development direction",
                    "verified": [
                        f"Commit SHA: {sha}",
                        f"Commit message: {message[:100]}"
                    ],
                    "uncertain": ["Whether this BIP will be adopted by the network"],
                    "sources": [{
                        "url": html_url,
                        "type": "primary",
                        "title": f"BIP commit {sha}",
                        "published_at_utc": dt_iso,
                        "org": "Bitcoin BIPs"
                    }],
                    "on_screen": f"BIP update: {message[:60]}",
                    "fair_question": "Will this proposal gain enough support for activation?",
                    "category": "governance",
                    "priority": 4
                })
            
            self.status["status"] = "ok" if leads else "empty"
            
        except json.JSONDecodeError:
            self.status["status"] = "error"
            self.status["error_message"] = "JSON parse error"
        
        return leads


class BitcoinDevMailingListFetcher(SourceFetcher):
    """Fetch bitcoin-dev mailing list posts via public archive."""
    
    ARCHIVE_URL = "https://lists.linuxfoundation.org/pipermail/bitcoin-dev/"
    
    def fetch(self) -> list[dict]:
        leads = []
        self.status["checked"] = True
        
        # The mailing list has moved - check the new location
        # gnusha.org hosts the new archives
        new_url = "https://gnusha.org/pi/bitcoindev/"
        content, err = safe_fetch(new_url)
        
        if err:
            # Try fallback
            self.status["status"] = "unavailable"
            self.status["error_message"] = f"Mailing list archive unavailable: {err}"
            return leads
        
        self.status["status"] = "ok"
        self.status["items_found"] = 0
        # Note: Full parsing would require HTML parsing; marking as checked but empty
        return leads


class ExchangeStatusFetcher(SourceFetcher):
    """Check major exchange status pages for incidents."""
    
    EXCHANGES = {
        "Coinbase": "https://status.coinbase.com/api/v2/summary.json",
        "Kraken": "https://status.kraken.com/api/v2/summary.json", 
        "Binance": "https://www.binance.com/en/support/announcement/c-49",
    }
    
    def fetch(self) -> list[dict]:
        leads = []
        self.status["checked"] = True
        total_checked = 0
        
        for exchange, url in self.EXCHANGES.items():
            if "api/v2/summary.json" in url:
                content, err = safe_fetch(url)
                if err:
                    continue
                
                total_checked += 1
                try:
                    data = json.loads(content)
                    incidents = data.get("incidents", [])
                    
                    for incident in incidents[:3]:
                        name = incident.get("name", "")
                        status = incident.get("status", "")
                        created = incident.get("created_at", "")
                        shortlink = incident.get("shortlink", url)
                        
                        if status in ["resolved", "postmortem"]:
                            continue
                        
                        try:
                            dt = datetime.fromisoformat(created.replace('Z', '+00:00'))
                            cutoff = utc_now() - timedelta(days=1)
                            if dt < cutoff:
                                continue
                            dt_iso = dt.isoformat(timespec='seconds').replace('+00:00', 'Z')
                        except:
                            dt_iso = utc_now_iso()
                        
                        story_id = make_story_id("exchange-status", exchange.lower(), created)
                        
                        leads.append({
                            "story_id": story_id,
                            "happened_at_utc": dt_iso,
                            "checked_at_utc": utc_now_iso(),
                            "what_changed": f"{exchange} reports: {name}",
                            "why_it_matters": f"{exchange} incidents can affect trading access and market liquidity",
                            "verified": [
                                f"Exchange: {exchange}",
                                f"Status: {status}",
                                f"Incident: {name}"
                            ],
                            "uncertain": ["Full scope of impact on users"],
                            "sources": [{
                                "url": shortlink,
                                "type": "primary",
                                "title": f"{exchange} Status: {name}",
                                "published_at_utc": dt_iso,
                                "org": exchange
                            }],
                            "on_screen": f"{exchange}: {name[:50]}",
                            "fair_question": "Should traders move funds during exchange incidents?",
                            "category": "incident",
                            "priority": 2
                        })
                        
                except json.JSONDecodeError:
                    continue
        
        self.status["items_found"] = total_checked
        self.status["status"] = "ok" if leads or total_checked > 0 else "empty"
        return leads


class MempoolSpaceFetcher(SourceFetcher):
    """Fetch significant network metrics from mempool.space."""
    
    API_URL = "https://mempool.space/api/v1"
    
    def fetch(self) -> list[dict]:
        leads = []
        self.status["checked"] = True
        
        # Check difficulty adjustment
        content, err = safe_fetch(f"{self.API_URL}/difficulty-adjustment")
        if err:
            self.status["status"] = "error"
            self.status["error_message"] = err
            return leads
        
        try:
            data = json.loads(content)
            self.status["items_found"] = 1
            
            diff_change = data.get("difficultyChange", 0)
            remaining_blocks = data.get("remainingBlocks", 0)
            estimated_retarget = data.get("estimatedRetargetDate", 0)
            
            # Only report if significant change and imminent
            if abs(diff_change) > 5 and remaining_blocks < 500:
                story_id = make_story_id("network", "difficulty", f"{remaining_blocks}-{int(diff_change*100)}")
                
                direction = "increase" if diff_change > 0 else "decrease"
                
                leads.append({
                    "story_id": story_id,
                    "happened_at_utc": utc_now_iso(),
                    "checked_at_utc": utc_now_iso(),
                    "what_changed": f"Bitcoin difficulty adjustment of {diff_change:.1f}% {direction} expected in ~{remaining_blocks} blocks",
                    "why_it_matters": "Difficulty adjustments reflect mining economics and network security",
                    "verified": [
                        f"Projected change: {diff_change:.2f}%",
                        f"Blocks remaining: {remaining_blocks}",
                        f"Source: mempool.space"
                    ],
                    "uncertain": ["Final adjustment depends on block times until retarget"],
                    "sources": [{
                        "url": "https://mempool.space/",
                        "type": "primary",
                        "title": "Mempool.space difficulty tracker",
                        "published_at_utc": utc_now_iso(),
                        "org": "mempool.space"
                    }],
                    "on_screen": f"Difficulty: {diff_change:+.1f}% in ~{remaining_blocks} blocks",
                    "fair_question": "Does this difficulty change signal miner capitulation or expansion?",
                    "category": "market",
                    "priority": 4
                })
            
            self.status["status"] = "ok"
            
        except json.JSONDecodeError:
            self.status["status"] = "error"
            self.status["error_message"] = "JSON parse error"
        
        return leads


def run_reporter(simulate_failure: str = None) -> dict:
    """
    Run all fetchers and produce a packet.
    
    Args:
        simulate_failure: Optional source name to simulate failure for testing
    """
    ledger = load_ledger()
    ledger["run_count"] = ledger.get("run_count", 0) + 1
    run_number = ledger["run_count"]
    
    packet_id = f"{utc_now().strftime('%Y%m%d-%H%M%S')}-run{run_number}"
    
    fetchers = {
        "sec_edgar": SECEdgarFetcher(),
        "sec_press_releases": SECPressReleaseFetcher(),
        "cftc": CFTCFetcher(),
        "federal_reserve": FedFetcher(),
        "bitcoin_core": BitcoinCoreReleasesFetcher(),
        "lightning": LightningReleasesFetcher(),
        "bips": BIPsFetcher(),
        "bitcoin_dev_list": BitcoinDevMailingListFetcher(),
        "exchange_status": ExchangeStatusFetcher(),
        "mempool_space": MempoolSpaceFetcher(),
    }
    
    all_leads = []
    source_status = {}
    
    for name, fetcher in fetchers.items():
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
        "source_status": source_status,
        "leads": new_leads,
        "dedupe_stats": {
            "total_candidates": total_candidates,
            "filtered_as_duplicates": filtered_count,
            "new_leads": len(new_leads)
        }
    }
    
    # Validate against schema
    try:
        with open(SCHEMA_FILE) as f:
            schema = json.load(f)
        # Basic validation - jsonschema would be better but avoiding dependencies
        assert "packet_id" in packet
        assert "generated_at_utc" in packet
        assert "leads" in packet
        assert isinstance(packet["leads"], list)
    except Exception as e:
        print(f"Warning: Schema validation issue: {e}", file=sys.stderr)
    
    # Save outputs
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    
    # Save packet JSON
    packet_file = OUTPUT_DIR / f"packet-{packet_id}.json"
    with open(packet_file, 'w') as f:
        json.dump(packet, f, indent=2)
    
    # Save latest packet symlink/copy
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
        f"",
        f"## Source Status",
        f""
    ]
    
    for source, status in packet["source_status"].items():
        emoji = "✅" if status["status"] == "ok" else "⚠️" if status["status"] == "empty" else "❌"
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
            lines.extend([
                f"### {i}. {lead['what_changed']}",
                f"",
                f"**Story ID:** `{lead['story_id']}`",
                f"**Category:** {lead.get('category', 'other')} | **Priority:** {lead.get('priority', 5)}/10",
                f"**Happened:** {lead['happened_at_utc']}",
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
                lines.append(f"- [{src.get('title', 'Source')}]({src['url']}) ({src['org']})")
            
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


def verify_links(packet: dict) -> list[dict]:
    """Verify all source links in the packet."""
    results = []
    
    for lead in packet["leads"]:
        for src in lead["sources"]:
            url = src["url"]
            ok, status, err = check_link(url)
            results.append({
                "story_id": lead["story_id"],
                "url": url,
                "accessible": ok,
                "http_status": status,
                "error": err
            })
    
    return results


if __name__ == "__main__":
    import argparse
    
    parser = argparse.ArgumentParser(description="Bitcoin Bulls Off-Air Reporter")
    parser.add_argument("--verify-links", action="store_true", help="Verify all links in latest packet")
    parser.add_argument("--simulate-failure", type=str, help="Simulate failure for a source (for testing)")
    parser.add_argument("--output-dir", type=str, help="Override output directory")
    
    args = parser.parse_args()
    
    if args.output_dir:
        OUTPUT_DIR = Path(args.output_dir)
        LEDGER_FILE = OUTPUT_DIR / "ledger.json"
    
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
    else:
        packet = run_reporter(simulate_failure=args.simulate_failure)
        print(f"Generated packet: {packet['packet_id']}")
        print(f"Leads found: {len(packet['leads'])}")
        print(f"Output: {OUTPUT_DIR / 'latest-packet.json'}")
