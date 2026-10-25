from copy import deepcopy
import unittest
import json
import tempfile
from pathlib import Path
from cohort_identity import enrich_cohort_records, normalize_cohort_name, record_metadata_key, select_latest_cohort_records


def row(pmid, name, date, **values):
    return {'PMID': str(pmid), 'Cohort Name': name, 'publication_date': date, **values}


class CohortIdentityTests(unittest.TestCase):
    def test_nhs_aliases_keep_numbered_rounds_distinct(self):
        self.assertEqual(normalize_cohort_name("Nurses’ Health Study II (NHS II)"), 'nhs 2')
        self.assertEqual(normalize_cohort_name('NHS 2'), 'nhs 2')
        self.assertEqual(normalize_cohort_name('NHS'), 'nhs 1')
        self.assertEqual(normalize_cohort_name('NHS III'), 'nhs 3')

    def test_explicit_round_in_dict_and_exact_record_registry_overrides_paper_union(self):
        self.assertEqual(normalize_cohort_name({'cohort_id': 'NHS', 'round': 'II'}), 'nhs 2')
        self.assertEqual(normalize_cohort_name({'name': 'NHS III', 'round': 'III'}), 'nhs 3')
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'data').mkdir()
            registry = {'records': {'1': {'cohort_names': ['NHS II', 'HPFS'],
                'publication_date': '2000', 'row_cohort_names': {'effect-a': ['NHS II'], 'effect-b': ['HPFS']}}}}
            (root / 'data/cohort_registry.json').write_text(json.dumps(registry))
            rows = [row(1, '', '', **{'Effect ID': 'effect-a'}),
                    row(1, '', '', **{'Effect ID': 'effect-b'}), row(2, 'NHS II', '2020')]
            selected, _ = select_latest_cohort_records(rows, repo_root=root)
            self.assertEqual([r.get('Effect ID', r['PMID']) for r in selected], ['effect-b', '2'])

    def test_enrichment_copies_names_dates_provenance_and_removes_stale_flags(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'data').mkdir()
            registry = {'records': {'1': {'cohort_names': [{'name': 'HPFS'}],
                'publication_date': '2020-05-01', 'status': 'identified', 'provenance': {'source': 'saved'},
                'row_cohort_names': {'a': [{'canonical_name': "Nurses' Health Study II", 'cohort_id': 'NHS', 'round': 'II'}]}}}}
            (root / 'data/cohort_registry.json').write_text(json.dumps(registry))
            rows = [{'PMID': '1', 'Effect ID': 'a', 'Year': 2020, 'cohort_latest_excluded': True, 'details': {'keep': 1}}]
            original = deepcopy(rows)
            result = enrich_cohort_records(rows, repo_root=root)
            self.assertEqual(result[0]['Cohort Name'], "Nurses' Health Study II")
            self.assertEqual(result[0]['Cohort Publication Date'], '2020-05-01')
            self.assertEqual(result[0]['cohort_provenance']['identity_source'], 'registry_exact_record')
            self.assertNotIn('cohort_latest_excluded', result[0])
            result[0]['details']['keep'] = 2
            self.assertEqual(rows, original)

    def test_persisted_record_key_is_stable_across_enrichment_and_mutable_settings(self):
        source = {'PMID': '123', 'Study': 'Example 2020', 'Population': 'NHS II', 'Gender': 'female',
                  'Effect Type': 'RR', 'Effect Size': '0.70', 'Lower CI': '.50', 'Upper CI': '.9'}
        same = {**source, 'Effect Size': .7, 'Lower CI': .5, 'Upper CI': .9, 'Sample Size': 999,
                'Estimated Cases': 100, 'cohort_latest_excluded': True, 'cohort_name': 'NHS II'}
        self.assertEqual(record_metadata_key(source), record_metadata_key(same))
        self.assertEqual(record_metadata_key(source), record_metadata_key(enrich_cohort_records([source])[0]))
        self.assertNotEqual(record_metadata_key(source), record_metadata_key({**source, 'Population': 'HPFS'}))
        self.assertEqual(record_metadata_key({**source, 'Effect ID': 'effect-a'}), 'id:effect-a')

    def test_saved_per_record_metadata_is_returned_with_a_stable_reference(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'data').mkdir()
            source = {'PMID': '123', 'Effect ID': 'effect-a'}
            stored = {'pmid': '123', 'cohort_names': [{'name': 'NHS II'}], 'status': 'identified',
                      'source_records': [{'cache_path': 'saved.json', 'row_index': 1}]}
            (root / 'data/cohort_record_metadata.json').write_text(json.dumps({'records': {'id:effect-a': stored}, 'record_aliases': {}}))
            result = enrich_cohort_records([source], repo_root=root)[0]
            self.assertEqual(result['cohort_record_metadata_id'], 'id:effect-a')
            self.assertEqual(result['cohort_record_metadata'], stored)
            result['cohort_record_metadata']['status'] = 'changed locally'
            self.assertEqual(enrich_cohort_records([source], repo_root=root)[0]['cohort_record_metadata']['status'], 'identified')

    def test_verified_registry_date_precision_overrides_raw_padded_dates(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'data').mkdir()
            registry = {'records': {'1': {'cohort_names': ['NHS II'], 'publication_date': '2020-01-01',
                'publication_date_precision': 'year'}, '2': {'cohort_names': ['NHS II'],
                'publication_date': '2020-07-01', 'publication_date_precision': 'day'}}}
            (root / 'data/cohort_registry.json').write_text(json.dumps(registry))
            rows = [row(1, 'NHS II', '2020-01-01'), row(2, 'NHS II', '2020-07-01')]
            selected, _ = select_latest_cohort_records(rows, repo_root=root)
            self.assertEqual(len(selected), 2)
            self.assertEqual(enrich_cohort_records(rows, repo_root=root)[0]['Cohort Publication Date'], '2020')

    def test_slugged_possessives_match_written_cohort_names(self):
        self.assertEqual(normalize_cohort_name({'cohort_id': 'women_s_health_initiative'}), normalize_cohort_name("Women's Health Initiative"))
        self.assertEqual(normalize_cohort_name({'cohort_id': 'women_s_health_study'}), normalize_cohort_name("Women's Health Study"))

    def test_round_already_in_middle_of_name_is_not_appended_again(self):
        for name in ['Cancer Prevention Study II Nutrition Cohort', 'Whitehall II Study', 'Cancer Prevention Study 2 Nutrition Cohort']:
            self.assertEqual(normalize_cohort_name({'name': name, 'round': 'II'}), normalize_cohort_name(name))
            enriched = enrich_cohort_records([{'PMID': '000', 'cohort_names': [{'name': name, 'round': 'II'}]}])[0]
            self.assertEqual(enriched['Cohort Name'], name)
        self.assertNotEqual(normalize_cohort_name({'name': 'Whitehall Study', 'round': 'II'}), normalize_cohort_name('Whitehall Study'))
        self.assertEqual(normalize_cohort_name('Adventist Health Study 2 II'), normalize_cohort_name('Adventist Health Study II'))
        self.assertEqual(normalize_cohort_name('CPS3III'), normalize_cohort_name('CPS 3'))

    def test_safe_full_names_and_acronyms_preserve_distinct_multiethnic_studies(self):
        self.assertEqual(normalize_cohort_name('National Institutes of Health-AARP Diet and Health Study'), normalize_cohort_name('NIH-AARP'))
        self.assertEqual(normalize_cohort_name('Multi-Ethnic Cohort Study'), normalize_cohort_name('MEC'))
        self.assertEqual(normalize_cohort_name('Multi-Ethnic Study of Atherosclerosis'), normalize_cohort_name('MESA'))
        self.assertNotEqual(normalize_cohort_name('Multi-Ethnic Cohort'), normalize_cohort_name('Multi-Ethnic Study of Atherosclerosis'))
        self.assertNotEqual(normalize_cohort_name('EPIC Norfolk'), normalize_cohort_name('EPIC Oxford'))

    def test_missing_sex_and_raw_parent_labels_do_not_exempt_comparable_cohort_rows(self):
        rows = [row(1, 'NHS II', '2010', Gender='-', Exposure='Child A'),
                row(2, 'NHS II', '2020', Gender='Female', Exposure='Child B')]
        inventory, _ = select_latest_cohort_records(rows)
        self.assertEqual(len(inventory), 2)
        comparison, _ = select_latest_cohort_records(rows, group_fields=[])
        self.assertEqual([r['PMID'] for r in comparison], ['2'])
        rows[1]['Exposure'] = 'Child A'
        default, _ = select_latest_cohort_records(rows)
        self.assertEqual([r['PMID'] for r in default], ['2'])

    def test_current_embedded_and_nonnumeric_round_labels_are_not_duplicated(self):
        for name, round_ in [('HUNT2', 'II'), ('HUNT3', 'III'), ('KORA F4 Study', 'F4'),
                             ('KORA S2', 'S2'), ('Korean NHANES V', 'V'),
                             ('NHANES 2013-2015', '2013-2015'), ('Cohort version 2.0', '2.0')]:
            row = {'PMID': '000', 'cohort_names': [{'canonical_name': name, 'round': round_}]}
            self.assertEqual(enrich_cohort_records([row])[0]['Cohort Name'], name)

    def test_current_registry_correction_replaces_stale_derived_client_names(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'data').mkdir()
            path = root / 'data/cohort_registry.json'
            path.write_text(json.dumps({'records': {'1': {'cohort_names': ['CARDIA'], 'status': 'identified'}}}))
            old = enrich_cohort_records([{'PMID': '1', 'Effect ID': 'effect-a'}], repo_root=root)[0]
            self.assertEqual(old['Cohort Name'], 'CARDIA')
            path.write_text(json.dumps({'records': {'1': {'cohort_names': [], 'status': 'not_reported'}}}))
            corrected = enrich_cohort_records([old], repo_root=root)[0]
            self.assertEqual(corrected['Cohort Name'], '')
            rows, audit = select_latest_cohort_records([old, row(2, 'CARDIA', '2025')], repo_root=root)
            self.assertEqual(len(rows), 2)
            self.assertEqual(audit['unknown_cohort_rows'], 1)
            saved = enrich_cohort_records([{'PMID': '1', 'Cohort Name': 'True saved name'}], repo_root=root)[0]
            self.assertEqual(saved['Cohort Name'], 'True saved name')

    def test_off_keeps_every_record_and_does_not_mutate(self):
        rows = [row(1, 'NHS II', '2000'), row(2, 'NHS II', '2020')]
        original = deepcopy(rows)
        selected, audit = select_latest_cohort_records(rows, False)
        self.assertEqual(selected, rows)
        self.assertEqual(audit['excluded_rows'], 0)
        self.assertEqual(rows, original)

    def test_unknowns_rounds_tied_dates_and_same_paper_rows_retained(self):
        rows = [row(1, 'NHS II', '2000'), row(2, 'NHS II', '2020-01-01'),
                row(2, 'NHS II', '2020-01-01'), row(3, 'NHS II', '2020-01-01'),
                row(4, 'NHS III', '1990'), row(5, '', '2000'), row(6, 'NHS II', '')]
        original = deepcopy(rows)
        selected, audit = select_latest_cohort_records(rows)
        self.assertEqual([r['PMID'] for r in selected], ['2', '2', '3', '4', '5', '6'])
        self.assertEqual(audit['unknown_cohort_rows'], 1)
        self.assertEqual(audit['unknown_date_rows'], 1)
        self.assertEqual(rows, original)

    def test_imprecise_dates_overlap_conservatively(self):
        rows = [row(1, 'NHS', '2020'), row(2, 'NHS', '2020-05-01')]
        selected, _ = select_latest_cohort_records(rows)
        self.assertEqual(len(selected), 2)
        rows.append(row(3, 'NHS', '2021-01-01'))
        selected, _ = select_latest_cohort_records(rows)
        self.assertEqual([r['PMID'] for r in selected], ['3'])

    def test_exact_multi_cohort_sets_and_sex_strata(self):
        rows = [row(1, 'NHS II; HPFS', '2000'), row(2, 'NHS II', '2020'),
                row(3, 'HPFS; NHS II', '2021'),
                row(4, 'NHS II', '2010', Gender='Female'),
                row(5, 'NHS II', '2025', Gender='Male')]
        selected, audit = select_latest_cohort_records(rows)
        self.assertEqual([r['PMID'] for r in selected], ['5'])
        separate, _ = select_latest_cohort_records(rows, group_fields=['Gender'])
        self.assertEqual([r['PMID'] for r in separate], ['3', '4', '5'])
        self.assertEqual(audit['multi_cohort_rows'], 2)

    def test_combined_estimate_stays_whole_and_disjoint_older_cohort_can_return(self):
        rows = [row(1, 'HPFS', '2000'), row(2, 'NHS II; HPFS', '2010'), row(3, 'NHS II', '2020')]
        original = deepcopy(rows)
        selected, audit = select_latest_cohort_records(rows)
        self.assertEqual([r['PMID'] for r in selected], ['1', '3'])
        self.assertEqual(audit['excluded'][0]['pmid'], '2')
        self.assertEqual(audit['excluded'][0]['overlapping_cohort_ids'], ['nhs 2'])
        self.assertEqual(rows, original)

    def test_newer_combined_estimate_supersedes_both_older_individual_cohorts(self):
        rows = [row(1, 'HPFS', '2000'), row(2, 'NHS II', '2010'), row(3, 'NHS II; HPFS', '2020')]
        selected, audit = select_latest_cohort_records(rows)
        self.assertEqual([r['PMID'] for r in selected], ['3'])
        self.assertEqual(audit['excluded_rows'], 2)


if __name__ == '__main__':
    unittest.main()
