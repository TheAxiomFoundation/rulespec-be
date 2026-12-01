# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import subprocess
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from scripts.export_openfisca_parameters import (
    EXPORT_DIR,
    ROOT,
    article_reference,
    classify_version,
    evidence_dates,
    excerpt_contains_formula_value,
    iter_rulespec_files,
    rule_timeline,
    text_number_values,
)


class ExactNumbers(yaml.SafeLoader):
    pass


ExactNumbers.add_constructor("tag:yaml.org,2002:float", lambda loader, node: Decimal(node.value))


def load_yaml(path):
    return yaml.load(path.read_text(encoding="utf-8"), Loader=ExactNumbers)


def leaves(node, prefix=()):
    if "values" in node:
        yield prefix, node
    else:
        for name, child in node.items():
            yield from leaves(child, (*prefix, name))


@pytest.fixture(scope="module")
def source_rules():
    return {
        (path.relative_to(ROOT).as_posix(), rule["name"]): rule
        for path in iter_rulespec_files()
        for rule in load_yaml(path)["rules"]
    }


@pytest.fixture(scope="module")
def exported_leaves():
    return list(leaves(load_yaml(EXPORT_DIR / "parameters/be.yaml")))


def test_regeneration_is_byte_identical(tmp_path):
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/export_openfisca_parameters.py"),
         "--output-dir", str(tmp_path)],
        cwd=ROOT,
        check=True,
    )
    for name in ("parameters/be.yaml", "excluded.yaml"):
        assert (tmp_path / name).read_bytes() == (EXPORT_DIR / name).read_bytes()


def test_each_leaf_matches_its_rulespec_source(exported_leaves, source_rules):
    assert exported_leaves
    for path, leaf in exported_leaves:
        assert set(leaf) == {"metadata", "values"}
        metadata = leaf["metadata"]
        module = metadata["source_module"]
        rule_id = metadata["rule_id"]
        assert path == (*Path(module).with_suffix("").parts, rule_id)
        rule = source_rules[module, rule_id]
        assert metadata["unit"] == rule.get("unit")
        versions = rule["versions"]
        indices = {str(version["effective_from"]): i for i, version in enumerate(versions)}
        values = leaf["values"]
        provenance = metadata["provenance"]
        assert list(values) == sorted(values)
        assert provenance
        assert set(provenance) == {
            instant for instant, entry in values.items() if entry["value"] is not None
        }
        expected_stops = set()
        for instant, entry in values.items():
            assert date.fromisoformat(instant).isoformat() == instant
            assert set(entry) == {"value"}
            if instant not in provenance:
                continue

            index = indices[instant]
            version = versions[index]
            value = entry["value"]
            assert type(value) in (Decimal, int)
            assert Decimal(value) == Decimal(str(version["formula"]).strip())
            proof = provenance[instant]
            citation = proof["corpus_citation_path"]
            excerpt = proof["excerpt"]
            assert any(
                atom["path"] == f"versions[{index}].formula"
                and atom["source"]["corpus_citation_path"] == citation
                and atom["source"]["excerpt"] == excerpt
                for atom in rule["metadata"]["proof"]["atoms"]
            ), (module, rule_id, instant)
            assert proof["article_reference"] == article_reference(citation, rule["source"])
            assert proof["article_reference"]
            assert excerpt_contains_formula_value([Decimal(value)], text_number_values(excerpt), excerpt)

            end = version.get("effective_to")
            assert proof.get("effective_to") == (str(end) if end is not None else None)
            cutoffs = [day for day in indices if day > instant]
            if end is not None and str(end) != date.max.isoformat():
                cutoffs.append((date.fromisoformat(str(end)) + timedelta(days=1)).isoformat())
            if cutoffs:
                cutoff = min(cutoffs)
                assert cutoff in values
                assert all(not instant < day < cutoff for day in values)
                expected_stops.add(cutoff)
        assert set(values) == set(provenance) | expected_stops

        for instant in provenance:
            end = provenance[instant].get("effective_to")
            if end is not None and end != date.max.isoformat():
                # Latest-start lookup must never still select this entry on
                # the first day it is outside the RuleSpec version's bounds.
                first_inactive = (date.fromisoformat(end) + timedelta(days=1)).isoformat()
                assert max(day for day in values if day <= first_inactive) != instant


def test_exported_and_excluded_versions_partition_the_scan(exported_leaves, source_rules):
    exported = {}
    for _, leaf in exported_leaves:
        metadata = leaf["metadata"]
        key = metadata["source_module"], metadata["rule_id"]
        for i, version in enumerate(source_rules[key].get("versions", [])):
            instant = str(version["effective_from"])
            if instant in metadata["provenance"]:
                assert (*key, i) not in exported
                exported[*key, i] = instant

    excluded = {}
    for reason, modules in load_yaml(EXPORT_DIR / "excluded.yaml").items():
        for module, rules in modules.items():
            for rule_id, indices in rules.items():
                for i in indices:
                    key = module, rule_id, i
                    assert key not in excluded
                    excluded[key] = reason

    scanned = set()
    for (module, rule_id), rule in source_rules.items():
        for i, version in enumerate(rule.get("versions", [])):
            key = module, rule_id, i
            scanned.add(key)
            start, end = (
                date.fromisoformat(str(version[field])) if version.get(field) is not None else None
                for field in ("effective_from", "effective_to")
            )
            result = classify_version(rule, i, start, end)
            if isinstance(result, str):
                assert excluded[key] == result
            else:
                assert exported[key] == start.isoformat()

    assert exported.keys().isdisjoint(excluded)
    assert exported.keys() | excluded.keys() == scanned


def test_reported_february_conflicts_are_excluded():
    mismatches = load_yaml(EXPORT_DIR / "excluded.yaml")["effective_from_mismatch"]
    for path, rule_id in (
        ("be/statutes/family_benefits/child_benefit_base_2025.yaml",
         "belgium_child_benefit_wallonia_new_under_18_2025_monthly_amount"),
        ("be/statutes/family_benefits/birth_allowance.yaml",
         "belgium_family_benefits_birth_allowance_brussels_later_child_2025_amount"),
        ("be/statutes/social_security/non_labour_income_contributions.yaml",
         "belgium_health_insurance_article_191_isolated_health_floor_lower_monthly"),
        ("be/regulations/social_security/workers/work_bonus.yaml",
         "belgium_worker_work_bonus_s1_threshold"),
    ):
        assert mismatches[path][rule_id] == [0]


@pytest.mark.parametrize(
    ("source", "citation", "quote", "expected"),
    [
        ("Statute of 15 March 2023, article 5", "be/statute/loi/2023/03/15/123/article/5",
         "Le montant est fixé à 27 euros.", set()),
        ("Published on 15 March 2023, article 5", "be/statute/loi/2023/03/15/123/article/5",
         "Montant applicable à partir du 1 er février 2025", {date(2025, 2, 1)}),
        ("Article 5", "be-bru/guidance/iriscare/amount-scale-2025-02/block-1",
         "27 EUR", {date(2025, 2, 1)}),
        ("Article 5, effective from July 1, 2025",
         "be-bru/guidance/iriscare/amount-scale-2025-02/block-1",
         "27 EUR", {date(2025, 7, 1)}),
    ],
)
def test_recognizes_applicability_dates(source, citation, quote, expected):
    assert evidence_dates(source, citation, quote) == expected


@pytest.mark.parametrize(("last_end", "extra_stop"), [("2025-05-31", {"2025-06-01"}), (None, set())])
def test_inclusive_end_dates_and_excluded_successors(last_end, extra_stop):
    rule = {
        "name": "example_rate",
        "source": "Example article 5",
        # The February value takes over immediately after the January end.
        # The March 10 expression stops it before its own inclusive end.
        "versions": [
            {"effective_from": "2025-01-01", "effective_to": "2025-01-31", "formula": "0.250"},
            {"effective_from": "2025-02-01", "effective_to": "2025-03-31", "formula": "0.3"},
            {"effective_from": "2025-03-10", "formula": "base_rate + 1"},
            {"effective_from": "2025-04-01", "formula": "0.4", "effective_to": last_end},
        ],
        "metadata": {"proof": {"atoms": [
            {"path": f"versions[{i}].formula", "source": {
                "corpus_citation_path": "be/statute/loi/example/article/5", "excerpt": quote,
            }}
            for i, quote in ((0, "25 %"), (1, "30 %"), (3, "40 %"))
        ]}},
    }
    values, provenance, excluded = rule_timeline(rule, Path("example.yaml"), {})
    expected = {
        "2025-01-01": Decimal("0.250"),
        "2025-02-01": Decimal("0.3"),
        "2025-03-10": None,
        "2025-04-01": Decimal("0.4"),
        **dict.fromkeys(extra_stop),
    }
    assert values == {date: {"value": value} for date, value in expected.items()}
    assert provenance["2025-01-01"]["effective_to"] == "2025-01-31"
    assert excluded == {2: "expression"}
