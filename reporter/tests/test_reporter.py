#!/usr/bin/env python3
"""
Tests for the Bitcoin Bulls Off-Air Reporter.
"""

import json
import os
import sys
import tempfile
import shutil
from pathlib import Path

# Add parent directory to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from reporter import (
    run_reporter, 
    make_story_id, 
    load_ledger, 
    save_ledger,
    verify_links,
    is_duplicate,
    register_story,
    OUTPUT_DIR,
    LEDGER_FILE,
    SCHEMA_FILE
)


class TestReporter:
    """Test suite for the reporter."""
    
    def __init__(self):
        self.test_dir = None
        self.original_output_dir = None
        self.original_ledger_file = None
        
    def setup(self):
        """Set up test environment with temp directory."""
        import reporter
        self.test_dir = Path(tempfile.mkdtemp())
        self.original_output_dir = reporter.OUTPUT_DIR
        self.original_ledger_file = reporter.LEDGER_FILE
        reporter.OUTPUT_DIR = self.test_dir
        reporter.LEDGER_FILE = self.test_dir / "ledger.json"
        
    def teardown(self):
        """Clean up test environment."""
        import reporter
        reporter.OUTPUT_DIR = self.original_output_dir
        reporter.LEDGER_FILE = self.original_ledger_file
        if self.test_dir and self.test_dir.exists():
            shutil.rmtree(self.test_dir)
    
    def test_story_id_deterministic(self):
        """Test that story IDs are deterministic."""
        id1 = make_story_id("sec-edgar", "8-K", "12345-001")
        id2 = make_story_id("sec-edgar", "8-K", "12345-001")
        id3 = make_story_id("sec-edgar", "10-K", "12345-001")
        
        assert id1 == id2, "Same inputs should produce same story ID"
        assert id1 != id3, "Different inputs should produce different story IDs"
        print("✓ test_story_id_deterministic passed")
        return True
    
    def test_ledger_operations(self):
        """Test ledger load/save operations."""
        self.setup()
        try:
            import reporter
            # Fresh ledger
            ledger = load_ledger()
            assert ledger["story_ids"] == {}, "Fresh ledger should have empty story_ids"
            assert ledger["run_count"] == 0, "Fresh ledger should have run_count 0"
            
            # Register a story
            register_story("test:story:123", ledger, "packet-001")
            save_ledger(ledger)
            
            # Reload and check
            ledger2 = load_ledger()
            assert "test:story:123" in ledger2["story_ids"], "Story should be in reloaded ledger"
            
            print("✓ test_ledger_operations passed")
            return True
        finally:
            self.teardown()
    
    def test_deduplication(self):
        """Test that rerun doesn't repeat stories."""
        self.setup()
        try:
            import reporter
            
            # First run
            packet1 = run_reporter()
            leads1 = len(packet1["leads"])
            
            # Second run - should dedupe
            packet2 = run_reporter()
            
            # Check that leads from first run are marked as duplicates
            # (new leads in second run should be different story_ids)
            story_ids_1 = {l["story_id"] for l in packet1["leads"]}
            story_ids_2 = {l["story_id"] for l in packet2["leads"]}
            
            overlap = story_ids_1 & story_ids_2
            assert len(overlap) == 0, f"Rerun should not repeat stories, but found overlap: {overlap}"
            
            print(f"✓ test_deduplication passed (run1: {leads1} leads, run2: {len(packet2['leads'])} leads, no overlap)")
            return True
        finally:
            self.teardown()
    
    def test_simulated_source_failure(self):
        """Test that unavailable source still produces valid packet."""
        self.setup()
        try:
            import reporter
            
            # Run with simulated failure on a source that exists
            packet = run_reporter(simulate_failure="bitcoin_core")
            
            # Packet should still be valid
            assert "packet_id" in packet
            assert "leads" in packet
            assert "source_status" in packet
            
            # The failed source should be marked as error
            assert packet["source_status"]["bitcoin_core"]["status"] == "error"
            assert "Simulated failure" in packet["source_status"]["bitcoin_core"]["error_message"]
            
            # Other sources should still work
            working_sources = [s for s, st in packet["source_status"].items() 
                            if st["status"] in ["ok", "empty", "filtered"] and s != "bitcoin_core"]
            assert len(working_sources) > 0, "Some sources should still work"
            
            print(f"✓ test_simulated_source_failure passed ({len(working_sources)} sources still working)")
            return True
        finally:
            self.teardown()
    
    def test_json_schema_validation(self):
        """Test that output conforms to schema."""
        self.setup()
        try:
            import reporter
            
            packet = run_reporter()
            
            # Load schema
            with open(SCHEMA_FILE) as f:
                schema = json.load(f)
            
            # Check required fields
            for field in schema["required"]:
                assert field in packet, f"Missing required field: {field}"
            
            # Check leads structure
            if packet["leads"]:
                lead = packet["leads"][0]
                lead_schema = schema["properties"]["leads"]["items"]
                for field in lead_schema["required"]:
                    assert field in lead, f"Lead missing required field: {field}"
            
            print("✓ test_json_schema_validation passed")
            return True
        finally:
            self.teardown()
    
    def test_output_files_created(self):
        """Test that all output files are created."""
        self.setup()
        try:
            import reporter
            
            packet = run_reporter()
            
            # Check files exist
            assert (reporter.OUTPUT_DIR / "latest-packet.json").exists(), "latest-packet.json should exist"
            assert (reporter.OUTPUT_DIR / "latest-rundown.md").exists(), "latest-rundown.md should exist"
            assert (reporter.OUTPUT_DIR / "ledger.json").exists(), "ledger.json should exist"
            
            # Check packet file
            packet_file = reporter.OUTPUT_DIR / f"packet-{packet['packet_id']}.json"
            assert packet_file.exists(), f"Packet file should exist: {packet_file}"
            
            # Verify JSON is valid
            with open(reporter.OUTPUT_DIR / "latest-packet.json") as f:
                loaded = json.load(f)
            assert loaded["packet_id"] == packet["packet_id"]
            
            print("✓ test_output_files_created passed")
            return True
        finally:
            self.teardown()
    
    def test_link_verification(self):
        """Test link verification function."""
        self.setup()
        try:
            import reporter
            
            # Create a packet with known URLs
            packet = run_reporter()
            
            if packet["leads"]:
                results = verify_links(packet)
                
                # Results should have entries for each source URL
                assert len(results) >= len(packet["leads"]), "Should have results for all lead sources"
                
                for result in results:
                    assert "url" in result
                    assert "accessible" in result
                    # error field instead of http_status
                    assert "error" in result or result["accessible"]
                
                accessible_count = sum(1 for r in results if r["accessible"])
                print(f"✓ test_link_verification passed ({accessible_count}/{len(results)} links accessible)")
            else:
                print("✓ test_link_verification passed (no leads to verify)")
            
            return True
        finally:
            self.teardown()


def run_all_tests():
    """Run all tests and report results."""
    tester = TestReporter()
    tests = [
        tester.test_story_id_deterministic,
        tester.test_ledger_operations,
        tester.test_deduplication,
        tester.test_simulated_source_failure,
        tester.test_json_schema_validation,
        tester.test_output_files_created,
        tester.test_link_verification,
    ]
    
    passed = 0
    failed = 0
    
    print("=" * 60)
    print("Running Bitcoin Bulls Reporter Tests")
    print("=" * 60)
    print()
    
    for test in tests:
        try:
            if test():
                passed += 1
            else:
                failed += 1
                print(f"✗ {test.__name__} failed (returned False)")
        except Exception as e:
            failed += 1
            print(f"✗ {test.__name__} failed with exception: {e}")
    
    print()
    print("=" * 60)
    print(f"Results: {passed} passed, {failed} failed")
    print("=" * 60)
    
    return failed == 0


if __name__ == "__main__":
    success = run_all_tests()
    sys.exit(0 if success else 1)
