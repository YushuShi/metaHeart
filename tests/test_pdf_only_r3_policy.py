"""Terminal PDF-only policy is a source decision and never a paid R3 call."""
import copy
import json
import pytest
from scripts import dual_screening as screening
from scripts import pdf_only_source_policy as proof_policy
from scripts import monthly_evidence_update as monthly
from test_dual_screening import extraction, jbi_answers, runtimes


def second_packet():
    context = {
        'context_id': '123|Tomato|Prostate cancer', 'pmid': '123', 'pmcid': 'PMC123',
        'title': 'Example', 'exposure': 'Tomato', 'cancer': 'Prostate cancer',
        'eligibility': 'INCLUDE', 'needs_full_text': True, 'full_text_eligible': True,
        'extraction': screening._normalise_extraction(extraction()),
        'jbi': screening._strict_jbi(jbi_answers(yes=5)),
    }
    return {'schema_version': 2, 'track': 'chatgpt', 'model': screening.CHATGPT_SECOND_MODEL,
            'protocol_version': screening.SCREENING_PROTOCOL_VERSION,
            'input_digest': 'a' * 64, 'results': [context]}


def xml_stub(pmid='123', pmcid='PMC123', body='This article is available only as a PDF.'):
    return (f'<article><front><article-meta><article-id pub-id-type="pmid">{pmid}</article-id>'
            f'<article-id pub-id-type="pmcid">{pmcid}</article-id><title-group><article-title>Example</article-title>'
            f'</title-group></article-meta></front><body><p>{body}</p></body></article>').encode()


def pdf_source(with_proof=True):
    value = {'status': 'full_text', 'text': 'Complete PDF methods, results, and discussion. ' * 100,
            'error': '', 'prevalidated': True, 'source_format': 'pmc_pdf', 'source_route': 'pdf',
            'raw_sha256': 'a' * 64, 'validation_digest': 'b' * 64,
            'receipt_ledger_sha256': 'c' * 64}
    if with_proof:
        value['pdf_only_proof'] = proof_policy.prove(xml_stub(), 'xml', pmcid='PMC123', pmid='123', title='Example')
    return value


def test_pdf_only_is_terminal_without_model_call_and_reuses_sealed_result(tmp_path):
    configured, api, _ = runtimes([], [])
    second = second_packet()
    packet = screening.run_full_text_track(tmp_path, second, {'PMC123': pdf_source()}, configured['chatgpt'])
    result = packet['results'][0]
    assert result['final_status'] == 'EXCLUDE'
    assert result['exclusion_code'] == 'R3-PDF-ONLY'
    assert result['third_round_status'] == 'SKIPPED_PDF_ONLY'
    assert result['third_round_model'] is None
    assert result['full_text_characters_reviewed'] == 0
    assert packet['usage']['calls'] == 0 and api.calls == []
    assert 'regardless of publication age' in result['reason']
    assert result['extraction'] == second['results'][0]['extraction']
    original_bytes = (tmp_path / 'chatgpt_full_text_review.json').read_bytes()
    assert screening.run_full_text_track(tmp_path, second, {'PMC123': pdf_source()}, configured['chatgpt']) == packet
    assert (tmp_path / 'chatgpt_full_text_review.json').read_bytes() == original_bytes
    assert api.calls == []


def test_pdf_only_exclusion_rejects_source_or_result_tampering(tmp_path):
    configured, _, _ = runtimes([], [])
    second = second_packet()
    packet = screening.run_full_text_track(tmp_path, second, {'PMC123': pdf_source()}, configured['chatgpt'])
    for field, value in [('third_round_model', 'gpt-5.6-luna'), ('model_calls', 1),
                         ('exclusion_code', 'S2-REVIEW'), ('source_format_exclusion_manifest_sha256', 'f' * 64)]:
        changed = copy.deepcopy(packet)
        changed.pop('packet_seal_version', None); changed.pop('packet_sha256', None)
        changed['results'][0][field] = value
        with pytest.raises(screening.ScreeningValidationError):
            screening.validate_full_text_packet_lineage(second, changed, 'chatgpt', screening.CHATGPT_FULL_TEXT_MODEL)


def test_unverified_pdf_label_and_retryable_missing_source_are_not_exclusions(tmp_path):
    assert not screening.is_pdf_only_r3_source({'source_route': 'pdf', 'source_format': 'pmc_pdf'})
    configured, api, _ = runtimes([], [])
    with pytest.raises(screening.ScreeningValidationError, match='retry retrieval'):
        screening.run_full_text_track(tmp_path, second_packet(),
            {'PMC123': {'status': 'fetch_failed', 'text': '', 'error': 'TimeoutError: retry'}},
            configured['chatgpt'])
    assert api.calls == []
    assert not (tmp_path / 'chatgpt_full_text_review.json').exists()
    progress = json.loads((tmp_path / 'chatgpt_full_text_review_progress.json').read_text())
    assert progress['status'] == 'blocked_incomplete_pmc_source'


def test_policy_only_checkpoint_resumes_with_zero_paid_calls(tmp_path, monkeypatch):
    configured, api, _ = runtimes([], [])
    original = screening._run_units_with_problem_deferral
    def interrupt(*args, **kwargs):
        raise RuntimeError('Synthetic interruption after durable policy shard')
    monkeypatch.setattr(screening, '_run_units_with_problem_deferral', interrupt)
    with pytest.raises(RuntimeError, match='Synthetic interruption'):
        screening.run_full_text_track(tmp_path, second_packet(), {'PMC123': pdf_source()}, configured['chatgpt'])
    monkeypatch.setattr(screening, '_run_units_with_problem_deferral', original)
    packet = screening.run_full_text_track(tmp_path, second_packet(), {'PMC123': pdf_source()}, configured['chatgpt'])
    assert packet['contexts'] == 1
    assert packet['usage']['calls'] == 0 and api.calls == []


def test_previously_sealed_pdf_model_review_is_preserved(tmp_path, monkeypatch):
    second = second_packet()
    raw = {'results': [{'context_id': second['results'][0]['context_id'],
        'status': 'EXCLUDE', 'exclusion_code': 'S2-WRONG-OUTCOME',
        'reason': 'This article studies prognosis.'}]}
    configured, api, _ = runtimes([raw], [])
    original = screening.is_pdf_source
    monkeypatch.setattr(screening, 'is_pdf_source', lambda source: False)
    packet = screening.run_full_text_track(tmp_path, second, {'PMC123': pdf_source(False)}, configured['chatgpt'])
    assert packet['usage']['calls'] == 1
    saved = (tmp_path / 'chatgpt_full_text_review.json').read_bytes()
    monkeypatch.setattr(screening, 'is_pdf_source', original)
    assert screening.run_full_text_track(tmp_path, second, {'PMC123': pdf_source(False)}, configured['chatgpt']) == packet
    assert (tmp_path / 'chatgpt_full_text_review.json').read_bytes() == saved
    assert len(api.calls) == 1


def test_verified_pdf_without_positive_proof_stays_retryable_and_zero_call(tmp_path):
    configured, api, _ = runtimes([], [])
    with pytest.raises(screening.ScreeningValidationError, match='PDF fallback alone'):
        screening.run_full_text_track(tmp_path, second_packet(), {'PMC123': pdf_source(False)}, configured['chatgpt'])
    assert api.calls == []
    assert not (tmp_path / 'chatgpt_full_text_review.json').exists()
    blocked = [json.loads(path.read_text()) for path in tmp_path.rglob('source_blocked.json')]
    assert blocked[0]['status'] == 'blocked_unproven_pdf_only_availability'
    assert blocked[0]['model_calls_this_attempt'] == 0


@pytest.mark.parametrize('body', [
    'A PDF is available.', 'This article is not available only as a PDF.',
    'The supplemental full text is available only as a PDF.',
    'This article is available in HTML and PDF.',
    'This article is available only as a PDF. ' + 'Readable methods and results. ' * 100,
])
def test_pdf_links_negation_and_readable_article_do_not_prove_pdf_only(body):
    assert proof_policy.prove(xml_stub(body=body), 'xml', pmcid='PMC123', pmid='123', title='Example') is None


@pytest.mark.parametrize('body', ['Full text is available in PDF format only.',
                                 'This article is available as a PDF only.'])
def test_affirmative_pdf_format_only_statement_is_recognized(body):
    assert proof_policy.prove(xml_stub(body=body), 'xml', pmcid='PMC123', pmid='123', title='Example') is not None


@pytest.mark.parametrize('pmid,pmcid', [('999', 'PMC123'), ('123', 'PMC999')])
def test_positive_proof_must_match_consuming_context_identity(tmp_path, pmid, pmcid):
    source = pdf_source()
    source['pdf_only_proof'] = proof_policy.prove(xml_stub(pmid, pmcid), 'xml', pmcid=pmcid, pmid=pmid, title='Example')
    configured, api, _ = runtimes([], [])
    with pytest.raises(screening.ScreeningValidationError, match='identity'):
        screening.run_full_text_track(tmp_path, second_packet(), {'PMC123': source}, configured['chatgpt'])
    assert api.calls == []
    with pytest.raises(screening.ScreeningValidationError, match='identity'):
        screening.prepare_full_text_sources(tmp_path, [second_packet()],
            lambda _: pytest.fail('No network'), lambda _: '', prevalidated_sources={'PMC123': source})


def test_official_xml_stub_is_captured_and_reused_offline(tmp_path):
    packet = second_packet()
    sources, requests = screening.prepare_full_text_sources(tmp_path, [packet],
        lambda _: xml_stub(), lambda _: pytest.fail('A proven availability stub is not article text'))
    assert requests == 1 and screening.is_pdf_only_r3_source(sources['PMC123'])
    frozen = (tmp_path / 'full_text/PMC123.pdf_only_proof.json').read_bytes()
    repeated, requests = screening.prepare_full_text_sources(tmp_path, [packet],
        lambda _: pytest.fail('No network on resume'), lambda _: pytest.fail('No parser on resume'))
    assert requests == 0 and repeated == sources
    assert (tmp_path / 'full_text/PMC123.pdf_only_proof.json').read_bytes() == frozen
    configured, api, _ = runtimes([], [])
    result = screening.run_full_text_track(tmp_path, packet, repeated, configured['chatgpt'])
    assert result['results'][0]['exclusion_code'] == 'R3-PDF-ONLY'
    assert result['usage']['calls'] == 0 and api.calls == []


def test_upstream_repair_snapshot_attaches_replayable_proof(tmp_path):
    source = pdf_source(False); source['official_source_xml'] = xml_stub()
    sources, requests = screening.prepare_full_text_sources(tmp_path, [second_packet()],
        lambda _: pytest.fail('No network'), lambda _: '', prevalidated_sources={'PMC123': source})
    assert requests == 0
    manifest = screening.full_text_source_manifest(sources, {'PMC123'})['PMC123']
    assert screening.is_pdf_only_r3_source(manifest)
    assert manifest['pdf_only_proof']['raw_source_utf8'].encode() == xml_stub()


def test_replayed_proof_tampering_is_rejected_before_dispatch(tmp_path):
    source = pdf_source(); source['pdf_only_proof']['raw_source_utf8'] = xml_stub(body='Ordinary full text.').decode()
    configured, api, _ = runtimes([], [])
    with pytest.raises(screening.ScreeningValidationError, match='PDF fallback alone'):
        screening.run_full_text_track(tmp_path, second_packet(), {'PMC123': source}, configured['chatgpt'])
    assert api.calls == []


def html_stub(pmid='123', pmcid='PMC123', statement='This article is available only as a PDF.'):
    url = f'https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/'
    return (f'<html><head><link rel="canonical" href="{url}">'
            f'<meta name="citation_fulltext_html_url" content="{url}">'
            f'<meta name="citation_pmid" content="{pmid}"><meta name="citation_title" content="Example">'
            f'<meta name="citation_pdf_url" content="{url}pdf/article.pdf"></head><body>'
            f'<div class="pmc-article-section" data-article-id="{pmcid}"><p>{statement}</p></div>'
            '</body></html>').encode()


def test_official_html_proof_is_replayed_with_title_and_canonical_identity(tmp_path):
    source = pdf_source(False); source['official_source_html'] = html_stub()
    sources, _ = screening.prepare_full_text_sources(tmp_path, [second_packet()],
        lambda _: pytest.fail('No network'), lambda _: '', prevalidated_sources={'PMC123': source})
    assert screening.is_pdf_only_r3_source(sources['PMC123'])
    for raw in [html_stub(pmid='999'), html_stub(pmcid='PMC999'),
                html_stub().replace(b'content="Example"', b'content="Another article"'),
                html_stub(statement='The PDF can also be downloaded.')]:
        assert proof_policy.prove(raw, 'html', pmcid='PMC123', pmid='123', title='Example') is None


def test_final_consumer_rejects_cross_article_positive_proof(tmp_path):
    configured, _, _ = runtimes([], [])
    second = second_packet()
    packet = screening.run_full_text_track(tmp_path, second, {'PMC123': pdf_source()}, configured['chatgpt'])
    source = copy.deepcopy(packet['source_manifest']['PMC123'])
    source['pdf_only_proof'] = proof_policy.prove(xml_stub('999'), 'xml', pmcid='PMC123', pmid='999', title='Example')
    changed = copy.deepcopy(packet['results'][0])
    changed['source_format_exclusion_manifest_sha256'] = screening.stable_json_digest(source)
    with pytest.raises(screening.ScreeningValidationError, match='identity'):
        screening._validate_pdf_only_r3_exclusion(changed, second['results'][0], source)


def test_monthly_policy_only_run_does_not_configure_model_client(tmp_path, monkeypatch):
    (tmp_path / 'chatgpt_second_screen.json').write_text(json.dumps(second_packet()))
    monkeypatch.setattr(monthly, 'require_candidate_generation_ready', lambda _: None)
    monkeypatch.setattr(monthly, '_screening_track_names', lambda *_: ('chatgpt',))
    monkeypatch.setattr(screening, 'configure_runtime', lambda *_: pytest.fail('No model client for PDF-only policy'))
    result = monthly.full_text_review(tmp_path, fetcher=lambda _: xml_stub(),
                                     parser=lambda _: pytest.fail('No article extraction for PDF-only stub'))
    assert result['usage']['calls'] == 0
    assert result['results'][0]['third_round_status'] == 'SKIPPED_PDF_ONLY'


def test_short_readable_body_and_nested_article_are_not_pdf_only_stubs():
    raw = xml_stub().replace(b'</body>', b'<sec><title>Results</title><p>A short readable article.</p></sec></body>')
    assert proof_policy.prove(raw, 'xml', pmcid='PMC123', pmid='123', title='Example') is None


def test_quoted_other_article_cannot_establish_own_pdf_only_availability():
    raw = xml_stub().replace(b'<p>', b'<disp-quote><p>').replace(b'</p>', b'</p></disp-quote>')
    assert proof_policy.prove(raw, 'xml', pmcid='PMC123', pmid='123', title='Example') is None
    raw = html_stub().replace(b'<p>', b'<blockquote><p>').replace(b'</p>', b'</p></blockquote>')
    assert proof_policy.prove(raw, 'html', pmcid='PMC123', pmid='123', title='Example') is None
    raw = xml_stub().replace(b'</body>', b'<sub-article><body><p>Another article.</p></body></sub-article></body>')
    assert proof_policy.prove(raw, 'xml', pmcid='PMC123', pmid='123', title='Example') is None
