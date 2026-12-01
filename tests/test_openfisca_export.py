# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
import re
import subprocess
import sys

import pytest
import yaml

from scripts.export_openfisca_parameters import article_reference, build_export, rule_timeline


ROOT = Path(__file__).resolve().parents[1]
EXPORT_DIR = ROOT / "data/exports/openfisca"
JURISDICTIONS = {
    "be": "be", "be-bru": "be_bru", "be-dg": "be_dg",
    "be-vlg": "be_vlg", "be-wal": "be_wal",
}
HOUSING = "be-bru/regulations/housing/social_housing_rental.yaml"
WALLONIA_TMC = "be-wal/statutes/vehicle_tax/entry_into_service.yaml"
WALLONIA_GIFT = "be-wal/statutes/gift_tax/rate_scale.yaml"
UNEMPLOYMENT = "be/regulations/unemployment/benefit_amount.yaml"


class ExactNumbers(yaml.SafeLoader):
    pass


ExactNumbers.add_constructor("tag:yaml.org,2002:float", lambda loader, node: Decimal(node.value))


def load_yaml(path):
    return yaml.load(path.read_text(encoding="utf-8"), Loader=ExactNumbers)


def leaves(node, prefix=()):
    if "values" in node and "metadata" in node:
        yield prefix, node
    else:
        for name, child in node.items():
            assert re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
            yield from leaves(child, (*prefix, name))


@pytest.fixture(scope="module")
def source_rules():
    result = {}
    for jurisdiction in JURISDICTIONS:
        for root in ("legislation", "policies", "regulations", "statutes"):
            for path in (ROOT / jurisdiction / root).rglob("*.yaml"):
                if not path.name.endswith(".test.yaml"):
                    result.update({
                        (path.relative_to(ROOT).as_posix(), rule["name"]): rule
                        for rule in load_yaml(path)["rules"]
                    })
    return result


@pytest.fixture(scope="module")
def exported_leaves():
    result = {}
    assert {path.stem for path in (EXPORT_DIR / "parameters").glob("*.yaml")} == set(JURISDICTIONS.values())
    for stem in JURISDICTIONS.values():
        for components, leaf in leaves(load_yaml(EXPORT_DIR / f"parameters/{stem}.yaml")):
            metadata = leaf["metadata"]
            key = metadata["source_module"], metadata["rule_id"]
            assert key not in result
            result[key] = (stem, *components), leaf
    return result


@pytest.fixture(scope="module")
def excluded_versions():
    result = {}
    for reason, modules in load_yaml(EXPORT_DIR / "excluded.yaml").items():
        for module, rules in modules.items():
            for rule_id, indices in rules.items():
                for i in indices:
                    key = module, rule_id, i
                    assert key not in result
                    result[key] = reason
    return result


def test_regeneration_is_byte_identical(tmp_path):
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/export_openfisca_parameters.py"),
         "--output-dir", str(tmp_path)],
        cwd=ROOT,
        check=True,
    )
    files = {p.relative_to(EXPORT_DIR) for p in EXPORT_DIR.rglob("*.yaml")}
    assert {p.relative_to(tmp_path) for p in tmp_path.rglob("*.yaml")} == files
    for filename in files:
        assert (tmp_path / filename).read_bytes() == (EXPORT_DIR / filename).read_bytes()


def test_each_leaf_preserves_source_identity_and_evidence(exported_leaves, source_rules):
    assert exported_leaves
    for (module, rule_id), (path, leaf) in exported_leaves.items():
        assert set(leaf) == {"metadata", "values"}
        jurisdiction, *components = Path(module).with_suffix("").parts
        decoded = [
            bytes.fromhex(n[2:]).decode("utf-8") if n.startswith("x_") else n
            for n in path[1:]
        ]
        assert path[0] == JURISDICTIONS[jurisdiction]
        assert decoded == [*components, rule_id]

        rule = source_rules[module, rule_id]
        metadata = leaf["metadata"]
        assert metadata.get("unit") == rule.get("unit")
        assert ("unit" in metadata) == (rule.get("unit") is not None)
        versions = {str(v["effective_from"]): (i, v) for i, v in enumerate(rule["versions"])}
        values, provenance = leaf["values"], metadata["provenance"]
        assert list(values) == sorted(values)
        assert provenance and set(provenance) == {
            day for day, entry in values.items() if entry["value"] is not None
        }
        for day, entry in values.items():
            assert date.fromisoformat(day).isoformat() == day
            assert set(entry) == {"value"}
            if day not in provenance:
                continue
            index, version = versions[day]
            assert type(entry["value"]) in (int, Decimal)
            assert entry["value"] == Decimal(str(version["formula"]).strip())
            proof = provenance[day]
            assert proof["article_reference"]
            assert any(
                atom["path"] == f"versions[{index}].formula"
                and atom["source"]["corpus_citation_path"] == proof["corpus_citation_path"]
                and atom["source"]["excerpt"] == proof["excerpt"]
                for atom in rule["metadata"]["proof"]["atoms"]
            ), (module, rule_id, day)
            encoded_end = version.get("effective_to")
            if encoded_end is not None:
                assert proof["effective_to"] <= str(encoded_end)
            stops = [later for later in versions if later > day]
            if end := proof.get("effective_to"):
                if end != "9999-12-31":
                    stops.append((date.fromisoformat(end) + timedelta(days=1)).isoformat())
            if stops:
                assert min(stops) in values
                assert not any(day < entry_day < min(stops) for entry_day in values)


def test_exported_and_excluded_versions_partition_scan(exported_leaves, source_rules, excluded_versions):
    scanned = {
        (module, rule_id, i)
        for (module, rule_id), rule in source_rules.items()
        for i in range(len(rule.get("versions", [])))
    }
    exported = {
        (module, rule_id, i)
        for (module, rule_id), (_, leaf) in exported_leaves.items()
        for i, version in enumerate(source_rules[module, rule_id]["versions"])
        if str(version["effective_from"]) in leaf["metadata"]["provenance"]
    }
    assert exported.isdisjoint(excluded_versions)
    assert exported | excluded_versions.keys() == scanned


@pytest.mark.parametrize(("path", "source", "label"), [
    ("be/statute/loi/1978/07/03/1978070303/article/37-10", "", "article 37-10"),
    ("be/statute/loi/1978/07/03/1978070303/article/30ter", "", "article 30ter"),
    ("be/statute/loi/1978/07/03/1978070303/article/30quater", "", "article 30quater"),
    ("be/regulation/arrete/1996/07/03/1996022344/article/223bis", "", "article 223bis"),
    ("be/regulation/fisconetplus/vat/royal-decree-20/Article 1", "", "article 1"),
    ("be-bru/statute/ordonnance/2019/04/25/2019012118/article/15", "", "article 15"),
    ("be-bru/regulation/arrete/1996/09/26/1996031386/article/40", "", "article 40"),
    ("be-bru/regulation/arrete/2022/10/13/2022033858/article/6", "", "article 6"),
    ("be-dg/statute/moniteur/decret-2018-04-23/2018202523/family-benefits/block-1",
     "German-speaking Community family-benefits decree, article 21", "article 21"),
    ("be-vlg/statute/vlaamse-codex-fiscaliteit/article-2.1.4.0.1/version-1344092/block-1",
     "Article 2", "article 2.1.4.0.1"),
    ("be-vlg/statute/vlaamse-codex-fiscaliteit/article-2.2.4.0.1/version-1536910/block-1",
     "", "article 2.2.4.0.1"),
    ("be-vlg/statute/vlaamse-codex-fiscaliteit/article-2.3.4.1.2-1/version-1417224/block-1",
     "", "article 2.3.4.1.2-1"),
    ("be-vlg/regulation/codex-vlaanderen/jobbonus/implementation-order-2025/block-6",
     "Flemish Government implementing order article 2/2, fixed top-up", "article 2/2"),
    ("be-wal/statute/decret/2021/11/18/2021022504/article/1er", "", "article 1er"),
    ("be-wal/statute/fisconetplus/registration-code/article-131bis/guid-9bac3e5f-2e86-4a74-a79e-6466f91b104d/block-1",
     "", "article 131bis"),
    # Synthetic locators exercise complete IDs and fail-closed parsing.
    ("be/statute/example/article/5-2", "", "article 5-2"),
    ("be-dg/statute/example/article/7/3bis/block-1", "", "article 7/3bis"),
    ("be-wal/statute/example/article/21quinquies", "", "article 21quinquies"),
    ("be-vlg/statute/example/article-2.1.4.0.1junk/block-1", "Article 2", None),
    ("be/statute/example/article/37-10junk", "Article 37", None),
    ("be/statute/example/article/5/2junk", "Article 5", None),
])
def test_article_ids_are_complete(path, source, label):
    assert article_reference(path, source) == label


@pytest.mark.parametrize(("module", "rule_id", "index", "reason"), [
    (WALLONIA_TMC, "wallonia_tmc_vehicle_age_factor_scalar_limit", 0, "wrong_role_proof"),
    (WALLONIA_TMC, "wallonia_tmc_vehicle_age_factor_scalar_limit_2", 0, "wrong_role_proof"),
    (WALLONIA_TMC, "wallonia_tmc_vehicle_age_factor_scalar_limit_3", 0, "wrong_role_proof"),
    (WALLONIA_TMC, "wallonia_tmc_vehicle_age_factor_scalar_limit_4", 0, "wrong_role_proof"),
    (WALLONIA_TMC, "wallonia_tmc_vehicle_age_factor_scalar_limit_5", 0, "wrong_role_proof"),
    (WALLONIA_TMC, "wallonia_tmc_vehicle_age_factor_scalar_limit_6", 0, "wrong_role_proof"),
    (WALLONIA_TMC, "wallonia_tmc_vehicle_age_factor_scalar_limit_7", 0, "wrong_role_proof"),
    (WALLONIA_TMC, "wallonia_tmc_vehicle_age_factor_scalar_limit_10", 0, "wrong_role_proof"),
    (WALLONIA_TMC, "wallonia_tmc_vehicle_age_factor_scalar_limit_14", 0, "wrong_role_proof"),
    (WALLONIA_TMC, "wallonia_tmc_vehicle_age_factor_scalar_limit_15", 0, "wrong_role_proof"),
    (WALLONIA_TMC, "wallonia_tmc_vehicle_age_factor_scalar_limit_18", 0, "wrong_role_proof"),
    (WALLONIA_TMC, "wallonia_tmc_vehicle_age_factor_scalar_limit_22", 0, "wrong_role_proof"),
    (WALLONIA_TMC, "wallonia_tmc_vehicle_age_factor_scalar_limit_25", 0, "wrong_role_proof"),
    ("be/regulations/pensions/workers/retirement_and_survivor.yaml",
     "belgium_worker_pension_article_5_retirement_monthly_amount_scalar_limit", 0, "wrong_role_proof"),
    ("be/regulations/vat/rates.yaml", "belgium_vat_selected_rate_scalar_limit", 0, "unit_context_mismatch"),
    ("be/regulations/vat/rates.yaml", "belgium_vat_selected_rate_scalar_limit_2", 0, "unit_context_mismatch"),
    ("be/regulations/unemployment/pilot_oracle_pipeline.yaml",
     "belgium_unemployment_pilot_months_per_year", 0, "wrong_role_proof"),
    ("be/statutes/social_security/workers/contribution_rates.yaml",
     "belgium_employer_manual_health_care_rate", 0, "wrong_role_proof"),
])
def test_reviewed_wrong_roles_are_excluded(excluded_versions, module, rule_id, index, reason):
    assert excluded_versions[module, rule_id, index] == reason


@pytest.mark.parametrize("rule_id", [
    "brussels_social_housing_overadapted_complement_base_annual_cap",
    "brussels_social_housing_rental_guarantee_base_minimum",
    "brussels_social_housing_rental_guarantee_base_maximum",
    "brussels_social_housing_one_bedroom_floor_base_annual_amount",
    "brussels_social_housing_two_bedroom_floor_base_annual_amount",
    "brussels_social_housing_three_bedroom_floor_base_annual_amount",
    "brussels_social_housing_four_plus_bedroom_floor_base_annual_amount",
])
def test_brussels_reference_date_disagreements(excluded_versions, rule_id):
    assert excluded_versions[HOUSING, rule_id, 0] == "reference_date_mismatch"


def test_reference_date_for_the_cap_does_not_apply_to_the_rate(exported_leaves):
    _, leaf = exported_leaves[HOUSING, "brussels_social_housing_overadapted_complement_rate"]
    assert leaf["values"]["2016-12-08"] == {"value": Decimal("0.04")}


@pytest.mark.parametrize(("module", "rule_id", "index", "reason"), [
    ("be/regulations/social_security/workers/work_bonus.yaml",
     "belgium_worker_work_bonus_s1_threshold", 0, "stated_start_date_mismatch"),
    ("be/statutes/family_benefits/birth_allowance.yaml",
     "belgium_family_benefits_birth_allowance_brussels_later_child_2025_amount", 0,
     "stated_start_date_mismatch"),
    ("be/statutes/family_benefits/child_benefit_base_2025.yaml",
     "belgium_child_benefit_wallonia_new_under_18_2025_monthly_amount", 0,
     "stated_start_date_mismatch"),
    ("be/statutes/social_security/non_labour_income_contributions.yaml",
     "belgium_health_insurance_article_191_isolated_health_floor_lower_monthly", 0,
     "stated_start_date_mismatch"),
    (WALLONIA_GIFT, "wallonia_gift_tax_immovable_direct_spouse_or_legal_cohabitant_tax_scalar_limit",
     0, "mixed_excerpt"),
    (WALLONIA_GIFT, "wallonia_gift_tax_articles_131_131bis_tax_scalar_limit", 0, "transition_constant"),
    (WALLONIA_GIFT, "wallonia_gift_tax_immovable_other_tax_scalar_limit_2", 0, "unclassified_date_evidence"),
    (WALLONIA_TMC, "wallonia_tmc_minimum_base_after_age", 0, "unreadable_validity_window"),
    (WALLONIA_TMC, "wallonia_tmc_vehicle_age_factor_scalar_limit_9", 0, "ambiguous_excerpt"),
    ("be-vlg/statutes/vehicle_tax/circulation_and_entry.yaml",
     "flanders_biv_post_2020_raw_formula_amount_scalar_limit_2", 0, "condition_date"),
    (UNEMPLOYMENT, "belgium_unemployment_article_114_required_professional_past_years_2027",
     0, "condition_date"),
    (UNEMPLOYMENT, "belgium_unemployment_article_114_required_professional_past_years_2028",
     0, "condition_date"),
    (UNEMPLOYMENT, "belgium_unemployment_article_114_required_professional_past_years_2029",
     0, "condition_date"),
    (UNEMPLOYMENT, "belgium_unemployment_article_114_required_professional_past_years_2030",
     0, "condition_date"),
    ("be-vlg/statutes/vehicle_tax/circulation_and_entry.yaml",
     "flanders_circulation_tax_co2_adjustment_rate_scalar_limit", 0, "condition_date"),
    ("be-bru/statutes/vehicle_tax/entry_into_service_detailed.yaml",
     "brussels_entry_into_service_tax_power_band_id", 0, "indexed_table"),
    (HOUSING, "brussels_social_housing_single_admission_base_annual_amount", 0, "reference_date_mismatch"),
    ("be/regulations/career_break/parental_leave/allowance_amounts.yaml",
     "belgium_parental_leave_form_half_time", 0, "numeric_excerpt_mismatch"),
    ("be/regulations/career_break/parental_leave/allowance_amounts.yaml",
     "belgium_parental_leave_selected_monthly_base_amount", 0, "expression"),
    ("be/regulations/health_insurance/incapacity/indemnity_rates.yaml",
     "belgium_health_primary_incapacity_alignment_max_months", 0, "missing_formula_proof"),
    ("be/statutes/income_tax/individual/joint_assessment.yaml",
     "belgium_pit_article_87_88_spouse_professional_income_share_rate", 0, "missing_article_reference"),
])
def test_exclusion_reasons_on_real_versions(excluded_versions, module, rule_id, index, reason):
    assert excluded_versions[module, rule_id, index] == reason


@pytest.mark.parametrize(("module", "rule_id", "start", "value", "last", "stop"), [
    ("be-wal/statutes/vehicle_tax/circulation_tax.yaml", "wallonia_circulation_tax_oldtimer_or_minimum_forfait_amount",
     "2026-07-01", Decimal("48.61"), "2027-06-30", "2027-07-01"),
    ("be-vlg/regulations/employment/jobbonus.yaml", "flanders_jobbonus_2025_fixed_top_up",
     "2025-01-01", 50, "2025-12-31", "2026-01-01"),
    ("be-vlg/regulations/social_security/flemish_social_protection/premium.yaml",
     "flanders_social_protection_article_68_base_reduced_annual_premium_2022_2025",
     "2025-01-01", 27, "2025-12-31", "2026-01-01"),
    (WALLONIA_GIFT, "wallonia_gift_tax_immovable_other_tax_scalar_limit_9",
     "2022-01-01", Decimal("0.40"), "2027-12-31", "2028-01-01"),
    ("be-wal/statutes/inheritance_tax/rate_scale.yaml",
     "wallonia_inheritance_tax_direct_spouse_or_legal_cohabitant_tax_scalar_limit",
     "2009-12-23", 12500, "2027-12-31", "2028-01-01"),
    ("be-dg/statutes/family_benefits/amounts.yaml",
     "german_speaking_community_family_benefits_2025_annual_supplement_amount",
     "2025-01-01", Decimal("62.55"), "2025-12-31", "2026-01-01"),
])
def test_documented_windows(exported_leaves, module, rule_id, start, value, last, stop):
    _, leaf = exported_leaves[module, rule_id]
    assert leaf["values"] == {start: {"value": value}, stop: {"value": None}}
    assert leaf["metadata"]["provenance"][start]["effective_to"] == last


def synthetic_rule(*versions, dtype="Money"):
    return {
        "name": "example_parameter",
        "dtype": dtype,
        "source": "Example article 5",
        "versions": [version for version, _ in versions],
        "metadata": {"proof": {"atoms": [
            {"path": f"versions[{i}].formula", "source": {
                "corpus_citation_path": "be/statute/loi/example/article/5", "excerpt": excerpt,
            }}
            for i, (_, excerpt) in enumerate(versions) if excerpt is not None
        ]}},
    }


@pytest.mark.parametrize(("excerpt", "reason"), [
    ("Le montant s'élève à 27 euros au 1er janvier 2016.", "reference_date_mismatch"),
    ("Het bedrag is 27 euro op 1 januari 2025.", "reference_date_mismatch"),
    ("Der Betrag beträgt 27 Euro zum 1. Januar 2025.", "reference_date_mismatch"),
    ("Le montant s'élève à 27 euros. <AR, En vigueur : 01-07-2002>", "stated_start_date_mismatch"),
    ("À partir du 1er février 2025, le montant est de 27 euros.", "stated_start_date_mismatch"),
    ("Vanaf 1 februari 2025 bedraagt de premie 27 euro.", "stated_start_date_mismatch"),
    ("Ab dem 1. Februar 2025 beträgt die Prämie 27 Euro.", "stated_start_date_mismatch"),
    ("Montant de la prime : 1° 27 euros.", "ambiguous_excerpt"),
])
def test_local_date_and_clause_evidence(excerpt, reason):
    rule = synthetic_rule(({"effective_from": "2026-01-01", "formula": 27}, excerpt))
    values, _, excluded = rule_timeline(rule, Path("example.yaml"), {})
    assert values == {}
    assert excluded == {0: reason}


def test_lgaf_amendment_date_governs_the_corresponding_amount(source_rules):
    key = ("be/statutes/family_benefits/lgaf_amounts.yaml",
           "belgium_lgaf_article_40_second_child_monthly_base_amount")
    rule = source_rules[key]
    values, _, excluded = rule_timeline(rule, Path(key[0]), {})
    assert excluded == {}
    assert values["2002-01-01"] == {"value": Decimal("126.60")}
    wrong_start = dict(rule, versions=[dict(rule["versions"][0], effective_from="1990-01-09")])
    values, _, excluded = rule_timeline(wrong_start, Path(key[0]), {})
    assert values == {}
    assert excluded == {0: "stated_start_date_mismatch"}


def test_neighboring_amount_dates_stay_with_their_amounts():
    rule = synthetic_rule((
        {"effective_from": "2026-01-01", "formula": 27},
        "Le montant est de 25 euros à partir du 1er janvier 2025, "
        "et de 27 euros à partir du 1er janvier 2026.",
    ))
    values, _, excluded = rule_timeline(rule, Path("example.yaml"), {})
    assert values == {"2026-01-01": {"value": 27}}
    assert excluded == {}


def test_inclusive_end_dates_and_excluded_successor():
    rule = synthetic_rule(
        ({"effective_from": "2025-01-01", "effective_to": "2025-01-31", "formula": 25}, "Montant de 25 euros."),
        ({"effective_from": "2025-02-01", "effective_to": "2025-03-31", "formula": 30}, "Montant de 30 euros."),
        ({"effective_from": "2025-03-10", "formula": "base + 1"}, None),
        ({"effective_from": "2025-04-01", "effective_to": "2025-05-31", "formula": 40}, "Montant de 40 euros."),
    )
    values, provenance, excluded = rule_timeline(rule, Path("example.yaml"), {})
    assert values == {
        "2025-01-01": {"value": 25},
        "2025-02-01": {"value": 30},
        "2025-03-10": {"value": None},
        "2025-04-01": {"value": 40},
        "2025-06-01": {"value": None},
    }
    assert provenance["2025-01-01"]["effective_to"] == "2025-01-31"
    assert excluded == {2: "expression"}


def test_unquoted_yaml_decimal_keeps_all_digits_through_scan(tmp_path):
    # This is an isolated parser fixture, outside the repository's source roots.
    path = tmp_path / "be/statutes/37-10.yaml"
    path.parent.mkdir(parents=True)
    path.write_text("""rules:
- name: x_exact_decimal
  dtype: Money
  unit: EUR
  source: Example article 37-10
  versions:
  - effective_from: '2025-01-01'
    formula: 0.1234567890123456789012345678
  metadata:
    proof:
      atoms:
      - path: versions[0].formula
        source:
          corpus_citation_path: be/statute/example/article/37-10
          excerpt: Le montant est de 0,1234567890123456789012345678 euro.
""", encoding="utf-8")
    parameters, excluded, _ = build_export(tmp_path)
    assert excluded == {}
    leaf = parameters["be"]["statutes"]["x_33372d3130"]["x_785f65786163745f646563696d616c"]
    assert leaf["values"] == {"2025-01-01": {"value": Decimal("0.1234567890123456789012345678")}}
