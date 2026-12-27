"""Fixture-only checks for the generated Voice section."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("sync_voice", ROOT / "tools/sync_openai_voice.py")
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


class VoiceSyncTests(unittest.TestCase):
    current = ("DOMAIN-SUFFIX,openai.com\n# " + sync.SOURCE +
               "\n# creationTime: 2026-01-01T00:00:00+00:00\nIP-CIDR,1.1.1.1/32,no-resolve\n")

    def test_replaces_only_voice_ips(self):
        data = {"creationTime": "2026-02-01T00:00:00Z", "prefixes": [
            {"ipv6Prefix": "2606:4700:4700::1111/128"},
            {"ipv4Prefix": "8.8.8.8/32"}, {"ipv4Prefix": "8.8.8.8/32"}]}
        result = sync.refresh(self.current, data)
        self.assertEqual(sync.refresh(result, data), result)
        later = {**data, "creationTime": "2026-03-01T00:00:00Z"}
        self.assertEqual(sync.refresh(result, later), result)
        self.assertTrue(result.startswith("DOMAIN-SUFFIX,openai.com\n"))
        self.assertEqual([line for line in result.splitlines() if line.startswith("IP-")],
                         ["IP-CIDR,8.8.8.8/32,no-resolve",
                          "IP-CIDR6,2606:4700:4700::1111/128,no-resolve"])

    def test_rejects_invalid_or_stale_feed(self):
        for prefixes in ([], [{"ipv4Prefix": "127.0.0.1/32"}], [{"ipv4Prefix": "8.8.8.0/24"}],
                         [{"ipv6Prefix": "8.8.8.8/32"}], [{"unknown": "8.8.8.8/32"}]):
            with self.subTest(prefixes=prefixes), self.assertRaises(ValueError):
                sync.refresh(self.current, {"creationTime": "2026-03-01T00:00:00Z", "prefixes": prefixes})
        with self.assertRaises(ValueError):
            sync.refresh(self.current, {"creationTime": "2025-01-01T00:00:00Z",
                                        "prefixes": [{"ipv4Prefix": "8.8.8.8/32"}]})
