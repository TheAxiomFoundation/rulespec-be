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

from scripts.export_openfisca_parameters import article_reference, build_export, occurrences, rule_timeline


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
    ("be/regulations/vat/rates.yaml", "belgium_vat_selected_rate_scalar_limit", 0, "numeric_excerpt_mismatch"),
    ("be/regulations/vat/rates.yaml", "belgium_vat_selected_rate_scalar_limit_2", 0, "numeric_excerpt_mismatch"),
    ("be/regulations/unemployment/pilot_oracle_pipeline.yaml",
     "belgium_unemployment_pilot_months_per_year", 0, "wrong_role_proof"),
    ("be/statutes/social_security/workers/contribution_rates.yaml",
     "belgium_employer_manual_health_care_rate", 0, "wrong_role_proof"),
])
def test_reviewed_wrong_roles_are_excluded(excluded_versions, module, rule_id, index, reason):
    assert excluded_versions[module, rule_id, index] == reason


@pytest.mark.parametrize(("module", "rule_id", "start", "value"), [
    ("be-bru/statutes/family_benefits/basic_amounts.yaml", "brussels_family_benefits_under_12_monthly_amount",
     "2022-01-01", 150),
    ("be-bru/statutes/gift_tax/rate_scale.yaml", "brussels_gift_tax_immovable_direct_or_partner_tax_scalar_limit_2",
     "2024-01-01", Decimal("0.03")),
    ("be-bru/statutes/inheritance_tax/rate_scale.yaml", "brussels_inheritance_tax_direct_or_partner_tax_scalar_limit_15",
     "2024-01-01", Decimal("0.30")),
    ("be-wal/statutes/inheritance_tax/rate_scale.yaml",
     "wallonia_inheritance_tax_direct_spouse_or_legal_cohabitant_tax_scalar_limit",
     "2009-12-23", 12500),
    ("be-vlg/statutes/vehicle_tax/circulation_and_entry.yaml",
     "flanders_circulation_tax_euronorm_fuel_adjustment_rate_scalar_limit", "2026-01-01", Decimal("0.50")),
    ("be-vlg/statutes/gift_tax/rate_scale.yaml", "flanders_gift_tax_movable_direct_or_partner_rate",
     "2022-12-30", Decimal("0.03")),
], ids=["article-7b", "immovable-gift", "brussels-direct-inheritance", "walloon-direct-inheritance",
        "euronorm-matrix", "unidentified-gift-asset"])
def test_proof_must_govern_the_exported_rule(module, rule_id, start, value):
    rule = next(r for r in load_yaml(ROOT / module)["rules"] if r["name"] == rule_id)
    assert rule["versions"][0]["effective_from"] == start
    assert Decimal(rule["versions"][0]["formula"]) == value
    values, provenance, excluded = rule_timeline(rule, Path(module), {})
    assert values == {}
    assert provenance == {}
    assert excluded == {0: "wrong_role_proof"}


@pytest.mark.parametrize(("letter", "ages"), [("a", "0 à 11"), ("b", "12 à 17")], ids=["subclause", "age-row"])
def test_article_7_amount_must_match_the_subclause_and_age_row(letter, ages):
    module = "be-bru/statutes/family_benefits/basic_amounts.yaml"
    rule = next(r for r in load_yaml(ROOT / module)["rules"]
                if r["name"] == "brussels_family_benefits_under_12_monthly_amount")
    proof = rule["metadata"]["proof"]["atoms"][0]["source"]
    proof["excerpt"] = f"Art. 7. {letter}) 150 euros pour un enfant bénéficiaire de {ages} ans ;"
    values, provenance, excluded = rule_timeline(rule, Path(module), {})
    assert values == {}
    assert provenance == {}
    assert excluded == {0: "wrong_role_proof"}


@pytest.mark.parametrize("field", ["table", "column", "row"])
def test_flattened_table_proof_must_identify_the_expected_cell(field):
    rule = next(r for r in load_yaml(ROOT / WALLONIA_GIFT)["rules"]
                if r["name"] == "wallonia_gift_tax_immovable_other_tax_scalar_limit_9")
    proof = rule["metadata"]["proof"]["atoms"][0]["source"]
    if field == "table":
        rule["source"] += " table I"
        proof["excerpt"] = "TABLEAU I " + proof["excerpt"]
        values, _, excluded = rule_timeline(rule, Path(WALLONIA_GIFT), {})
        assert values == {"2022-01-01": {"value": Decimal("0.40")}}
        assert excluded == {}
        proof["excerpt"] = proof["excerpt"].replace("TABLEAU I ", "TABLEAU II ")
    elif field == "column":
        rule["source"] = rule["source"].replace("other-person column", "direct/spouse/legal-cohabitant column")
        rule["versions"][0]["formula"] = "0.27"
    else:
        proof["excerpt"] = proof["excerpt"].replace("30 35.000", "40 35.000").replace("40 95.000", "41 95.000")
    values, provenance, excluded = rule_timeline(rule, Path(WALLONIA_GIFT), {})
    assert values == {}
    assert provenance == {}
    assert excluded == {0: "wrong_role_proof"}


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


@pytest.mark.parametrize("evidence", ["source", "excerpt", "both"])
def test_birth_event_date_is_not_a_timeline_start(source_rules, evidence):
    module = "be/regulations/health_insurance/birth_leave/indemnity_rates.yaml"
    rule = source_rules[module, "belgium_birth_leave_article_30_total_days"]
    version = rule["versions"][0]
    if evidence == "source":
        proof = rule["metadata"]["proof"]["atoms"][0]
        proof = dict(proof, source=dict(proof["source"], excerpt="Le congé est de vingt jours."))
        rule = dict(rule, metadata={"proof": {"atoms": [proof]}})
    elif evidence == "excerpt":
        rule = dict(rule, source="Employment-contracts law, article 30 section 2")

    values, _, excluded = rule_timeline(rule, Path(module), {})
    birth_day, lookup_day = "2022-12-31", "2023-01-01"
    assert birth_day < version["effective_from"] <= lookup_day
    latest = max((day for day in values if day <= lookup_day), default=None)
    assert latest is None
    assert excluded == {0: "condition_date"}


def test_birth_event_year_is_not_a_timeline_window():
    rule = synthetic_rule((
        {"effective_from": "2026-01-01", "formula": 20},
        "For births in calendar year 2026, the leave lasts 20 days.",
    ), dtype="Integer")
    values, _, excluded = rule_timeline(rule, Path("example.yaml"), {})
    assert values == {}
    assert excluded == {0: "condition_date"}


def test_model_backdate_has_no_legal_start(source_rules, excluded_versions):
    module = "be/statutes/social_security/non_labour_income_contributions.yaml"
    rule_id = "belgium_health_insurance_article_191_pension_withholding_rate"
    values, _, excluded = rule_timeline(source_rules[module, rule_id], Path(module), {})
    assert values == {}
    assert excluded == {0: "model_backdate"}
    assert excluded_versions[module, rule_id, 0] == "model_backdate"


def test_individual_decision_proof_is_excluded(source_rules, exported_leaves, excluded_versions):
    module = "be/statutes/family_benefits/birth_allowance.yaml"
    rule_id = "belgium_family_benefits_birth_allowance_flanders_2025_amount"
    values, provenance, excluded = rule_timeline(source_rules[module, rule_id], Path(module), {})
    assert not values and not provenance
    assert excluded == {0: "individual_decision_proof"}
    assert (module, rule_id) not in exported_leaves
    assert excluded_versions[module, rule_id, 0] == "individual_decision_proof"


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
    ("be-dg/statutes/family_benefits/amounts.yaml",
     "german_speaking_community_family_benefits_2025_annual_supplement_amount",
     "2025-01-01", Decimal("62.55"), "2025-12-31", "2026-01-01"),
])
def test_documented_windows(exported_leaves, module, rule_id, start, value, last, stop):
    _, leaf = exported_leaves[module, rule_id]
    assert leaf["values"] == {start: {"value": value}, stop: {"value": None}}
    assert leaf["metadata"]["provenance"][start]["effective_to"] == last


@pytest.mark.parametrize(("module", "rule_id", "year", "value"), [
    ("be/statutes/income_tax/benefits/company_car.yaml",
     "belgium_company_car_petrol_lpg_natural_gas_reference_co2_2026", 2026, 70),
    ("be/statutes/income_tax/benefits/company_car.yaml",
     "belgium_company_car_diesel_reference_co2_2026", 2026, 58),
    ("be-vlg/statutes/property_tax/immovable_withholding.yaml",
     "flanders_immovable_withholding_material_equipment_2026_rate", 2026, Decimal("0.0209")),
    ("be-vlg/statutes/property_tax/immovable_withholding.yaml",
     "flanders_immovable_withholding_child_reduction_2026_amount", 2026, Decimal("8.80")),
    ("be/statutes/income_tax/individual/tax_free_amount.yaml",
     "belgium_pit_base_tax_free_amount", 2025, 10910),
])
def test_scoped_years_end_carry_forward(source_rules, module, rule_id, year, value):
    rule = source_rules[module, rule_id]
    values, provenance, excluded = rule_timeline(rule, Path(module), {})
    start = f"{year}-01-01"
    assert excluded == {}
    assert values == {start: {"value": value}, f"{year + 1}-01-01": {"value": None}}
    assert provenance[start]["effective_to"] == f"{year}-12-31"


def test_birth_allowance_pre_indexation_month_lacks_a_stop_day(source_rules):
    module = "be/statutes/family_benefits/birth_allowance.yaml"
    real_rule = source_rules[module, "belgium_family_benefits_birth_allowance_flanders_2025_amount"]
    rule = synthetic_rule(({"effective_from": "2025-01-01", "formula": 27}, "Montant de 27 euros."))
    rule["source"] = real_rule["source"]
    rule["metadata"]["proof"]["atoms"][0]["source"]["corpus_citation_path"] = "be/statute/example/article/9"
    values, _, excluded = rule_timeline(rule, Path(module), {})
    assert values == {}
    assert excluded == {0: "unreadable_validity_window"}


def test_exact_pre_indexation_date_gives_exclusive_stop():
    rule = synthetic_rule(({"effective_from": "2025-01-01", "formula": 27}, "Montant de 27 euros."))
    rule["source"] = "Example article 5, birth allowance in force before 1 September 2025 indexation"
    values, provenance, excluded = rule_timeline(rule, Path("example.yaml"), {})
    assert excluded == {}
    assert values == {"2025-01-01": {"value": 27}, "2025-09-01": {"value": None}}
    assert provenance["2025-01-01"]["effective_to"] == "2025-08-31"


@pytest.mark.parametrize("scope", [
    "income year 2025 / assessment year 2027",
    "calendar years 2025/26",
    "calendar years 2025—2026",
])
def test_ambiguous_named_year_windows_are_excluded(scope):
    rule = synthetic_rule(({"effective_from": "2025-01-01", "formula": 27}, "Montant de 27 euros."))
    rule["source"] = f"Example article 5, {scope}"
    values, _, excluded = rule_timeline(rule, Path("example.yaml"), {})
    assert values == {}
    assert excluded == {0: "unreadable_validity_window"}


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


@pytest.mark.parametrize(("rule_source", "heading"), [
    ("Example Article 5 and Article 7", 5),
    ("Example Article 5 and Article 7", 7),
    ("Example Article 5 and 7", 5),
    ("Example Article 5", 7),
])
def test_article_fallback_requires_one_reference_matching_the_excerpt(rule_source, heading):
    rule = synthetic_rule((
        {"effective_from": "2026-01-01", "formula": 27},
        f"Article {heading}. Le montant est de 27 euros.",
    ))
    rule["source"] = rule_source
    atom_source = rule["metadata"]["proof"]["atoms"][0]["source"]
    atom_source["corpus_citation_path"] = "be/statute/loi/example/block-1"
    values, _, excluded = rule_timeline(rule, Path("example.yaml"), {})
    assert values == {}
    assert excluded == {0: "missing_article_reference"}

    rule["source"] = f"Example Article {heading}"
    values, provenance, excluded = rule_timeline(rule, Path("example.yaml"), {})
    assert values == {"2026-01-01": {"value": 27}}
    assert provenance["2026-01-01"]["article_reference"] == f"article {heading}"
    assert excluded == {}

    rule["source"] += " inserting Article 9"
    values, provenance, excluded = rule_timeline(rule, Path("example.yaml"), {})
    assert values == {"2026-01-01": {"value": 27}}
    assert provenance["2026-01-01"]["article_reference"] == f"article {heading}"
    assert excluded == {}


@pytest.mark.parametrize("amount", ["-27", "- 27", "−27"])
def test_money_proof_preserves_the_sign(amount):
    rule = synthetic_rule((
        {"effective_from": "2026-01-01", "formula": 27},
        f"Le montant est de {amount} euros.",
    ))
    values, _, excluded = rule_timeline(rule, Path("example.yaml"), {})
    assert values == {}
    assert excluded == {0: "numeric_excerpt_mismatch"}

    rule["versions"][0]["formula"] = -27
    values, _, excluded = rule_timeline(rule, Path("example.yaml"), {})
    assert values == {"2026-01-01": {"value": -27}}
    assert excluded == {}


@pytest.mark.parametrize(("percentage", "whole_rate", "ratio"), [
    ("3", 3, Decimal("0.03")),
    ("-3", -3, Decimal("-0.03")),
])
def test_percent_proof_matches_only_the_normalized_ratio(percentage, whole_rate, ratio):
    rule = synthetic_rule((
        {"effective_from": "2026-01-01", "formula": whole_rate},
        f"Le taux est de {percentage} %.",
    ), dtype="Rate")
    values, _, excluded = rule_timeline(rule, Path("example.yaml"), {})
    assert values == {}
    assert excluded == {0: "numeric_excerpt_mismatch"}

    rule["versions"][0]["formula"] = ratio
    values, _, excluded = rule_timeline(rule, Path("example.yaml"), {})
    assert values == {"2026-01-01": {"value": ratio}}
    assert excluded == {}


def test_list_bullets_do_not_change_money_signs():
    rule = synthetic_rule((
        {"effective_from": "2026-01-01", "formula": 27},
        "Les montants sont : - 27 euros pour la première catégorie ; "
        "- 28 euros pour la deuxième catégorie. "
        "Le montant de la dernière catégorie est de -27 euros.",
    ))
    values, _, excluded = rule_timeline(rule, Path("example.yaml"), {})
    assert values == {"2026-01-01": {"value": 27}}
    assert excluded == {}


def test_arithmetic_subtraction_does_not_change_operand_signs():
    rule = synthetic_rule((
        {"effective_from": "2026-01-01", "formula": -27},
        "Le montant est de 27 euros. La formule retient (P - 27). "
        "Le minimum est de - 27 euros.",
    ))
    values, _, excluded = rule_timeline(rule, Path("example.yaml"), {})
    assert values == {"2026-01-01": {"value": -27}}
    assert excluded == {}

    rule["versions"][0]["formula"] = 27
    values, _, excluded = rule_timeline(rule, Path("example.yaml"), {})
    assert values == {}
    assert excluded == {0: "ambiguous_excerpt"}


def test_blank_tax_table_cells_do_not_change_rate_signs():
    excerpt = (
        "Entre autres personnes De à inclus a b a b EUR EUR p.c. EUR p.c. EUR "
        "0,01 150.000 3 - 9 - Pour l'application de la règle."
    )
    rule = {"source": "Example Article 5, other-person column"}
    assert occurrences(excerpt, Decimal(9), rule) == []
    occurrence, = occurrences(excerpt, Decimal("0.09"), rule)
    assert excerpt[occurrence.start:occurrence.end] == "9"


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
