#!/usr/bin/env python3
"""Apply the chainproxy DNS and UDP guard changes to a Mihomo YAML template."""

import argparse
from pathlib import Path

import yaml


BOOTSTRAP_DOH = (
    "https://223.6.6.6/dns-query",
    "https://223.5.5.5/dns-query",
)
DOMAIN_RULES = {"DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD", "DOMAIN-WILDCARD"}
NON_PROXY_POLICIES = {"DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE"}


def guarded_domain(rules, index):
    """Return the policy and predicate when the next rule is its exact guard."""
    if index + 1 >= len(rules):
        return None
    fields = rules[index].split(",")
    if len(fields) != 3 or fields[0] not in DOMAIN_RULES or fields[2] in NON_PROXY_POLICIES:
        return None
    predicate = ",".join(fields[:2])
    if rules[index + 1] == f"{predicate},REJECT":
        return fields[2], predicate
    return None


def compact_udp_guards(rules):
    output = []
    index = 0
    while index < len(rules):
        pair = guarded_domain(rules, index)
        if pair is None:
            output.append(rules[index])
            index += 1
            continue

        policy, predicate = pair
        predicates = [predicate]
        output.append(rules[index])
        index += 2
        # The same destination is evaluated against the same outbound throughout
        # the run. Keep the combined guard ahead of every other routing policy.
        while (following := guarded_domain(rules, index)) and following[0] == policy:
            output.append(rules[index])
            predicates.append(following[1])
            index += 2

        if len(predicates) == 1:
            output.append(rules[index - 1])
        else:
            alternatives = ",".join(f"({item})" for item in predicates)
            output.append(f"OR,({alternatives}),REJECT")
    return output


def build_template(config):
    return {
        **config,
        "dns": {**config["dns"], "default-nameserver": list(BOOTSTRAP_DOH)},
        "rules": compact_udp_guards(config["rules"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("-o", "--output", type=Path, required=True)
    args = parser.parse_args()
    config = yaml.safe_load(args.base.read_text(encoding="utf-8-sig"))
    output = build_template(config)
    args.output.write_text(yaml.safe_dump(output, allow_unicode=True, sort_keys=False),
                           encoding="utf-8")


if __name__ == "__main__":
    main()
