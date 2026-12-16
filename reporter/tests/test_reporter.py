"""
Tests for Bitcoin Bulls Off-Air Reporter
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).parent.parent))

from reporter import (
    make_story_id,
    utc_now,
    utc_now_iso,
    load_ledger,
    save_ledger,
    is_duplicate,
    register_story,
    get_cutoff_time,
    run_reporter,
    verify_links,
    OUTPUT_DIR,
    LEDGER_FILE,
    MSTRFilingsFetcher,
    ExchangeIncidentsFetcher,
    LightningSecurityReleasesFetcher,
)


class TestStoryId(unittest.TestCase):
    def test_story_id_deterministic(self):
        id1 = make_story_id("sec_edgar", "8K", "000111222")
        id2 = make_story_id("sec_edgar", "8K", "000111222")
        self.assertEqual(id1, id2)
    
    def test_story_id_format(self):
        story_id = make_story_id("test_source", "event_type", "id123")
        self.assertTrue(story_id.startswith("test_source:"))
        self.assertIn("event_type:", story_id)
    
    def test_different_ids_different_hashes(self):
        id1 = make_story_id("sec_edgar", "8K", "000111222")
        id2 = make_story_id("sec_edgar", "8K", "000333444")
        self.assertNotEqual(id1, id2)


class TestLedger(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.test_ledger = Path(self.temp_dir) / "ledger.json"
    
    def tearDown(self):
        if self.test_ledger.exists():
            self.test_ledger.unlink()
        os.rmdir(self.temp_dir)
    
    def test_empty_ledger(self):
        with patch('reporter.LEDGER_FILE', self.test_ledger):
            ledger = load_ledger()
            self.assertEqual(ledger["story_ids"], {})
            self.assertIsNone(ledger["last_run"])
    
    def test_save_and_load_ledger(self):
        with patch('reporter.LEDGER_FILE', self.test_ledger):
            with patch('reporter.OUTPUT_DIR', Path(self.temp_dir)):
                ledger = {"story_ids": {"test:id:hash": {"first_seen": "2026-12-15T00:00:00Z"}}, "last_run": "2026-12-15T12:00:00Z"}
                save_ledger(ledger)
                
                loaded = load_ledger()
                self.assertEqual(loaded["story_ids"]["test:id:hash"]["first_seen"], "2026-12-15T00:00:00Z")
    
    def test_duplicate_detection(self):
        ledger = {"story_ids": {"existing:story:id": {"first_seen": "2026-12-15T00:00:00Z"}}}
        self.assertTrue(is_duplicate("existing:story:id", ledger))
        self.assertFalse(is_duplicate("new:story:id", ledger))


class TestCutoffTime(unittest.TestCase):
    def test_first_run_48h_lookback(self):
        ledger = {"story_ids": {}, "last_run": None}
        cutoff = get_cutoff_time(ledger)
        expected_min = utc_now() - timedelta(hours=49)
        expected_max = utc_now() - timedelta(hours=47)
        self.assertGreater(cutoff, expected_min)
        self.assertLess(cutoff, expected_max)
    
    def test_subsequent_run_uses_last_run(self):
        last = (utc_now() - timedelta(hours=2)).isoformat(timespec='seconds').replace('+00:00', 'Z')
        ledger = {"story_ids": {}, "last_run": last}
        cutoff = get_cutoff_time(ledger)
        # Should be last_run - 4h overlap
        expected = datetime.fromisoformat(last.replace('Z', '+00:00')) - timedelta(hours=4)
        self.assertAlmostEqual(cutoff.timestamp(), expected.timestamp(), delta=5)


class TestSimulatedFailure(unittest.TestCase):
    def test_simulated_source_failure(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            with patch('reporter.OUTPUT_DIR', temp_path):
                with patch('reporter.LEDGER_FILE', temp_path / "ledger.json"):
                    packet = run_reporter(simulate_failure="bitcoin_core")
                    self.assertEqual(packet["source_status"]["bitcoin_core"]["status"], "error")
                    self.assertIn("Simulated", packet["source_status"]["bitcoin_core"]["error_message"])


class TestLinkVerification(unittest.TestCase):
    def test_link_verification(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            packet = {
                "leads": [{
                    "story_id": "test:story:123",
                    "sources": [{
                        "url": "https://httpstat.us/200",
                        "type": "primary",
                        "title": "Test",
                        "published_at_utc": "2026-12-15T00:00:00Z",
                        "org": "Test"
                    }]
                }]
            }
            
            with open(temp_path / "latest-packet.json", 'w') as f:
                json.dump(packet, f)
            
            results = verify_links(packet)
            self.assertEqual(len(results), 1)
            # Either accessible or has an error
            self.assertTrue(results[0]["accessible"] or results[0]["error"])


class TestMSTRFiling(unittest.TestCase):
    """Test that MSTR 8-K filings are properly captured."""
    
    MOCK_MSTR_FILING = {
        "name": "Strategy Inc",
        "filings": {
            "recent": {
                "form": ["8-K", "10-Q", "8-K"],
                "filingDate": ["2026-12-14", "2026-12-01", "2026-11-30"],
                "accessionNumber": ["0001193125-26-495265", "0001050446-26-000123", "0001050446-26-000100"],
                "primaryDocument": ["mstr-20261214.htm", "mstr-10q.htm", "mstr-8k-old.htm"]
            }
        }
    }
    
    # Mock data matching actual SEC filing format
    MOCK_8K_CONTENT = """
    <html>
    <body>
    <div>
    BTC Update
    On December 14, 2026, Strategy announced updates with respect to its bitcoin holdings:
    
    During Period December 7, 2026 to December 13, 2026 | As of December 13, 2026
    
    BTC Purchased (1) | Aggregate Purchase Price (in millions) (2) | Average Purchase Price (2) | Aggregate BTC Holdings | Aggregate Purchase Price (in billions) (2) | Average Purchase Price (2)
    
    500 | $ 23.8 | $ 47,590 | 853,500 | $ 64.35 | $ 75,392
    
    (1) The bitcoin purchases were made using net proceeds from MSTR Stock sales.
    (2) Aggregate and average purchase prices are inclusive of fees and expenses.
    
    Repurchase Program Updates
    </div>
    </body>
    </html>
    """
    
    def test_mstr_8k_fixture_survives(self):
        """MSTR 8-K from Dec 14 should survive the pipeline."""
        fetcher = MSTRFilingsFetcher()
        fetcher.set_cutoff(datetime(2026, 12, 12, tzinfo=timezone.utc))
        
        with patch('reporter.safe_fetch') as mock_fetch:
            def side_effect(url, **kwargs):
                if "submissions" in url:
                    return json.dumps(self.MOCK_MSTR_FILING).encode(), None
                # Note: new code uses .txt not .htm
                elif "0001193125-26-495265" in url:
                    return self.MOCK_8K_CONTENT.encode(), None
                return b"", "Not found"
            
            mock_fetch.side_effect = side_effect
            
            leads = fetcher.fetch()
            
            # Must find the Dec 14 8-K
            self.assertGreater(len(leads), 0, "MSTR 8-K should produce at least one lead")
            
            lead = leads[0]
            self.assertIn("MSTR", lead["what_changed"])
            self.assertIn("500", lead["what_changed"])  # BTC purchased
            
            # Check verified facts
            verified_str = " ".join(lead["verified"])
            self.assertIn("500", verified_str)  # BTC purchased
            self.assertIn("853,500", verified_str)  # Total holdings
            self.assertIn("MSTR stock sales", verified_str)  # Funding source


class TestExchangeIncidents(unittest.TestCase):
    """Test that exchange incidents (including resolved ones) are captured."""
    
    MOCK_INCIDENTS = {
        "incidents": [
            {
                "name": "BTC Trading Degraded Performance",
                "status": "resolved",
                "created_at": "2026-12-14T10:00:00Z",
                "resolved_at": "2026-12-14T12:00:00Z",
                "impact": "minor",
                "shortlink": "https://status.example.com/123"
            },
            {
                "name": "Spot Trading Issues",
                "status": "investigating",
                "created_at": "2026-12-15T08:00:00Z",
                "resolved_at": None,
                "impact": "major",
                "shortlink": "https://status.example.com/124"
            },
            {
                "name": "Website Maintenance",
                "status": "resolved",
                "created_at": "2026-11-01T00:00:00Z",  # Old, outside window
                "resolved_at": "2026-11-01T01:00:00Z",
                "impact": "none",
                "shortlink": "https://status.example.com/100"
            }
        ]
    }
    
    def test_resolved_btc_incident_captured(self):
        """Resolved BTC incidents within window should be captured."""
        fetcher = ExchangeIncidentsFetcher()
        fetcher.set_cutoff(datetime(2026, 12, 13, tzinfo=timezone.utc))
        
        with patch('reporter.safe_fetch') as mock_fetch:
            mock_fetch.return_value = (json.dumps(self.MOCK_INCIDENTS).encode(), None)
            
            leads = fetcher.fetch()
            
            # Should capture the Dec 14 resolved BTC incident AND the Dec 15 investigating one
            btc_leads = [l for l in leads if "BTC" in l["what_changed"] or "Trading" in l["what_changed"]]
            self.assertGreaterEqual(len(btc_leads), 1, "Should capture BTC-related incidents")
            
            # Should NOT capture the Nov 1 old incident
            old_leads = [l for l in leads if "Maintenance" in l["what_changed"]]
            self.assertEqual(len(old_leads), 0, "Should not capture old incidents")


class TestLightningMerge(unittest.TestCase):
    """Test that same-day Lightning releases are merged."""
    
    MOCK_RELEASES = [
        {
            "tag_name": "v26.12",
            "html_url": "https://github.com/ElementsProject/lightning/releases/tag/v26.12",
            "published_at": "2026-12-15T10:00:00Z",
            "body": "Security fixes for responsibly reported vulnerabilities. Tests temporarily withheld.",
            "prerelease": False
        },
        {
            "tag_name": "v26.06.11", 
            "html_url": "https://github.com/ElementsProject/lightning/releases/tag/v26.06.11",
            "published_at": "2026-12-15T10:30:00Z",  # Same day
            "body": "Security fixes backport. CVE-2026-99999 addressed.",
            "prerelease": False
        }
    ]
    
    def test_same_day_releases_merged(self):
        """Same-day CLN security releases should merge into one story."""
        fetcher = LightningSecurityReleasesFetcher()
        fetcher.set_cutoff(datetime(2026, 12, 14, tzinfo=timezone.utc))
        
        with patch('reporter.safe_fetch') as mock_fetch:
            mock_fetch.return_value = (json.dumps(self.MOCK_RELEASES).encode(), None)
            
            leads = fetcher.fetch()
            
            # Should be merged into ONE story
            cln_leads = [l for l in leads if "Core Lightning" in l["what_changed"] or "CLN" in l["what_changed"]]
            self.assertEqual(len(cln_leads), 1, f"Same-day CLN releases should be ONE story, got {len(cln_leads)}")
            
            if cln_leads:
                lead = cln_leads[0]
                # Should mention both versions
                self.assertIn("v26.12", lead["what_changed"])
                self.assertIn("v26.06.11", lead["what_changed"])
                # Should have CVE in verified
                verified_str = " ".join(lead["verified"])
                self.assertIn("CVE", verified_str)


if __name__ == "__main__":
    unittest.main()
