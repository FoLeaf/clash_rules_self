"""Check that chainproxy guard compaction preserves routing and UDP behavior."""

import importlib.util
import unittest

import yaml

import test_runtime


spec = importlib.util.spec_from_file_location(
    "build_chainproxy_template", test_runtime.ROOT / "tools/build_chainproxy_template.py"
)
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class ChainproxyTemplateTests(unittest.TestCase):
    def test_compaction_preserves_the_original_proxy_and_direct_rules(self):
        base = yaml.safe_load((test_runtime.ROOT / "my_clash.yaml").read_text(encoding="utf-8"))
        output = builder.build_template(base)
        self.assertEqual(output["dns"]["default-nameserver"], list(builder.BOOTSTRAP_DOH))
        restored = {**output, "rules": base["rules"],
                    "dns": {**output["dns"], "default-nameserver": base["dns"]["default-nameserver"]}}
        self.assertEqual(restored, base)

        original = base["rules"]
        compact = output["rules"]
        self.assertEqual(len(original), 434)
        self.assertEqual(len(compact), 339)
        self.assertEqual(sum(rule.endswith(",REJECT") for rule in compact), 55)
        self.assertEqual([rule for rule in compact if not rule.endswith(",REJECT")],
                         [rule for rule in original if not rule.endswith(",REJECT")])
        self.assertIn("DOMAIN-SUFFIX,mediav.com,REJECT", compact)
        self.assertEqual(compact[-1], "MATCH,REJECT")
        self.assertEqual(builder.compact_udp_guards(compact), compact)

    def test_guard_stays_before_a_direct_rule_and_a_different_proxy(self):
        original = [
            "DOMAIN,a.example,first", "DOMAIN,a.example,REJECT",
            "DOMAIN-SUFFIX,b.example,first", "DOMAIN-SUFFIX,b.example,REJECT",
            "DOMAIN,a.example,DIRECT",
            "DOMAIN,c.example,second", "DOMAIN,c.example,REJECT",
            "DOMAIN,d.example,first", "DOMAIN,d.example,REJECT",
            "MATCH,DIRECT",
        ]
        self.assertEqual(builder.compact_udp_guards(original), [
            "DOMAIN,a.example,first",
            "DOMAIN-SUFFIX,b.example,first",
            "OR,((DOMAIN,a.example),(DOMAIN-SUFFIX,b.example)),REJECT",
            *original[4:],
        ])

    @unittest.skipUnless(test_runtime.CORE, "Set MIHOMO_BIN for local-only core regression checks")
    def test_compact_guard_blocks_unsupported_udp_and_preserves_supported_udp(self):
        ai = test_runtime.AI
        rules = builder.compact_udp_guards([
            f"DOMAIN,a.example,{ai}", "DOMAIN,a.example,REJECT",
            f"DOMAIN-SUFFIX,b.example,{ai}", "DOMAIN-SUFFIX,b.example,REJECT",
            "MATCH,DIRECT",
        ])

        def use_compact_rules(config):
            return {**config, "rules": rules}

        checker = test_runtime.RuntimeTests()
        checker.check_udp("MATCH,DIRECT", "cdn.b.example", config_transform=use_compact_rules)
        checker.check_udp("MATCH,DIRECT", "outside.example", expected_direct=True,
                          config_transform=use_compact_rules)
        with test_runtime.udp_proxy() as (port, relay):
            checker.check_udp("MATCH,DIRECT", "cdn.b.example", proxy_port=port,
                              config_transform=use_compact_rules)
            self.assertTrue(relay.recvfrom(4096)[0].endswith(b"routing-regression"))
