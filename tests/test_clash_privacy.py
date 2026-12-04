"""Regression checks for encrypted DNS and the full-tunnel Mihomo override."""

import json
import subprocess
import unittest
from urllib.parse import urlsplit

import yaml

import test_runtime
from test_runtime import CORE, ROOT


def apply_override(config, mmw=False):
    script = (ROOT / "overrides/full-tunnel-privacy.js").read_text(encoding="utf-8")
    if mmw:
        script += "\n" + (ROOT / "mmw/full-tunnel-privacy.post_fetch.js").read_text(encoding="utf-8")
    runner = script + "\nprocess.stdout.write(JSON.stringify(main(JSON.parse(require('fs').readFileSync(0,'utf8')))));"
    result = subprocess.run(["node", "-e", runner], input=json.dumps(config), capture_output=True,
                            text=True, encoding="utf-8", check=True, timeout=10)
    return json.loads(result.stdout)


class ClashPrivacyTests(unittest.TestCase):
    def test_split_profiles_use_encrypted_resolvers(self):
        for filename in ("my_clash.yaml", "configs/misub-dns.yaml"):
            with self.subTest(filename=filename):
                config = yaml.safe_load((ROOT / filename).read_text(encoding="utf-8"))
                dns = config["dns"]
                sources = [*dns["default-nameserver"], *dns["proxy-server-nameserver"],
                           *dns["direct-nameserver"], *dns["nameserver"],
                           *dns.get("fallback", []), *dns["nameserver-policy"]["geosite:private,cn"]]
                self.assertTrue(all(urlsplit(url).scheme == "https" for url in sources))
                self.assertTrue(all(urlsplit(url).fragment == "♻️ 自动选择" for url in dns["nameserver"]))
                self.assertFalse(dns["direct-nameserver-follow-policy"])

    def test_full_tunnel_accepts_only_verified_encrypted_first_hops(self):
        config = apply_override({
            "mode": "direct",
            "proxies": [
                {"name": "vision", "type": "vless", "tls": True},
                {"name": "hy2", "type": "hysteria2", "skip-cert-verify": False},
                {"name": "clear vless", "type": "vless"},
                {"name": "clear socks", "type": "socks5"},
                {"name": "unverified", "type": "trojan", "skip-cert-verify": True},
                {"name": "chain", "type": "trojan", "dialer-proxy": "clear socks"},
            ],
            "proxy-providers": {"remote": {}},
            "proxy-groups": [{"name": "default", "type": "select", "proxies": ["DIRECT"]}],
            "rules": ["MATCH,DIRECT"],
            "tun": {"route-exclude-address": ["0.0.0.0/0"]},
            "dns": {"fallback": ["system"], "nameserver-policy": {"+.*": "system"}},
        })
        group, = config["proxy-groups"]
        self.assertEqual(group["proxies"], ["vision", "hy2"])
        self.assertEqual([proxy["name"] for proxy in config["proxies"]], group["proxies"])
        self.assertEqual(config["mode"], "rule")
        self.assertEqual(config["rules"][-2:], [f"MATCH,{group['name']}", "MATCH,REJECT"])
        self.assertIn("DST-PORT,53,REJECT", config["rules"])
        self.assertNotIn("proxy-providers", config)
        self.assertNotIn("fallback", config["dns"])
        self.assertNotIn("nameserver-policy", config["dns"])
        self.assertTrue(all(urlsplit(url).fragment == group["name"] for url in config["dns"]["nameserver"]))
        self.assertEqual(config["tun"]["dns-hijack"], ["any:53", "tcp://any:53"])
        self.assertTrue(config["tun"]["strict-route"])
        self.assertNotIn("route-exclude-address", config["tun"])
        self.assertEqual(apply_override(config), config)

    def test_mmw_activates_only_for_the_dedicated_fail_closed_template(self):
        template = yaml.safe_load((ROOT / "mmw/full-tunnel-privacy.yaml").read_text(encoding="utf-8"))
        self.assertEqual(template["rules"][-1], "MATCH,REJECT")
        self.assertEqual(template["dns"]["nameserver"], ["rcode://refused"])
        self.assertTrue(template["tun"]["strict-route"])

        ordinary = {**template, "rules": ["MATCH,DIRECT"]}
        self.assertEqual(apply_override(ordinary, mmw=True), ordinary)

        template["proxies"] = [
            {"name": "verified", "type": "hysteria2"},
            {"name": "clear", "type": "vless"},
        ]
        output = apply_override(template, mmw=True)
        self.assertEqual(output["proxy-groups"][0]["proxies"], ["verified"])
        self.assertEqual(output["rules"][-2:], ["MATCH,加密隧道", "MATCH,REJECT"])

    @unittest.skipUnless(CORE, "Set MIHOMO_BIN for local-only core regression checks")
    def test_empty_full_tunnel_drops_udp_instead_of_sending_direct(self):
        def isolated_tunnel(config):
            result = apply_override(config)
            # Keep the host's routes untouched and feed UDP through a loopback test listener.
            result["tun"]["enable"] = False
            result["tunnels"] = config["tunnels"]
            result["log-level"] = "info"
            return result

        test_runtime.RuntimeTests().check_udp("MATCH,DIRECT", "127.0.0.1", config_transform=isolated_tunnel)
