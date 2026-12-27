"""Run offline: python -B -m unittest discover -s tests -v

Check live sources too: python -B tests/test_rules.py --online -v
Online checks require PyYAML. --cache-dir stores downloaded source snapshots.
--generated-yaml checks domain routing in actual subconverter output instead.
These are domain/process checks, not DNS, IP-resolution, or connectivity tests.
"""

import argparse
import hashlib
import ipaddress
import json
import re
import sys
import subprocess
import time
import unittest
from pathlib import Path
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "acl4ssr-ai-chain-v2.ini"
OVERRIDES = ROOT / "rules" / "cn-direct-override.list"
OPENAI_OVERRIDES = ROOT / "rules" / "openai-ai.list"
STEAM_DIRECT = ROOT / "rules" / "steam-direct.list"
QUIC_OVERRIDE = ROOT / "overrides" / "claude-quic-reject.js"
RAW_BASE = "https://raw.githubusercontent.com/FoLeaf/clash_rules_self/main/"
# Independent acceptance cases from OpenAI's published network recommendations,
# plus product endpoints and dedicated CDN/voice hosts. Do not derive from rules.
OPENAI_DOMAINS = (
    "openai.com", "api.openai.com", "platform.openai.com", "developers.openai.com",
    "auth.openai.com", "auth0.openai.com", "setup.auth.openai.com",
    "chat.openai.com", "desktop.chat.openai.com", "android.chat.openai.com",
    "ios.chat.openai.com", "tcr9i.chat.openai.com", "cdn.platform.openai.com",
    "chatgpt.com", "ws.chatgpt.com", "chatgpt.com.", "CHATGPT.COM",
    "ab.chatgpt.com", "codex-cloud-environments.chatgpt.com",
    "sora.chatgpt.com", "sora.com", "chat.com", "status.openai.com",
    "cdn.oaistatic.com", "files.oaiusercontent.com", "ab.oaistatsig.com",
    "cdn.openaimerge.com", "ab.ct.sendgrid.net", "api.intercom.io",
    "js.intercomcdn.com", "cdn.workos.com", "forwarder.workos.com",
    "frontend-apps-multi-region.workos.com", "setup.workos.com",
    "images.workoscdn.com", "workos.imgix.net", "challenges.cloudflare.com",
    "humb.apple.com", "js.stripe.com", "o207216.ingest.sentry.io",
    "o33249.ingest.sentry.io", "rum.browser-intake-datadoghq.com",
    "chat.openai.com.cdn.cloudflare.net", "openaiapi-site.azureedge.net",
    "openaicom.imgix.net", "openai-api.arkoselabs.com",
    "openaiassets.blob.core.windows.net",
    "openaicom-api-bdcpf8c6d2e9atf6.z01.azurefd.net",
    "openaicomproductionae4b.blob.core.windows.net",
    "production-openaicom-storage.azureedge.net", "chatgpt.livekit.cloud",
    "region.chatgpt.livekit.cloud", "region.host.livekit.cloud",
    "region.turn.livekit.cloud", "api.statsig.com", "events.statsigapi.net",
    "featuregates.org", "client-api.arkoselabs.com",
)
NODE = "\U0001f680 \u8282\u70b9\u9009\u62e9"
AI = "\U0001f916 AI"
MEDIA = "\U0001f3ac \u56fd\u5916\u6d41\u5a92\u4f53"
SOCIAL = "\U0001f310 \u56fd\u5916\u793e\u4ea4"
TELEGRAM = "\U0001f4f2 \u7535\u62a5\u6d88\u606f"
FALLBACK = "\U0001f41f \u6f0f\u7f51\u4e4b\u9c7c"
GAMES = "\U0001f3ae \u6e38\u620f\u5e73\u53f0"
APPLE = "\U0001f34e \u82f9\u679c\u670d\u52a1"
MICROSOFT = "\u24c2\ufe0f \u5fae\u8f6f\u670d\u52a1"
DNS_EXIT = "🌐 DNS 出口"
ENTRY = "🚀 前置"
GUARD = "🔒 前置保护"
LANDING = "🌄 落地ISP (双跳)"
CHAIN_FALLBACK = "🛟 落地回落 (双跳)"
BUSINESS_GROUPS = {TELEGRAM, AI, MEDIA, SOCIAL, MICROSOFT, APPLE, GAMES, FALLBACK}
GOOGLE_AI_HOSTS = (
    "ai.google.dev", "ai.studio", "aistudio.google.com", "antigravity.google",
    "antigravity.google.com", "antigravity-unleash.goog", "deepmind.com",
    "deepmind.google", "flow.google", "gemini.google", "gemini.google.com",
    "generativeai.google", "generativelanguage.googleapis.com", "jules.google",
    "labs.google", "notebook.google", "notebooklm.google", "notebooklm.google.com",
    "opal.google", "stitch.withgoogle.com",
)
ONLINE = False
CACHE_DIR = None
GENERATED_YAML = None


def active_lines(text):
    return [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith(("#", ";", "//"))
    ]


def values(text, key):
    # Repeated INI keys are intentional in subconverter.
    prefix = key + "="
    return [line[len(prefix):] for line in active_lines(text) if line.startswith(prefix)]


def rulesets(text):
    return [tuple(value.split(",", 1)) for value in values(text, "ruleset")]


def source_type(source):
    for kind in ("surge", "quanx", "clash-domain", "clash-ipcidr", "clash-classic"):
        if source.startswith(kind + ":"):
            return kind, source[len(kind) + 1:]
    return "surge", source


def parse_ruleset(text, kind):
    if kind.startswith("clash-"):
        import yaml

        payload = yaml.load(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))["payload"]
        if not isinstance(payload, list) or not payload:
            raise ValueError("Expected a nonempty YAML payload list")
        entries = []
        for value in payload:
            if kind == "clash-domain":
                prefix = "DOMAIN,"
                if value.startswith("+."):
                    prefix, value = "DOMAIN-SUFFIX,", value[2:]
                elif value.startswith("."):
                    prefix, value = "DOMAIN-SUFFIX,", value[1:]
                entries.append(prefix + value)
            elif kind == "clash-ipcidr":
                entries.append(("IP-CIDR6," if ":" in value else "IP-CIDR,") + value)
            else:
                entries.append(value)
        return entries

    entries = active_lines(text)
    if kind == "quanx":
        aliases = {
            "HOST": "DOMAIN",
            "HOST-SUFFIX": "DOMAIN-SUFFIX",
            "HOST-KEYWORD": "DOMAIN-KEYWORD",
            "IP6-CIDR": "IP-CIDR6",
        }
        normalized = []
        for entry in entries:
            parts = [part.strip() for part in entry.split(",")]
            if len(parts) < 2 or not parts[1]:
                raise ValueError("Expected a Quantumult X rule with a payload")
            rule_type = parts[0].upper()
            rule = aliases.get(rule_type, rule_type) + "," + parts[1]
            # The INI target replaces any Quantumult X policy tag.
            if len(parts) > 2 and parts[-1] == "no-resolve":
                rule += ",no-resolve"
            normalized.append(rule)
        entries = normalized
    if not entries or any(not re.match(r"^[A-Z][A-Z0-9-]*,", entry) for entry in entries):
        raise ValueError("Expected a plain rule list, not YAML or HTML")
    return entries


def select_members(group, nodes):
    name, kind, *selectors = group.split("`")
    if kind != "select":
        raise ValueError(f"{name} is not a select group")
    members = []
    for selector in selectors:
        if selector.startswith("[]"):
            members.append(selector[2:])
        else:
            members.extend(node for node in nodes if node not in members and re.search(selector, node, re.IGNORECASE))
    return members or ["DIRECT"]


def fetch_text(url):
    request = Request(url, headers={"User-Agent": "clash-rules-self-tests"})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=30) as response:
                return response.read().decode("utf-8-sig")
        except OSError:
            if attempt == 2:
                raise
            time.sleep(attempt + 1)


def first_match(rules, domain, process=None, destination_ip=None):
    domain = domain.lower().rstrip(".")
    address = ipaddress.ip_address(destination_ip) if destination_ip else None
    for policy, rule in rules:
        kind, _, value = rule.partition(",")
        value = value.split(",", 1)[0]
        if kind in ("FINAL", "MATCH"):
            return policy
        if kind == "PROCESS-NAME" and process and value.lower() == process.lower():
            return policy
        if kind == "DOMAIN" and domain == value:
            return policy
        if kind == "DOMAIN-SUFFIX" and (domain == value or domain.endswith("." + value)):
            return policy
        if kind == "DOMAIN-KEYWORD" and value in domain:
            return policy
        if kind in ("IP-CIDR", "IP-CIDR6") and address:
            if address in ipaddress.ip_network(value, strict=False):
                return policy
    return None


class ConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = CONFIG.read_text(encoding="utf-8-sig")
        cls.rules = rulesets(cls.text)
        cls.inline = []
        local_providers = {RAW_BASE + "rules/openai-ai.list": OPENAI_OVERRIDES,
                           RAW_BASE + "rules/cn-ip-fallback.list": ROOT / "rules/cn-ip-fallback.list"}
        for policy, source in cls.rules:
            if source.startswith("[]"):
                cls.inline.append((policy, source[2:]))
            elif source in local_providers:
                cls.inline.extend((policy, rule) for rule in active_lines(
                    local_providers[source].read_text(encoding="utf-8")))

    def position(self, suffix):
        matches = [i for i, (policy, source) in enumerate(self.rules)
                   if policy != "REJECT" and source.endswith(suffix)]
        self.assertEqual(len(matches), 1, suffix)
        return matches[0]

    def test_config_flags_and_targets(self):
        self.assertEqual(active_lines(self.text)[0], "[custom]")
        self.assertEqual(values(self.text, "enable_rule_generator"), ["true"])
        self.assertEqual(values(self.text, "overwrite_original_rules"), ["true"])
        group_values = values(self.text, "custom_proxy_group")
        groups = [value.split("`")[0] for value in group_values]
        self.assertEqual(len(groups), len(set(groups)))
        for target, _ in self.rules:
            self.assertIn(target, [*groups, "DIRECT", "REJECT"])
        for group in group_values:
            for member in group.split("`")[2:]:
                if member.startswith("[]"):
                    self.assertIn(member[2:], [*groups, "DIRECT", "REJECT"], group)
        self.assertEqual(len(self.rules), len(set(self.rules)))

    def test_select_defaults_and_dynamic_node_membership(self):
        groups = {group.split("`")[0]: group for group in values(self.text, "custom_proxy_group")}
        original = (ROOT / "tests/fixtures/original-groups.txt").read_text(encoding="utf-8")
        previous = values(original, "custom_proxy_group")
        original_names = [g.split("`")[0] for g in previous]
        self.assertEqual(list(groups), [NODE, ENTRY, GUARD, LANDING, CHAIN_FALLBACK,
                                        *original_names[1:], DNS_EXIT])
        ordinary = ["SG transit", "New transit"]
        homes = ["US " + label for label in ("家宽", "家庭", "原生", "ISP", "住宅", "静态",
                                              "residential", "isp")]
        nodes = [*homes, *ordinary]
        for group in previous:
            name, kind, *fields = group.split("`")
            if kind != "select":
                self.assertEqual(groups[name].split("`")[1:], [kind, groups[ENTRY].split("`")[2], *fields[1:]])
                continue
            expected = select_members(group, ordinary)
            if name == NODE:
                expected.insert(expected.index("DIRECT"), "REJECT")
            elif name in BUSINESS_GROUPS:
                expected.insert(expected.index(ordinary[0]) if ordinary[0] in expected
                                else len(expected), CHAIN_FALLBACK)
            self.assertEqual(select_members(groups[name], nodes), expected, name)
        _, kind, pattern, url, interval = groups[ENTRY].split("`")
        self.assertEqual((kind, url, interval),
                         ("fallback", "http://www.gstatic.com/generate_204", "300"))
        self.assertEqual([n for n in nodes if re.search(pattern, n, re.IGNORECASE)], ordinary)
        self.assertEqual(select_members(groups[LANDING], nodes), homes)

    def test_chain_proxy_declaration_and_entry_filter(self):
        groups = {g.split("`")[0]: g for g in values(self.text, "custom_proxy_group")}
        self.assertEqual(groups[GUARD].split("`")[1:], ["select", "[]" + ENTRY, "[]REJECT"])
        self.assertEqual(groups[DNS_EXIT].split("`")[1:], ["select", "[]♻️ 自动选择", "[]REJECT"])
        self.assertEqual(values(self.text, "custom_chain_proxy"),
                         [f"{LANDING}`{GUARD}`🌄 落地ISP -"])
        self.assertEqual(groups[CHAIN_FALLBACK].split("`")[1:],
                         ["fallback", "[]" + LANDING, "[]" + NODE,
                          "http://www.gstatic.com/generate_204", "300,300"])

    def test_override_file_is_inlined_in_order(self):
        block = self.text.split("; BEGIN CN DIRECT OVERRIDES\n", 1)[1]
        block = block.split("; END CN DIRECT OVERRIDES", 1)[0]
        source_rules = active_lines(OVERRIDES.read_text(encoding="utf-8-sig"))
        expected = [("DIRECT", "[]" + rule) for rule in source_rules
                    if not rule.startswith("PROCESS-NAME,")]
        self.assertEqual(rulesets(block), expected)
        for _, source in expected:
            self.assertRegex(source, r"^\[\](PROCESS-NAME|DOMAIN|DOMAIN-SUFFIX),[^,]+$")
        processes = self.text.split("; BEGIN CN PROCESS FALLBACKS\n", 1)[1]
        processes = processes.split("; END CN PROCESS FALLBACKS", 1)[0]
        expected_processes = [("DIRECT", "[]" + rule) for rule in source_rules
                              if rule.startswith("PROCESS-NAME,")]
        self.assertEqual(rulesets(processes), expected_processes)
        for _, source in expected_processes:
            self.assertGreater(self.position(source), self.position("/gfw.txt"))
            self.assertLess(self.position(source), self.position("/ChinaCompanyIp.list"))

    def test_openai_overrides_are_inlined_before_process_and_shared_rules(self):
        block = self.text.split("; BEGIN OPENAI AI OVERRIDES\n", 1)[1]
        block = block.split("; END OPENAI AI OVERRIDES", 1)[0]
        expected = []
        for rule in active_lines(OPENAI_OVERRIDES.read_text(encoding="utf-8-sig")):
            if rule.startswith(("DOMAIN,", "DOMAIN-SUFFIX,")):
                expected.extend(((AI, "[]" + rule), ("REJECT", "[]" + rule)))
        expected.extend(((AI, RAW_BASE + "rules/openai-ai.list"),
                         ("REJECT", RAW_BASE + "rules/openai-ai.list")))
        self.assertEqual(rulesets(block), expected)
        end = max(self.rules.index(rule) for rule in expected)
        for index, (_, source) in enumerate(self.rules):
            if "PROCESS-NAME," in source or source.endswith((
                    ",auth0.com", ",sentry.io", ",stripe.com", ",coze.com",
                    "/Apple.list", "/ChinaDomain.list")):
                self.assertLess(end, index, source)
        for _, source in expected:
            self.assertTrue(source.startswith(("[]DOMAIN,", "[]DOMAIN-SUFFIX,", RAW_BASE)), source)
        self.assertFalse(any(policy == AI and "PROCESS-" in source
                             for policy, source in self.rules))

    def test_openai_domains_do_not_depend_on_remote_lists_or_process(self):
        for domain in OPENAI_DOMAINS:
            for process in (None, "Codex.exe", "codex", "ChatGPT.exe", "chrome.exe",
                            "WeChat.exe", "com.android.vending", "qbittorrent.exe"):
                with self.subTest(domain=domain, process=process):
                    self.assertEqual(first_match(self.inline, domain, process), AI)

    def test_openai_does_not_capture_unrelated_cloud_tenants(self):
        for domain, expected in {
            "unrelated.auth0.com": NODE, "api.stripe.com": NODE,
            "unrelated.ingest.sentry.io": NODE,
            "browser-intake-datadoghq.com": NODE,
            "unrelated.blob.core.windows.net": FALLBACK,
            "unrelated.azureedge.net": FALLBACK,
            "unrelated.workos.com": FALLBACK,
            "openai.com.example.org": FALLBACK,
            "fakeopenai.com": FALLBACK,
        }.items():
            with self.subTest(domain=domain):
                self.assertEqual(first_match(self.inline, domain), expected)

    def test_voice_literal_ips_precede_process_fallbacks(self):
        networks = [rule for rule in active_lines(OPENAI_OVERRIDES.read_text(encoding="utf-8"))
                    if rule.startswith(("IP-CIDR,", "IP-CIDR6,"))]
        self.assertTrue(networks)
        for rule in networks:
            self.assertTrue(rule.endswith(",no-resolve"), rule)
            address = str(ipaddress.ip_network(rule.split(",")[1]).network_address)
            with self.subTest(address=address):
                self.assertEqual(first_match(self.inline, "", "WeChat.exe", address), AI)
        self.assertEqual(first_match(self.inline, "", destination_ip="192.0.2.1"), FALLBACK)

    def test_loyalsoldier_sources_are_surge_rulesets(self):
        expected = {"direct.txt", "gfw.txt", "cncidr.txt"}
        found = set()
        for _, source in self.rules:
            self.assertNotIn("clash-domain:", source)
            self.assertNotIn("clash-ipcidr:", source)
            if "/Loyalsoldier/" in source:
                kind, url = source_type(source)
                self.assertEqual(kind, "surge")
                self.assertIn("/Loyalsoldier/surge-rules/release/ruleset/", url)
                found.add(url.rsplit("/", 1)[-1])
        self.assertEqual(found, expected)

    def test_specific_services_precede_general_direct_rules(self):
        direct = self.position("/direct.txt")
        china = self.position("/ChinaDomain.list")
        for suffix in (",gvt1.com", ",gvt2.com", ",gvt3.com", ",googleapis.com",
                       ",googleapis.cn", ",xn--ngstr-lra8j.com", ",linux.sb",
                       "[]DOMAIN-SUFFIX,coze.com", "/YouTube.list", "/TikTok.list",
                       "/Bing.list", "/OneDrive.list", "/Microsoft.list", "/Apple.list",
                       "/Epic.list", "/Steam.list", "/Nintendo.list", "/PlayStation.list"):
            self.assertLess(self.position(suffix), min(direct, china), suffix)
        self.assertLess(self.position("[]DOMAIN-SUFFIX,coze.com"), self.position("/cn.list"))
        self.assertNotIn("/rules/surge/all.list", self.text)

    def test_overseas_ai_uses_only_selected_domains(self):
        block = self.text.split("; BEGIN OVERSEAS AI DOMAINS\n", 1)[1]
        selected = rulesets(block.split("; END OVERSEAS AI DOMAINS", 1)[0])
        snapshot = active_lines((ROOT / "rules/overseas-ai.list").read_text(encoding="utf-8"))
        domains = {rule for rule in snapshot if rule.startswith(("DOMAIN,", "DOMAIN-SUFFIX,"))}
        allowed = {"[]" + rule for rule in domains}
        self.assertTrue(selected)
        for policy, source in selected:
            self.assertIn(policy, (AI, "REJECT"))
            self.assertIn(source, allowed)
        self.assertLess(self.rules.index(selected[-1]), self.position("/cn.list"))
        for policy, source in self.rules:
            self.assertFalse(source.endswith("/overseas-ai.list"), source)
            if policy == AI:
                self.assertTrue(source.startswith(("[]DOMAIN,", "[]DOMAIN-SUFFIX,"))
                                or source == RAW_BASE + "rules/openai-ai.list", source)
        # Each former domain must still have an explicit route before process fallbacks.
        for rule in domains:
            domain = rule.split(",")[1]
            with self.subTest(domain=domain):
                self.assertIn(first_match(self.inline, domain, "WeChat.exe"), (AI, NODE))
        for domain in ("api.cursor.com", "copilot.microsoft.com", "trae-api-sg.mchost.guru",
                       "coze.com", "openrouter.ai", "grok.x.com", "api.perplexity.ai"):
            self.assertEqual(first_match(self.inline, domain, "WeChat.exe"), AI, domain)

    def test_shared_service_names_use_domain_boundaries(self):
        for domain in ("mysentry.example", "datadog.example", "sift.example",
                       "fakeopenai.com", "openai.com.example.org", "sentry.baidu.com",
                       "chatgpt-async-webps-prod.example", "gemini.google.example"):
            self.assertEqual(first_match(self.inline, domain), FALLBACK, domain)
            self.assertEqual(first_match(self.inline, domain, "WeChat.exe"), "DIRECT", domain)
        for domain in ("cdn.sift.com", "ingest.sentry.io", "browser-intake-us5-datadoghq.com",
                       "sdk-configuration.browser-intake-datadoghq.com"):
            self.assertEqual(first_match(self.inline, domain), NODE, domain)

    def test_downloads_follow_destination_before_bt_fallback(self):
        self.assertFalse(any(source.endswith(("/UnBan.list", "/Download.list")) for _, source in self.rules))
        self.assertLess(self.position("/SteamCN.list"), self.position("/Steam.list"))
        for process in ("qbittorrent.exe", "qbittorrent", "Transmission.exe", "Transmission",
                        "transmission-daemon", "uTorrent.exe", "WebTorrent.exe", "WebTorrent Helper.exe"):
            position = self.position("[]PROCESS-NAME," + process)
            self.assertGreater(position, self.position("/gfw.txt"))
            self.assertLess(position, self.position("/ChinaCompanyIp.list"))

    def test_google_and_ip_fallback_order(self):
        for suffix in ("[]DOMAIN-SUFFIX,coze.com", "/YouTube.list", "/GoogleCN.list"):
            self.assertLess(self.position(suffix), self.position("/Google.list"))
        for suffix in ("/ChinaCompanyIp.list", "/cncidr.txt", "/cn-ip-fallback.list"):
            self.assertLess(self.position("/gfw.txt"), self.position(suffix))
        self.assertEqual(self.rules[-2:], [(FALLBACK, "[]FINAL"), ("REJECT", "[]FINAL")])
        self.assertEqual(sum(source in ("[]FINAL", "[]MATCH") for _, source in self.rules), 2)
        fallback = next(group for group in values(self.text, "custom_proxy_group") if group.startswith(FALLBACK + "`"))
        self.assertEqual(fallback.split("`")[2], "[]" + NODE)

    def test_no_blanket_tencent_cloud_direct(self):
        for _, source in self.rules:
            self.assertNotIn("IP-ASN,132203", source)
            self.assertNotIn("/WeChat/WeChat.list", source)

    def test_inline_routes(self):
        cases = {
            "sdkinit.taobao.com": "DIRECT",
            "adash-c.m.taobao.com": "DIRECT",
            "servicewechat.com": "DIRECT",
            "api.bigmodel.cn": "DIRECT",
            "linux.sb": NODE,
            "www.linux.sb": NODE,
            "redirector.gvt1.com": NODE,
            "services.googleapis.cn": NODE,
            "r3---sn-ni5e6n7z.xn--ngstr-lra8j.com": NODE,
            "android.googleapis.com": NODE,
            "storage.googleapis.com": NODE,
            "stun.l.google.com": AI,
            "stun.cloudflare.com": AI,
            "global.stun.twilio.com": AI,
            "claude.ai": AI,
            "www.claude.com": AI,
            "api.anthropic.com": AI,
            "console.anthropic.com": AI,
            "statsig.anthropic.com": AI,
            "code.claude.dev": AI,
            "claudeusercontent.com": AI,
            "claudemcpcontent.com": AI,
            "anthropic.com.cdn.cloudflare.net": AI,
            "servd-anthropic-website.b-cdn.net": AI,
            "anthropic-com.ghost.io": AI,
            "anthropic.auth0.com": AI,
            "challenges.cloudflare.com": AI,
            "www.recaptcha.net": NODE,
            "api.cloudflare.com": NODE,
            "d1.awsstatic.com": NODE,
            "browser-intake-datadoghq.com": NODE,
            "accounts.google.com": NODE,
            "unrelated.auth0.com": NODE,
            "mediav.com": "REJECT",
            "track-sp.mediav.com": "REJECT",
            "unmatched.example": FALLBACK,
        }
        for domain, expected in cases.items():
            with self.subTest(domain=domain):
                self.assertEqual(first_match(self.inline, domain), expected)
        for process in ("WeChat.exe", "Weixin", "com.tencent.mm", "com.taobao.taobao"):
            with self.subTest(process=process):
                self.assertEqual(first_match(self.inline, "stun.l.google.com", process), AI)
        self.assertEqual(first_match(self.inline, "api.snssdk.com", "com.zhiliaoapp.musically"), MEDIA)
        self.assertEqual(first_match(self.inline, "unmatched.example", "com.android.vending"), NODE)

    def test_anthropic_traffic_is_locked_to_ai_group(self):
        block = self.position("[]DOMAIN-SUFFIX,anthropic.com")
        for guard in ("[]DOMAIN-SUFFIX,auth0.com", "[]DOMAIN-SUFFIX,sentry.io",
                      "[]DOMAIN-SUFFIX,coze.com", "/Google.list", "/ChinaDomain.list", "[]FINAL"):
            self.assertLess(block, self.position(guard), guard)
        first_process = self.position("[]PROCESS-NAME,com.zhiliaoapp.musically")
        anthropic_rules = [(policy, rule) for policy, rule in self.rules[:first_process]
                           if policy != "REJECT" and ("anthropic" in rule or "claude" in rule)]
        self.assertEqual(len(anthropic_rules), 14)
        for policy, rule in anthropic_rules:
            self.assertEqual(policy, AI, rule)
        for domain in ("claude.ai", "claude.com", "anthropic.com", "claudeusercontent.com",
                       "api.anthropic.com", "statsig.anthropic.com"):
            with self.subTest(domain=domain):
                self.assertEqual(first_match(self.inline, domain), AI)

    def test_anthropic_destinations_precede_domestic_process_overrides(self):
        # An embedded browser must keep the same route as the standalone client.
        for domain in ("claude.ai", "claude.ai.", "CLAUDE.AI", "api.anthropic.com",
                       "console.anthropic.com", "statsig.anthropic.com",
                       "files.claudeusercontent.com", "anthropic.auth0.com",
                       "anthropic.com.cdn.cloudflare.net", "challenges.cloudflare.com"):
            for process in (None, "firefox.exe", "WeChat.exe", "QQ.exe",
                            "com.tencent.mm", "com.taobao.taobao", "com.android.vending"):
                with self.subTest(domain=domain, process=process):
                    self.assertEqual(first_match(self.inline, domain, process), AI)
        for domain in ("claude.ai.example.org", "fakeclaude.ai", "unrelated.auth0.com"):
            with self.subTest(unrelated=domain):
                self.assertNotEqual(first_match(self.inline, domain), AI)

    def test_overseas_destinations_precede_domestic_process_fallbacks(self):
        for process in ("WeChat.exe", "QQ.exe", "com.tencent.mm", "com.taobao.taobao"):
            for domain, expected in (("claude.com", AI), ("gemini.google.com", NODE),
                                     ("accounts.google.com", NODE), ("linux.sb", NODE),
                                     ("unrelated.auth0.com", NODE),
                                     ("services.googleapis.cn", NODE)):
                with self.subTest(domain=domain, process=process):
                    self.assertEqual(first_match(self.inline, domain, process), expected)

    def test_google_services_share_node_selection(self):
        # A common group can still change exit IP when it uses automatic selection.
        suffixes = ("google.com", "gstatic.com", "googleapis.com")
        hosts = ("google.com", "www.google.com", "accounts.google.com",
                 "myaccount.google.com", "ogs.google.com", "apis.google.com",
                 "oauth2.googleapis.com", "accounts.googleusercontent.com",
                 "dl.google.com", "cache.pack.google.com", "tools.google.com",
                 "fonts.googleapis.com", "fonts.gstatic.com", "www.gstatic.com",
                 "ajax.googleapis.com", "android.clients.google.com", "recaptcha.google.com",
                 "play.googleapis.com", "play-fe.googleapis.com", *GOOGLE_AI_HOSTS)
        for domain in hosts:
            for process in (None, "firefox.exe", "WeChat.exe", "com.tencent.mm"):
                with self.subTest(domain=domain, process=process):
                    self.assertEqual(first_match(self.inline, domain, process), NODE)
            with self.subTest(normalized=domain):
                self.assertEqual(first_match(self.inline, domain.upper() + "."), NODE)
        for suffix in suffixes:
            block = self.position("[]DOMAIN-SUFFIX," + suffix)
            for later in ("/GoogleCN.list", "/ChinaDomain.list", "[]DOMAIN-SUFFIX,coze.com",
                          "/Google.list"):
                self.assertLess(block, self.position(later), (suffix, later))
        # The parent rules already cover these hosts and their UDP guards.
        for policy, source in self.rules:
            if policy == NODE and source.startswith(("[]DOMAIN,", "[]DOMAIN-SUFFIX,")):
                self.assertFalse(source.endswith(tuple("." + suffix for suffix in suffixes)), source)

        ai_rules = [(policy, rule) for policy, rule in self.inline if policy == AI]
        for domain in suffixes:
            self.assertIsNone(first_match(ai_rules, "www." + domain), domain)
        # Explicit exceptions still win over the blanket suffixes.
        self.assertEqual(first_match(self.inline, "epicgames-download1.storage.googleapis.com"), GAMES)
        self.assertEqual(first_match(self.inline, "stun.l.google.com"), AI)

    def test_inline_rules_survive_client_conversion(self):
        # Clash Party's converter keeps only TYPE,VALUE from an inline rule and
        # appends the policy: a third field (no-resolve) is dropped, and on
        # 2026-10-31 an inline AND rule was truncated to "AND,((NETWORK,REJECT".
        # Logic rules therefore ship as the QUIC override script instead.
        for policy, rule in self.inline:
            fields = rule.split(",")
            self.assertLessEqual(len(fields), 3, rule)
            self.assertNotIn(fields[0], ("AND", "OR", "NOT"), rule)

    def apply_quic_override(self, config, repeats=1):
        script = QUIC_OVERRIDE.read_text(encoding="utf-8-sig")
        runner = script + """
const config = JSON.parse(require('fs').readFileSync(0, 'utf8'));
for (let i = 0; i < REPEATS; ++i) main(config);
process.stdout.write(JSON.stringify(config));
""".replace("REPEATS", str(repeats))
        result = subprocess.run(["node", "-e", runner], input=json.dumps(config),
                                capture_output=True, text=True, encoding="utf-8",
                                timeout=10, check=True)
        return json.loads(result.stdout)

    def test_quic_override_covers_pinned_ai_domains(self):
        original = [f"{rule},{policy}" for policy, rule in self.inline]
        config = {"rules": original, "dns": {"enable": True}}
        output = self.apply_quic_override(config)
        rules = output["rules"]
        self.assertEqual(output["dns"], config["dns"])
        # Acceptance cases include the shared Claude login challenge.
        for domain in ("claude.ai", "anthropic.auth0.com",
                       "challenges.cloudflare.com", "openai.com"):
            kind = "DOMAIN-SUFFIX" if domain in ("claude.ai", "openai.com") else "DOMAIN"
            guard = f"AND,((NETWORK,UDP),({kind},{domain})),REJECT"
            self.assertIn(guard, rules)
        expected_guards = []
        for policy, rule in self.inline:
            if policy not in ("DIRECT", "REJECT"):
                guard = ("NETWORK,UDP,REJECT" if rule in ("FINAL", "MATCH") else
                         f"AND,((NETWORK,UDP),({rule})),REJECT")
                expected_guards.append(guard)
                self.assertEqual(rules[rules.index(f"{rule},{policy}") + 1], guard)
        self.assertEqual([r for r in rules if r in expected_guards], expected_guards)
        self.assertEqual([r for r in rules if r not in expected_guards], original)
        self.assertEqual(self.apply_quic_override(output), output)

    def test_quic_override_works_without_anthropic_anchor(self):
        pin = f"DOMAIN,challenges.cloudflare.com,{AI}"
        config = {"rules": [pin, "PROCESS-NAME,WeChat.exe,DIRECT", "MATCH,DIRECT"]}
        guard = "AND,((NETWORK,UDP),(DOMAIN,challenges.cloudflare.com)),REJECT"
        expected = {"rules": [pin, guard, *config["rules"][1:]]}
        self.assertEqual(self.apply_quic_override(config, repeats=2), expected)
        unrelated = {"rules": ["DOMAIN,example.org,DIRECT", "MATCH,DIRECT"]}
        self.assertEqual(self.apply_quic_override(unrelated), unrelated)
        self.assertEqual(self.apply_quic_override({}), {"rules": []})

    def test_override_preserves_original_groups_and_explicit_rejects(self):
        config = {"proxy-groups": [
            {"name": AI, "proxies": [NODE, "DIRECT"]},
            {"name": NODE, "proxies": ["automatic", "DIRECT", "local-direct"]},
            {"name": SOCIAL, "proxies": ["DIRECT"], "use": ["subscription"]},
            {"name": APPLE, "proxies": ["DIRECT", NODE]},
            {"name": "automatic", "proxies": ["DIRECT", "local-direct"]},
        ], "proxies": [{"name": "local-direct", "type": "direct"}],
            "rules": ["NETWORK,UDP,REJECT", f"MATCH,{AI}"]}
        output = self.apply_quic_override(config, repeats=2)
        self.assertEqual(output["proxy-groups"], config["proxy-groups"])
        self.assertEqual(output["rules"], ["NETWORK,UDP,REJECT", f"MATCH,{AI}", "NETWORK,UDP,REJECT"])

    def test_override_restores_converter_dropped_no_resolve(self):
        config = {"rules": [f"IP-CIDR,203.0.113.8/32,{AI}",
                            f"IP-CIDR6,2001:db8::/32,{AI}", "GEOIP,CN,DIRECT"]}
        output = self.apply_quic_override(config, repeats=2)
        self.assertEqual(output["rules"], [
            f"IP-CIDR,203.0.113.8/32,{AI},no-resolve",
            "AND,((NETWORK,UDP),(IP-CIDR,203.0.113.8/32,no-resolve)),REJECT",
            f"IP-CIDR6,2001:db8::/32,{AI},no-resolve",
            "AND,((NETWORK,UDP),(IP-CIDR6,2001:db8::/32,no-resolve)),REJECT",
            "GEOIP,CN,DIRECT,no-resolve",
        ])

    def test_vless_udp_is_enabled_without_rewriting_transport_or_encoding(self):
        nodes = [
            {"name": "vless-tcp", "type": "vless", "udp": False, "network": "tcp"},
            {"name": "vless-ws", "type": "vless", "network": "ws", "packet-encoding": "packetaddr"},
            {"name": "vless-xudp", "type": "vless", "udp": True, "packet-encoding": "xudp"},
            {"name": "http-only", "type": "http", "udp": False},
            {"name": "socks-only", "type": "socks5", "udp": False},
        ]
        output = self.apply_quic_override({"proxies": nodes}, repeats=2)
        for index in range(3):
            self.assertEqual(output["proxies"][index], {**nodes[index], "udp": True})
        self.assertEqual(output["proxies"][3:], nodes[3:])

    def test_public_stun_uses_ai_before_domestic_process_fallbacks(self):
        for domain in ("stun.l.google.com", "stun1.l.google.com", "stun2.l.google.com",
                       "stun3.l.google.com", "stun4.l.google.com", "stun.cloudflare.com",
                       "global.stun.twilio.com", "stun.stunprotocol.org"):
            for process in (None, "firefox.exe", "chrome.exe"):
                with self.subTest(domain=domain, process=process):
                    self.assertEqual(first_match(self.inline, domain, process), AI)
            with self.subTest(domestic=domain):
                self.assertEqual(first_match(self.inline, domain, "WeChat.exe"), AI)

    def test_game_platform_non_steam_traffic_follows_game_group(self):
        # Store, community, UGC, Steam China, Epic and the console platforms keep
        # following the game group; only Steam's location and download hosts are
        # pinned DIRECT so Valve never sees the selected node's IP.
        for domain in ("steamusercontent.com", "steamchina.com",
                       "epicgames-download1.storage.googleapis.com"):
            with self.subTest(domain=domain):
                self.assertEqual(first_match(self.inline, domain), GAMES)
        # The Epic download CDN must be claimed before Google.list's googleapis.com suffix.
        self.assertLess(self.position("[]DOMAIN,epicgames-download1.storage.googleapis.com"),
                        self.position("/Google.list"))
        # Steam CN domains stay ahead of the main Steam list, now with the same target.
        self.assertLess(self.position("/SteamCN.list"), self.position("/Steam.list"))
        self.assertEqual(self.rules[self.position("/SteamCN.list")][0], GAMES)

    def test_steam_location_and_downloads_are_pinned_direct(self):
        # Steam reports the external address it sees to Valve, so the CM and the
        # ipv6check probe must leave over the local ISP. Downloads also stay local
        # so the selected game node is never used for package bodies.
        for domain in ("steamserver.net", "cm.steampowered.com",
                       "ipv6check-http.steamserver.net", "ipv6check-udp.steamserver.net",
                       "cmp1-hkg1.steamserver.net", "dist-hkg1.discovery.steamserver.net",
                       "steamcontent.com", "cache5-hkg1.steamcontent.com",
                       "alibaba.cdn.steampipe.steamcontent.com",
                       "cdn-ali.content.steamchina.com",
                       "dl.steam.clngaa.com", "dl.steam.ksyna.com", "st.dl.eccdnx.com",
                       "st.dl.bscstorage.net", "st.dl.pinyuncloud.com",
                       "xz.pphimalayanrt.com", "csgo.wmsj.cn", "dota2.wmsj.cn",
                       "steampowered.com.8686c.com", "steamstatic.com.8686c.com",
                       "dl.file.cyngaa.com", "xz.sycontroller.com", "yif.gdtstream.com",
                       "gstore.val.manlaxy.com", "files.steam.nsclouds.cn"):
            with self.subTest(domain=domain):
                self.assertEqual(first_match(self.inline, domain), "DIRECT")
                # The pin wins over the game-client process fallback.
                self.assertEqual(first_match(self.inline, domain, "steam.exe"), "DIRECT")
        # The direct pins must not capture store, community or UGC traffic; those
        # game-group rules stay reachable ahead of the aggregates.
        pinned_suffixes = {source.split(",", 2)[-1]
                           for rule in active_lines(STEAM_DIRECT.read_text(encoding="utf-8"))
                           if rule.startswith("DOMAIN-SUFFIX,")
                           for source in ("[]" + rule,)}
        for domain in ("store.steampowered.com", "steamcommunity.com",
                       "steamusercontent.com"):
            with self.subTest(domain=domain):
                self.assertFalse(any(domain == suffix or domain.endswith("." + suffix)
                                     for suffix in pinned_suffixes), domain)
        # UGC and Steam China stay on the game group inline and precede the lists.
        for source in ("[]DOMAIN-SUFFIX,steamusercontent.com", "[]DOMAIN-SUFFIX,steamchina.com"):
            self.assertIn((GAMES, source), self.rules, source)
            self.assertLess(self.rules.index((GAMES, source)), self.position("/Steam.list"), source)

    def test_steam_direct_block_is_inlined_in_order(self):
        block = self.text.split("; BEGIN STEAM DIRECT OVERRIDES\n", 1)[1]
        block = block.split("; END STEAM DIRECT OVERRIDES", 1)[0]
        expected = [("DIRECT", "[]" + rule) for rule in active_lines(
            STEAM_DIRECT.read_text(encoding="utf-8-sig"))]
        self.assertEqual(rulesets(block), expected)
        end = max(self.rules.index(rule) for rule in expected)
        # The block must precede every Steam list and the generic direct rules,
        # otherwise a node selection or DIRECT default would claim these hosts first.
        for suffix in ("/SteamCN.list", "/Steam.list", "/ChinaDomain.list", "/direct.txt",
                       "[]PROCESS-NAME,steam.exe", "[]FINAL"):
            self.assertLess(end, self.position(suffix), suffix)
        for _, source in expected:
            self.assertRegex(source, r"^\[\](DOMAIN|DOMAIN-SUFFIX),[^,]+$")
        # No direct-pinned host may be claimed by the game group inline rules.
        games_inline = {source for policy, source in self.rules
                        if policy == GAMES and source.startswith("[]")}
        for _, source in expected:
            self.assertNotIn(source, games_inline)

    def test_game_process_fallback_follows_game_group(self):
        # IP-only connections carry no domain; the process fallback is the only
        # rule that can keep them on the game group's selected exit.
        for process in ("steam.exe", "steamwebhelper.exe", "steam", "steamwebhelper",
                        "EpicGamesLauncher.exe", "EpicWebHelper.exe"):
            with self.subTest(process=process):
                self.assertEqual(first_match(self.inline, "unmatched.example", process), GAMES)
                self.assertEqual(first_match(self.inline, "", process, "203.0.113.8"), GAMES)
        # Location and download domains are matched by destination before the fallback.
        self.assertEqual(first_match(self.inline, "", "steam.exe", "203.0.113.8"), GAMES)
        self.assertEqual(first_match(self.inline, "dl.steam.clngaa.com", "steam.exe"), "DIRECT")
        self.assertEqual(first_match(self.inline, "ipv6check-http.steamserver.net",
                                     "steam.exe"), "DIRECT")
        # Known destinations still follow their own rules instead of the game group.
        self.assertEqual(first_match(self.inline, "api.openai.com", "steam.exe"), AI)
        self.assertEqual(first_match(self.inline, "api.anthropic.com", "steamwebhelper.exe"), AI)
        self.assertEqual(first_match(self.inline, "wechat.com", "steam.exe"), "DIRECT")
        # The fallback runs only after domain rules, like the BT client fallback.
        position = self.position("[]PROCESS-NAME,steam.exe")
        self.assertGreater(position, self.position("/gfw.txt"))
        self.assertLess(position, self.position("/ChinaCompanyIp.list"))
        for process in ("aria2c.exe", "fdm.exe", "chrome.exe", "Codex.exe"):
            self.assertNotEqual(first_match(self.inline, "unmatched.example", process), GAMES)


class RulesetParsingTests(unittest.TestCase):
    def test_quanx_prefix(self):
        self.assertEqual(source_type("quanx:https://example.com/global.list"),
                         ("quanx", "https://example.com/global.list"))

    def test_quanx_rules_are_normalized(self):
        text = "\n".join((
            "# comment",
            "HOST,api.example.com",
            "HOST-SUFFIX,example.com,old-policy",
            "host-keyword,example,old-policy",
            "IP-CIDR,192.0.2.0/24,no-resolve",
            "IP6-CIDR,2001:db8::/32,old-policy,no-resolve",
        ))
        self.assertEqual(parse_ruleset(text, "quanx"), [
            "DOMAIN,api.example.com",
            "DOMAIN-SUFFIX,example.com",
            "DOMAIN-KEYWORD,example",
            "IP-CIDR,192.0.2.0/24,no-resolve",
            "IP-CIDR6,2001:db8::/32,no-resolve",
        ])

    def test_invalid_lists_fail(self):
        for kind in ("surge", "quanx"):
            for text in ("", "# empty", "<html>error</html>", "payload:\n  - '+.example.com'"):
                with self.subTest(kind=kind, text=text):
                    with self.assertRaises(ValueError):
                        parse_ruleset(text, kind)


class LiveRulesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not ONLINE and not GENERATED_YAML:
            raise unittest.SkipTest("Use --online or --generated-yaml for expanded domain checks")
        import yaml

        def load(text):
            return yaml.load(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))

        cls.expanded = []
        if GENERATED_YAML:
            config = load(GENERATED_YAML.read_text(encoding="utf-8-sig"))
            for rule in config["rules"]:
                parts = rule.split(",")
                if parts[0] in ("FINAL", "MATCH"):
                    cls.expanded.append((parts[1], parts[0]))
                else:
                    cls.expanded.append((parts[2], ",".join(parts[:2])))
            return

        failures = []
        # A proxy and its REJECT guard must use the same upstream snapshot.
        sources = {}
        for policy, source in rulesets(CONFIG.read_text(encoding="utf-8-sig")):
            if source.startswith("[]"):
                cls.expanded.append((policy, source[2:]))
                continue
            kind, url = source_type(source)
            try:
                if source not in sources:
                    text = fetch_text(url)
                    if CACHE_DIR:
                        CACHE_DIR.mkdir(parents=True, exist_ok=True)
                        name = hashlib.sha256(url.encode()).hexdigest()[:16] + ".txt"
                        (CACHE_DIR / name).write_text(text, encoding="utf-8", newline="")
                    sources[source] = parse_ruleset(text, kind)
                    print("OK", kind, url.rsplit("/", 1)[-1], len(sources[source]), flush=True)
                cls.expanded.extend((policy, entry) for entry in sources[source])
            except Exception as error:
                failures.append(f"{url}: {error}")
        if failures:
            raise AssertionError("\n".join(failures))
        print(f"Validated {len(sources)} remote sources; expanded {len(cls.expanded)} rules.", flush=True)

    def test_expanded_payload_syntax(self):
        for _, rule in self.expanded:
            kind, _, payload = rule.partition(",")
            value = payload.split(",", 1)[0]
            if kind in ("DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD"):
                self.assertNotRegex(value, r"""['"\s]""", rule)
                self.assertFalse(value.startswith("+."), rule)
            elif kind in ("IP-CIDR", "IP-CIDR6"):
                network = ipaddress.ip_network(value, strict=False)
                self.assertEqual(network.version, 6 if kind == "IP-CIDR6" else 4, rule)

    def test_domain_routes(self):
        cases = {
            "sdkinit.taobao.com": "DIRECT",
            "apd-pcdnwxlogin.teg.tencent-cloud.net": "DIRECT",
            "api.deepseek.com": "DIRECT",
            "deepseeksvc.com": "DIRECT",
            "api.moonshot.ai": "DIRECT",
            "api.bigmodel.cn": "DIRECT",
            "qwenlm.ai": "DIRECT",
            "coze.cn": "DIRECT",
            "coze.com": AI,
            "trae-api-sg.mchost.guru": AI,
            "abtestvm-sg.bytedance.com": AI,
            "claude.ai": AI,
            "claude.com": AI,
            "api.anthropic.com": AI,
            "statsig.anthropic.com": AI,
            "claudeusercontent.com": AI,
            "code.claude.dev": AI,
            "anthropic.com.cdn.cloudflare.net": AI,
            "anthropic.auth0.com": AI,
            "chatgpt.com": AI,
            "api.openai.com": AI,
            **dict.fromkeys(GOOGLE_AI_HOSTS, NODE),
            "sentry.baidu.com": "DIRECT",
            "sift.example.cn": "DIRECT",
            "fakeopenai.example": FALLBACK,
            "accounts.google.com": NODE,
            "google.com": NODE,
            "www.google.com": NODE,
            "myaccount.google.com": NODE,
            "ogs.google.com": NODE,
            "apis.google.com": NODE,
            "oauth2.googleapis.com": NODE,
            "accounts.googleusercontent.com": NODE,
            "challenges.cloudflare.com": AI,
            "www.recaptcha.net": NODE,
            "api.cloudflare.com": NODE,
            "d1.awsstatic.com": NODE,
            "browser-intake-datadoghq.com": NODE,
            "copilot.microsoft.com": AI,
            "linux.sb": NODE,
            "www.linux.sb": NODE,
            "redirector.gvt1.com": NODE,
            "beacons.gvt2.com": NODE,
            "r3---sn-ni5e6n7z.xn--ngstr-lra8j.com": NODE,
            "services.googleapis.cn": NODE,
            "android.googleapis.com": NODE,
            "storage.googleapis.com": NODE,
            "play.googleapis.com": NODE,
            "stun.l.google.com": AI,
            "stun.cloudflare.com": AI,
            "unrelated.auth0.com": NODE,
            "fonts.googleapis.com": NODE,
            "fonts.gstatic.com": NODE,
            "track-sp.mediav.com": "REJECT",
            "dl.google.com": NODE,
            "www.youtube.com": MEDIA,
            "rr1.googlevideo.com": MEDIA,
            "www.netflix.com": MEDIA,
            "tiktokrow-cdn.com": MEDIA,
            "api.tiktok.com": MEDIA,
            "api.snssdk.com": "DIRECT",
            "www.douyin.com": "DIRECT",
            "www.reddit.com": SOCIAL,
            "api.telegram.org": TELEGRAM,
            "unmatched.example": FALLBACK,
        }
        for domain, expected in cases.items():
            with self.subTest(domain=domain):
                self.assertEqual(first_match(self.expanded, domain), expected)

    def test_openai_domains_in_expanded_rules(self):
        for domain in OPENAI_DOMAINS:
            for process in (None, "Codex.exe", "WeChat.exe", "com.android.vending"):
                with self.subTest(domain=domain, process=process):
                    self.assertEqual(first_match(self.expanded, domain, process), AI)

    def test_current_official_voice_ranges(self):
        if not ONLINE:
            self.skipTest("Use --online to compare with the current official voice JSON")
        data = json.loads(fetch_text("https://openai.com/chatgpt-voice.json"))
        self.assertTrue(data["prefixes"])
        networks = [ipaddress.ip_network(rule.split(",")[1])
                    for policy, rule in self.expanded
                    if policy == AI and rule.startswith(("IP-CIDR,", "IP-CIDR6,"))]
        missing = []
        for prefix in data["prefixes"]:
            network = ipaddress.ip_network(prefix.get("ipv4Prefix") or prefix["ipv6Prefix"])
            if not any(network.version == item.version and network.subnet_of(item)
                       for item in networks):
                missing.append(str(network))
                continue
            with self.subTest(network=str(network)):
                self.assertEqual(first_match(self.expanded, "", "WeChat.exe",
                                             str(network.network_address)), AI)
        if missing:
            self.fail(f"Refresh OpenAI voice IP rules: {len(missing)} of {len(data['prefixes'])} "
                      f"prefixes missing. First examples: {', '.join(missing[:5])}")

    def test_public_stun_precedes_domestic_process_fallback(self):
        for process in ("WeChat.exe", "Weixin", "com.tencent.mm", "com.taobao.taobao"):
            with self.subTest(process=process):
                self.assertEqual(first_match(self.expanded, "stun.l.google.com", process), AI)

    def test_tiktok_process_precedes_shared_domestic_domain(self):
        self.assertEqual(first_match(self.expanded, "api.snssdk.com", "com.zhiliaoapp.musically"), MEDIA)

    def test_play_store_process_uses_node(self):
        self.assertEqual(first_match(self.expanded, "unmatched.example", "com.android.vending"), NODE)

    def test_service_groups_are_selectable(self):
        cases = {
            "steamcommunity.com": GAMES,
            "store.steampowered.com": GAMES,
            "login.epicgames.com": GAMES,
            "account-public-service-prod03.ol.epicgames.com": GAMES,
            "www.playstation.com": GAMES,
            "accounts.nintendo.com": GAMES,
            "music.apple.com": APPLE,
            "www.apple.com": APPLE,
            "apps.apple.com": APPLE,
            "www.icloud.com": APPLE,
            "cn.bing.com": MICROSOFT,
            "onedrive.live.com": MICROSOFT,
        }
        for domain, expected in cases.items():
            with self.subTest(domain=domain):
                self.assertEqual(first_match(self.expanded, domain), expected)

    def test_game_platform_non_steam_domains_follow_game_group(self):
        # Store, community, Epic and the console platforms follow the game group,
        # as do Steam's overseas partner CDNs.
        cases = {
            "clientconfig.akam.steamstatic.com": GAMES,
            "store.steampowered.com": GAMES,
            "steamcommunity.com": GAMES,
            "epicgames-download1.storage.googleapis.com": GAMES,
            "www.playstation.com": GAMES,
            "accounts.nintendo.com": GAMES,
            # Overseas partner content servers stay on the game group: pinning them
            # DIRECT would slow downloads down from mainland China.
            "steampipe.akamaized.net": GAMES,
            "f3b7q2p3.ssl.hwcdn.net": GAMES,
        }
        for domain, expected in cases.items():
            with self.subTest(domain=domain):
                self.assertEqual(first_match(self.expanded, domain), expected)

    def test_steam_location_and_download_domains_stay_direct_after_lists_expand(self):
        # The CM/ipv6check hosts decide which IP Valve sees, and the download hosts
        # must not be reclaimed by SteamCN or Steam once the remote lists expand.
        for domain in ("cm.steampowered.com", "ipv6check-http.steamserver.net",
                       "ipv6check-udp.steamserver.net", "cache1-hkg1.steamserver.net",
                       "cmp1-hkg1.steamserver.net", "dist-hkg1.discovery.steamserver.net",
                       "dl.steam.clngaa.com", "cdn.steamcontent.com",
                       "cache1-hkg1.steamcontent.com", "cache1-lax1.steamcontent.com",
                       "st.dl.eccdnx.com", "xz.pphimalayanrt.com",
                       "steamcontent.tnkjmec.com", "cdn-ali.content.steamchina.com",
                       "files.steam.nsclouds.cn"):
            with self.subTest(domain=domain):
                self.assertEqual(first_match(self.expanded, domain), "DIRECT")

    def test_domestic_downloads_stay_direct(self):
        for domain in ("dldir1.qq.com", "www.bilibili.com"):
            with self.subTest(domain=domain):
                self.assertEqual(first_match(self.expanded, domain), "DIRECT")

    def test_general_downloaders_follow_destination(self):
        cases = {
            "drive.google.com": NODE,
            "dl.google.com": NODE,
            "raw.githubusercontent.com": NODE,
            "archive.org": NODE,
            "steamcommunity.com": GAMES,
            "dl.steam.clngaa.com": "DIRECT",
            "www.baidu.com": "DIRECT",
            "unmatched.example": FALLBACK,
        }
        for process in (None, "aria2c.exe", "fdm.exe"):
            for domain, expected in cases.items():
                with self.subTest(process=process, domain=domain):
                    self.assertEqual(first_match(self.expanded, domain, process), expected)

    def test_ai_clients_follow_destination(self):
        cases = {
            "api.siliconflow.cn": "DIRECT",
            "api.moonshot.ai": "DIRECT",
            "api.deepseek.com": "DIRECT",
            "www.baidu.com": "DIRECT",
            "pypi.tuna.tsinghua.edu.cn": "DIRECT",
            "api.openai.com": AI,
            "claude.ai": AI,
            "api.anthropic.com": AI,
            **dict.fromkeys(GOOGLE_AI_HOSTS, NODE),
            "trae-api-sg.mchost.guru": AI,
            "abtestvm-sg.bytedance.com": AI,
            "drive.google.com": NODE,
            "unmatched.example": FALLBACK,
        }
        for process in ("Cursor.exe", "Codex.exe", "Claude.exe", "Windsurf", "Antigravity.exe"):
            for domain, expected in cases.items():
                with self.subTest(process=process, domain=domain):
                    self.assertEqual(first_match(self.expanded, domain, process), expected)
        self.assertFalse(any(policy == AI and rule.startswith(("PROCESS-", "PACKAGE-NAME,"))
                             for policy, rule in self.expanded))

    def test_bt_direct_is_only_a_fallback(self):
        for process in ("qbittorrent.exe", "Transmission", "transmission-daemon", "uTorrent.exe"):
            with self.subTest(process=process):
                self.assertEqual(first_match(self.expanded, "unmatched.example", process), "DIRECT")
                self.assertEqual(first_match(self.expanded, "raw.githubusercontent.com", process), NODE)


class GeneratedConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not GENERATED_YAML:
            raise unittest.SkipTest("Use --generated-yaml for actual converter group checks")
        import yaml

        cls.config = yaml.load(GENERATED_YAML.read_text(encoding="utf-8-sig"),
                               Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))

    def test_all_references_exist(self):
        groups = self.config["proxy-groups"]
        names = [proxy["name"] for proxy in self.config["proxies"]] + [group["name"] for group in groups]
        self.assertEqual(len(names), len(set(names)))
        available = {*names, "DIRECT", "REJECT"}
        for group in groups:
            self.assertTrue(group["proxies"], group["name"])
            for member in group["proxies"]:
                self.assertIn(member, available, group["name"])
        for rule in self.config["rules"]:
            parts = rule.split(",")
            self.assertNotIn(parts[0], ("HOST", "HOST-SUFFIX", "HOST-KEYWORD", "IP6-CIDR", "RULE-SET"))
            target = parts[1] if parts[0] in ("FINAL", "MATCH") else parts[2]
            self.assertIn(target, available, rule)

    def test_select_groups_match_template(self):
        copies = [p["name"] for p in self.config["proxies"] if p.get("dialer-proxy") == GUARD]
        nodes = [p["name"] for p in self.config["proxies"] if p["name"] not in copies]
        generated = {group["name"]: group for group in self.config["proxy-groups"]}
        for group in values(CONFIG.read_text(encoding="utf-8-sig"), "custom_proxy_group"):
            name, kind, *_ = group.split("`")
            if kind == "select":
                expected = copies if name == LANDING and copies else select_members(group, nodes)
                self.assertEqual(generated[name]["proxies"], expected, name)

    def test_openai_voice_no_resolve_is_preserved(self):
        for rule in active_lines(OPENAI_OVERRIDES.read_text(encoding="utf-8")):
            if rule.startswith(("IP-CIDR,", "IP-CIDR6,")):
                kind, network, flag = rule.split(",")
                self.assertIn(f"{kind},{network},{AI},{flag}", self.config["rules"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--online", action="store_true")
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--generated-yaml", type=Path)
    options, remaining = parser.parse_known_args()
    ONLINE = options.online
    CACHE_DIR = options.cache_dir
    GENERATED_YAML = options.generated_yaml
    unittest.main(argv=[sys.argv[0], *remaining])
