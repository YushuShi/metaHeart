import copy
import hashlib
import http.client
import json
import tempfile
import threading
import time
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import app as webapp
from Bio.Entrez.Parser import ValidationError as EntrezValidationError
from scripts import dual_screening as screening
from scripts import monthly_evidence_update as monthly


def jbi_answers(yes=6, total=11):
    answers = {}
    for index in range(1, 14):
        if index > total:
            answers[f"q{index}"] = "NA"
        else:
            answers[f"q{index}"] = "Yes" if index <= yes else "No"
    return {"checklist_type": "cohort", "answers": answers}


def evidence_entry(excerpt, source="abstract", url="https://pubmed.ncbi.nlm.nih.gov/123/"):
    return {
        "excerpt": excerpt,
        "source": source,
        "url": url,
        "location": "Abstract results",
    }


def extraction(*, country="Sweden", cases=132, subtype="whole_food"):
    evidence = {field: None for field in screening.EVIDENCE_FIELDS}
    evidence.update(
        {
            "sample_size": evidence_entry("The cohort included 1,000 participants."),
            "cases": evidence_entry("During follow-up, 132 prostate cancers occurred."),
            "effect_size": evidence_entry("The adjusted hazard ratio was 0.82."),
            "confidence_interval": evidence_entry("The 95% confidence interval was 0.70 to 0.96."),
            "p_value": evidence_entry("The two-sided p value for this hazard ratio was 0.03."),
            "comparison": evidence_entry("Highest versus lowest tomato intake."),
            "design": evidence_entry("We conducted a prospective cohort study."),
            "timing": evidence_entry("Exposure was assessed before diagnosis."),
            "continent": evidence_entry("The study was conducted in Europe."),
            "ethnicity": None,
            "location": evidence_entry("Participants were recruited in Sweden."),
            "gender": None,
            "exposure_measurement": evidence_entry("Diet was measured using a food-frequency questionnaire."),
        }
    )
    if cases is None:
        evidence["cases"] = None
    return {
        "effect_size": 0.82,
        "effect_type": "HR",
        "ci_lower": 0.70,
        "ci_upper": 0.96,
        "p_value": 0.03,
        "ci_confidence_level": 95.0,
        "total_n": 1000,
        "cases": cases,
        "comparison_type": "Highest versus lowest",
        "design": "Prospective cohort",
        "timing": "Prediagnostic",
        "continent": "Europe",
        "country": country,
        "location": country if country else "NA",
        "ethnicity": "NA",
        "population": "Swedish adults" if country == "Sweden" else None,
        "gender": "NA",
        "exposure_subtype": subtype,
        "exposure_measurement_type": "dietary_intake",
        "exposure_classification_ambiguous": subtype == "mixed_or_unclear",
        "wald_inputs_same_estimate": True,
        "needs_inversion": False,
        "evidence": evidence,
    }


def candidate(title="Tomato intake and prostate cancer risk"):
    packet = {
        "schema_version": 1,
        "publication_date_start": "2026-07-01",
        "publication_date_end": "2026-07-31",
        "articles": [
            {
                "pmid": "123",
                "pmcid": "",
                "published_date": "2026-07-15",
                "title": title,
                "abstract": (
                    "A prospective study of tomato intake and incident prostate cancer. "
                    "We conducted a prospective cohort study. The cohort included 1,000 participants. "
                    "Diet was measured using a food-frequency questionnaire. Participants were recruited in Sweden. "
                    "Exposure was assessed before diagnosis. The study was conducted in Europe. "
                    "Highest versus lowest tomato intake. During follow-up, 132 prostate cancers occurred. "
                    "The adjusted hazard ratio was 0.82. The 95% confidence interval was 0.70 to 0.96. "
                    "The two-sided p value for this hazard ratio was 0.03."
                ),
                "mesh": ["Prostatic Neoplasms", "Solanum lycopersicum"],
                "authors": ["Example A"],
                "journal": "Example Journal",
                "pubmed_url": "https://pubmed.ncbi.nlm.nih.gov/123/",
                "candidate_contexts": [
                    {
                        "exposure": "Tomato",
                        "cancer": "Prostate cancer",
                        "outcome": "Incidence",
                    }
                ],
            }
        ],
    }
    terms = monthly.selected_exposure_terms(["Tomato"])
    searched_exposures = list(terms)
    packet.update(
        {
            "selected_exposures": ["Tomato"],
            "catalog": "combined",
            "revision_aware": False,
            "vocabulary_digest": monthly.exposure_vocabulary_digest(terms),
            "rescreen_saved_contexts": False,
            "searched_exposures": searched_exposures,
            "searched_contexts": monthly.discovery_context_manifest(
                searched_exposures
            ),
            "discovery_complete": True,
            "listed_exposures": len(searched_exposures),
            "disease_types": list(monthly.DISEASE_QUERIES),
            "disease_query_digest": monthly.disease_query_digest(),
        }
    )
    return packet


def current_discovery_candidate(
    packet=None,
    *,
    selected_exposures=("Vitamin K1",),
):
    packet = copy.deepcopy(packet or candidate())
    selected = list(selected_exposures)
    terms = monthly.selected_exposure_terms(selected)
    searched_exposures = list(terms)
    packet.update(
        {
            "selected_exposures": selected,
            "catalog": "combined",
            "revision_aware": False,
            "vocabulary_digest": monthly.exposure_vocabulary_digest(terms),
            "rescreen_saved_contexts": False,
            "searched_exposures": searched_exposures,
            "searched_contexts": monthly.discovery_context_manifest(
                searched_exposures
            ),
            "discovery_complete": True,
            "listed_exposures": len(searched_exposures),
            "disease_types": list(monthly.DISEASE_QUERIES),
            "disease_query_digest": monthly.disease_query_digest(),
        }
    )
    return packet


def candidate_with_pmids(*pmids):
    packet = candidate()
    template = packet["articles"][0]
    packet["articles"] = []
    for pmid in pmids:
        article = copy.deepcopy(template)
        article["pmid"] = str(pmid)
        article["title"] = f"Tomato intake and prostate cancer risk {pmid}"
        article["pubmed_url"] = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
        packet["articles"].append(article)
    return packet


def r2_candidates_with_context_counts(context_counts, *, first_pmid=9000):
    pmids = [str(first_pmid + index) for index in range(len(context_counts))]
    packet = candidate_with_pmids(*pmids)
    for article, context_count in zip(packet["articles"], context_counts):
        pmid = article["pmid"]
        article["candidate_contexts"] = [
            {
                "exposure": f"Exposure {pmid}-{index:02d}",
                "cancer": "Prostate cancer",
                "outcome": "Incidence",
            }
            for index in range(context_count)
        ]
    return packet


def first_payload(pmid, decision="PASS"):
    return {
        "results": [
            {
                "context_id": f"{pmid}|Tomato|Prostate cancer",
                "decision": decision,
                "reason": "The article is relevant." if decision == "PASS" else "The article is not relevant.",
            }
        ]
    }


def second_exclude_payload(pmid):
    return second_exclusion_payload(
        [f"{pmid}|Tomato|Prostate cancer"]
    )


def second_exclusion_payload(context_ids):
    return {
        "results": [
            {
                "context_id": context_id,
                "eligibility": "EXCLUDE",
                "exclusion_code": "S2-EXPOSURE-MISMATCH",
                "reason": "The requested exposure is not evaluated.",
                "extraction": None,
                "jbi": None,
            }
            for context_id in context_ids
        ]
    }


def second_include_payload(pmid, *, extracted=None):
    return {
        "results": [
            {
                "context_id": f"{pmid}|Tomato|Prostate cancer",
                "eligibility": "INCLUDE",
                "exclusion_code": None,
                "reason": "The eligible prospective study reports incidence.",
                "extraction": extracted or extraction(),
                "jbi": jbi_answers(),
            }
        ]
    }


def completed_first_packet(candidates, *, decision="PASS", model=None, track="chatgpt"):
    model = model or screening.CHATGPT_FIRST_MODEL
    expected = screening.expected_contexts(candidates)
    results = screening.validate_first(
        {
            "results": [
                {
                    "context_id": cid,
                    "decision": decision,
                    "reason": "The article is relevant."
                    if decision == "PASS"
                    else "The article is not relevant.",
                }
                for cid in expected
            ]
        },
        expected,
    )
    usage = screening.empty_usage(model)
    if results:
        usage["calls"] = 1
    return {
        "schema_version": 2,
        "created_at": screening.utc_now(),
        "track": track,
        "model": model,
        "protocol_version": screening.FIRST_SCREEN_PROTOCOL_VERSION,
        "input_digest": screening.first_input_digest(candidates, model),
        "source_candidates": len(candidates.get("articles", [])),
        "source_contexts": len(expected),
        "pass": sum(item["decision"] == "PASS" for item in results),
        "fail": sum(item["decision"] == "FAIL" for item in results),
        "usage": usage,
        "results": results,
    }


def full_text_contexts(count, *, pmcid="PMC123"):
    base_extraction = screening._normalise_extraction(extraction(cases=None))
    jbi = screening._strict_jbi(jbi_answers(yes=5))
    return [
        {
            "context_id": f"123|Exposure {index:02d}|Prostate cancer",
            "pmid": "123",
            "pmcid": pmcid,
            "published_date": "2026-07-15",
            "title": "Multi-context cardiovascular article",
            "authors": ["Example A"],
            "journal": "Journal",
            "pubmed_url": "https://pubmed.ncbi.nlm.nih.gov/123/",
            "exposure": f"Exposure {index:02d}",
            "cancer": "Prostate cancer",
            "outcome": "Incidence",
            "eligibility": "INCLUDE",
            "exclusion_code": None,
            "reason": "The abstract is eligible but incomplete.",
            "missing_key_fields": screening.missing_key_fields(base_extraction),
            "invalid_key_fields": screening.invalid_key_fields(base_extraction),
            "needs_full_text": True,
            "full_text_eligible": True,
            "extraction": copy.deepcopy(base_extraction),
            "jbi": copy.deepcopy(jbi),
        }
        for index in range(count)
    ]


def full_text_contexts_by_pmcid(count):
    contexts = full_text_contexts(count)
    for index, context in enumerate(contexts):
        pmid = str(123 + index)
        context["pmid"] = pmid
        context["pmcid"] = f"PMC{pmid}"
        context["context_id"] = (
            f"{pmid}|{context['exposure']}|{context['cancer']}"
        )
        context["pubmed_url"] = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
    return contexts


def second_packet_for_full_text(contexts, *, sealed=False):
    packet = {
        "schema_version": 2,
        "created_at": screening.utc_now(),
        "track": "chatgpt",
        "model": screening.CHATGPT_SECOND_MODEL,
        "protocol_version": screening.SCREENING_PROTOCOL_VERSION,
        "input_digest": "a" * 64,
        "results": copy.deepcopy(contexts),
    }
    if sealed:
        packet["packet_seal_version"] = 1
        packet["packet_sha256"] = screening.stable_json_digest(packet)
    return packet


def full_text_exclusion_payload(context_ids):
    return {
        "results": [
            {
                "context_id": context_id,
                "status": "EXCLUDE",
                "exclusion_code": "S2-NO-TARGET-ESTIMATE",
                "reason": "The complete article does not report the requested estimate.",
                "extraction": None,
                "jbi": None,
            }
            for context_id in context_ids
        ]
    }


class FakeResponses:
    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        payload = self.payloads.pop(0)
        if isinstance(payload, BaseException):
            raise payload
        return SimpleNamespace(
            output_text=json.dumps(payload),
            usage=SimpleNamespace(input_tokens=10, output_tokens=5),
        )


class PromptAwareConcurrentResponses:
    """Return the exact R1 contexts in each prompt and measure call overlap."""

    def __init__(
        self,
        *,
        barrier_parties=0,
        completion_delays=None,
        invalid_first_contexts=(),
    ):
        self.calls = []
        self.contexts_by_call = []
        self.completed_contexts_by_call = []
        self.active = 0
        self.max_active = 0
        self.lock = threading.Lock()
        self.completion_delays = completion_delays or {}
        self.invalid_first_contexts = set(invalid_first_contexts)
        self.attempts_by_first_context = Counter()
        self.barrier = (
            threading.Barrier(barrier_parties) if barrier_parties else None
        )

    def create(self, **kwargs):
        articles_source = kwargs["input"].split("ARTICLES:\n", 1)[1]
        articles, _end = json.JSONDecoder().raw_decode(articles_source)
        context_ids = [
            context["context_id"]
            for article in articles
            for context in article["contexts"]
        ]
        with self.lock:
            self.attempts_by_first_context[context_ids[0]] += 1
            attempt = self.attempts_by_first_context[context_ids[0]]
            self.calls.append(kwargs)
            self.contexts_by_call.append(context_ids)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.barrier is not None and attempt == 1:
                self.barrier.wait(timeout=5)
            time.sleep(self.completion_delays.get(context_ids[0], 0))
            response_context_ids = (
                []
                if context_ids[0] in self.invalid_first_contexts and attempt == 1
                else context_ids
            )
            return SimpleNamespace(
                output_text=json.dumps(
                    {
                        "results": [
                            {
                                "context_id": context_id,
                                "decision": "PASS",
                                "reason": "The article is relevant.",
                            }
                            for context_id in response_context_ids
                        ]
                    }
                ),
                usage=SimpleNamespace(input_tokens=10, output_tokens=5),
            )
        finally:
            with self.lock:
                self.completed_contexts_by_call.append(context_ids)
                self.active -= 1


class PromptAwareConcurrentStageResponses:
    """Return valid R2/R3 rows for each exact prompt and measure overlap."""

    def __init__(
        self,
        stage,
        *,
        barrier_parties=0,
        completion_delays=None,
        fail_first_contexts=(),
        invalid_context_sets=(),
    ):
        self.stage = stage
        self.calls = []
        self.contexts_by_call = []
        self.completed_contexts_by_call = []
        self.active = 0
        self.max_active = 0
        self.lock = threading.Lock()
        self.completion_delays = completion_delays or {}
        self.fail_first_contexts = set(fail_first_contexts)
        self.invalid_context_sets = {
            tuple(context_ids) for context_ids in invalid_context_sets
        }
        self.attempts_by_first_context = Counter()
        self.barrier = (
            threading.Barrier(barrier_parties) if barrier_parties else None
        )

    def _context_ids(self, prompt):
        if self.stage == "second":
            payload_source = prompt.split("ARTICLES:\n", 1)[1]
            articles, _end = json.JSONDecoder().raw_decode(payload_source)
            return [
                context["context_id"]
                for article in articles
                for context in article["contexts"]
            ]
        payload_source = prompt.split("CONTEXTS:\n", 1)[1]
        contexts, _end = json.JSONDecoder().raw_decode(payload_source)
        return [context["context_id"] for context in contexts]

    def _payload(self, context_ids):
        if tuple(context_ids) in self.invalid_context_sets:
            return {"results": []}
        if self.stage == "second":
            return {
                "results": [
                    {
                        "context_id": context_id,
                        "eligibility": "EXCLUDE",
                        "exclusion_code": "S2-EXPOSURE-MISMATCH",
                        "reason": "The requested exposure is not evaluated.",
                        "extraction": None,
                        "jbi": None,
                    }
                    for context_id in context_ids
                ]
            }
        return full_text_exclusion_payload(context_ids)

    def create(self, **kwargs):
        context_ids = self._context_ids(kwargs["input"])
        first_context = context_ids[0]
        with self.lock:
            self.attempts_by_first_context[first_context] += 1
            attempt = self.attempts_by_first_context[first_context]
            self.calls.append(kwargs)
            self.contexts_by_call.append(context_ids)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.barrier is not None and attempt == 1:
                self.barrier.wait(timeout=5)
            time.sleep(self.completion_delays.get(first_context, 0))
            if first_context in self.fail_first_contexts and attempt == 1:
                raise ConnectionError("temporary gateway outage")
            return SimpleNamespace(
                output_text=json.dumps(self._payload(context_ids)),
                usage=SimpleNamespace(input_tokens=10, output_tokens=5),
            )
        finally:
            with self.lock:
                self.completed_contexts_by_call.append(context_ids)
                self.active -= 1


class GateControlledR2Responses(PromptAwareConcurrentStageResponses):
    """Coordinate R2 responses around a coordinator-triggered call-gate stop."""

    def __init__(
        self,
        gate_stopped,
        *,
        barrier_parties,
        fail_first_contexts=(),
        invalid_context_sets=(),
        wait_first_contexts=(),
    ):
        super().__init__(
            "second",
            invalid_context_sets=invalid_context_sets,
        )
        self.gate_stopped = gate_stopped
        self.fail_first_contexts = set(fail_first_contexts)
        self.wait_first_contexts = set(wait_first_contexts)
        self.barrier = threading.Barrier(barrier_parties)
        self.initial_calls_started = threading.Event()

    def create(self, **kwargs):
        context_ids = self._context_ids(kwargs["input"])
        first_context = context_ids[0]
        with self.lock:
            self.calls.append(kwargs)
            self.contexts_by_call.append(context_ids)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            if len(self.calls) >= self.barrier.parties:
                self.initial_calls_started.set()
        try:
            self.barrier.wait(timeout=5)
            if first_context in self.fail_first_contexts:
                raise ConnectionError("global gateway outage")
            if first_context in self.wait_first_contexts:
                if not self.gate_stopped.wait(timeout=5):
                    raise AssertionError("screening call gate did not stop")
            return SimpleNamespace(
                output_text=json.dumps(self._payload(context_ids)),
                usage=SimpleNamespace(input_tokens=10, output_tokens=5),
            )
        finally:
            with self.lock:
                self.completed_contexts_by_call.append(context_ids)
                self.active -= 1


class ReverseReleaseR2Responses(PromptAwareConcurrentStageResponses):
    """Release a full R2 worker window in a strict reverse unit order."""

    def __init__(self, first_context_order):
        super().__init__("second")
        self.rank = {
            context_id: index
            for index, context_id in enumerate(first_context_order)
        }
        self.next_rank = len(first_context_order) - 1
        self.arrived = 0
        self.condition = threading.Condition()

    def create(self, **kwargs):
        context_ids = self._context_ids(kwargs["input"])
        first_context = context_ids[0]
        rank = self.rank[first_context]
        with self.lock:
            self.calls.append(kwargs)
            self.contexts_by_call.append(context_ids)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        with self.condition:
            self.arrived += 1
            self.condition.notify_all()
            ready = self.condition.wait_for(
                lambda: (
                    self.arrived == len(self.rank)
                    and rank == self.next_rank
                ),
                timeout=5,
            )
            if not ready:
                raise AssertionError("R2 reverse-release worker window stalled")
            with self.lock:
                self.completed_contexts_by_call.append(context_ids)
                self.active -= 1
            self.next_rank -= 1
            self.condition.notify_all()
        return SimpleNamespace(
            output_text=json.dumps(self._payload(context_ids)),
            usage=SimpleNamespace(input_tokens=10, output_tokens=5),
        )


class FakeCompletions:
    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        payload = self.payloads.pop(0)
        message = SimpleNamespace(content=json.dumps(payload))
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message)],
            usage=SimpleNamespace(prompt_tokens=11, completion_tokens=6),
        )


def chatgpt_runtime(api):
    return screening.TrackRuntime(
        "chatgpt",
        SimpleNamespace(responses=api),
        screening.CHATGPT_FIRST_MODEL,
        screening.CHATGPT_SECOND_MODEL,
        screening.CHATGPT_FULL_TEXT_MODEL,
        "responses",
    )


def runtimes(gpt_payloads, deepseek_payloads):
    gpt_api = FakeResponses(gpt_payloads)
    deepseek_api = FakeCompletions(deepseek_payloads)
    return (
        {
            "chatgpt": screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=gpt_api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            ),
            "deepseek": screening.TrackRuntime(
                "deepseek",
                SimpleNamespace(chat=SimpleNamespace(completions=deepseek_api)),
                screening.DEEPSEEK_FIRST_MODEL,
                screening.DEEPSEEK_SECOND_MODEL,
                screening.DEEPSEEK_FULL_TEXT_MODEL,
                "chat_completions",
            ),
        },
        gpt_api,
        deepseek_api,
    )


class DualScreeningTests(unittest.TestCase):
    def test_one_sentence_treats_st_johns_as_an_abbreviation_only(self):
        reason = (
            "The abstract discusses St. John's wort as treatment rather than "
            "an exposure associated with incident prostate cancer."
        )
        self.assertEqual(screening.one_sentence(reason), reason)
        with self.assertRaisesRegex(
            screening.ScreeningValidationError,
            "multiple sentences",
        ):
            screening.one_sentence(
                "St. John's wort was evaluated as treatment. "
                "It was not studied as an incident cancer exposure."
            )
        for reason in (
            "The exposure is only incidental. another outcome is studied.",
            "The exposure is only incidental. 2 cohorts are studied.",
            "The reported sample size is 200. another outcome is studied.",
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(
                screening.ScreeningValidationError,
                "multiple sentences",
            ):
                screening.one_sentence(reason)
        for reason in (
            "The S. boulardii exposure is absent.",
            "The U.S. cohort reports no incident outcome.",
        ):
            with self.subTest(reason=reason):
                self.assertEqual(screening.one_sentence(reason), reason)

    def test_discovery_uses_core_and_explicit_downstream_terms(self):
        exposures = ["Tomato", "Ketogenic diet"]
        synonyms = {
            "Tomato": {"core": "tomato, tomatoes", "downstream": "lycopene, cis-lycopene"},
            "Ketogenic diet": {
                "core": "keto diet, modified Atkins diet",
                "downstream": "ketone bodies",
            },
        }

        def fake_load(path, _default):
            if path == monthly.EXPOSURES_FILE:
                return exposures
            if path in {
                monthly.ADDITIONAL_EXPOSURES_FILE,
                monthly.ADDITIONAL_EXPOSURES_V2_FILE,
            }:
                return {}
            return synonyms

        with patch.object(monthly, "load_json", side_effect=fake_load):
            terms = monthly.exposure_terms()
        self.assertIn("lycopene", terms["Tomato"])
        self.assertIn("cis-lycopene", terms["Tomato"])
        self.assertIn("modified Atkins diet", terms["Ketogenic diet"])
        self.assertIn("ketone bodies", terms["Ketogenic diet"])

    def test_default_discovery_covers_registry_diseases_and_combined_catalog(self):
        registered = [
            record["canonical_name"] for record in monthly.load_disease_registry()
        ]
        self.assertEqual(list(monthly.DISEASE_QUERIES), registered)
        self.assertEqual(len(monthly.DISEASE_QUERIES), 16)
        self.assertEqual(len(monthly.exposure_terms()), 446)
        self.assertEqual(
            len(monthly.DISEASE_QUERIES) * len(monthly.exposure_terms()),
            7_136,
        )

        aliases = {
            "Cardiovascular disease": ("total cardiovascular disease", "CVD"),
            "Atherosclerotic cardiovascular disease": ("ASCVD",),
            "Coronary heart disease": ("coronary artery disease", "CHD", "CAD"),
            "Myocardial infarction": ("heart attack", "MI", "AMI"),
            "Non-ST elevation myocardial infarction": (
                "non-ST-elevation myocardial infarction", "NSTEMI",
            ),
            "ST-elevation myocardial infarction": (
                "ST elevation myocardial infarction", "STEMI",
            ),
            "Stroke": ("cerebrovascular accident", "CVA"),
            "Ischemic stroke": ("ischaemic stroke", "ischemic CVA"),
            "Hemorrhagic stroke": ("haemorrhagic stroke", "hemorrhagic CVA"),
            "Heart failure": ("congestive heart failure", "HF", "CHF"),
            "Heart failure with reduced ejection fraction": (
                "HFrEF", "systolic heart failure",
            ),
            "Heart failure with preserved ejection fraction": (
                "HFpEF", "diastolic heart failure",
            ),
            "Atrial fibrillation": ("AFib", "AF"),
            "Peripheral artery disease": ("peripheral arterial disease", "PAD"),
            "Aortic stenosis": ("aortic valve stenosis", "calcific aortic stenosis"),
            "Venous thromboembolism": (
                "deep vein thrombosis", "pulmonary embolism", "VTE", "DVT", "PE"
            ),
        }
        for disease, expected_aliases in aliases.items():
            query = monthly.DISEASE_QUERIES[disease]
            for alias in expected_aliases:
                with self.subTest(disease=disease, alias=alias):
                    self.assertIn(alias, query)

        with patch(
            "sys.argv",
            [
                "monthly_evidence_update.py",
                "--start-date", "2026-07-01",
                "--end-date", "2026-07-31",
                "--stage", "discover",
            ],
        ):
            args = monthly.parse_args()
        self.assertEqual(args.catalog, "combined")

    def test_exposure_filter_is_repeatable_exact_and_catalog_ordered(self):
        selected = monthly.selected_exposure_terms(
            ["Vitamin K2", "Vitamin K1", "Vitamin K2"]
        )
        self.assertEqual(list(selected), ["Vitamin K1", "Vitamin K2"])
        with self.assertRaisesRegex(ValueError, "must exactly match"):
            monthly.selected_exposure_terms(["vitamin k1"])

        with patch(
            "sys.argv",
            [
                "monthly_evidence_update.py",
                "--start-date", "2026-07-01",
                "--end-date", "2026-07-31",
                "--stage", "all",
                "--exposure", "Vitamin K2",
                "--exposure", "Vitamin K1",
                "--rescreen-saved-contexts",
            ],
        ):
            args = monthly.parse_args()
        self.assertEqual(args.exposure, ["Vitamin K2", "Vitamin K1"])
        self.assertTrue(args.rescreen_saved_contexts)

    def test_revision_ncbi_scope_excludes_narrowed_classifications(self):
        self.assertIn("vitamin b3", monthly.revision_ncbi_scope_names())
        self.assertIn("vitamin k1", monthly.revision_ncbi_scope_names())
        self.assertNotIn("fish oil", monthly.revision_ncbi_scope_names())
        self.assertNotIn("tomato", monthly.revision_ncbi_scope_names())
        self.assertEqual(
            monthly.reclassification_scope_names(),
            {"fish oil", "omega-3 fatty acids", "tomato"},
        )

    def test_revision_catalog_adds_all_additional_exposures_without_narrowed(self):
        terms = monthly.exposure_terms(revision_aware=True)
        self.assertIn("Vitamin B3", terms)
        self.assertIn("Vitamin K1", terms)
        self.assertIn("PQQ", terms)
        self.assertIn("30-30-30 diet", terms)
        self.assertIn("30/30/30 diet", terms["30-30-30 diet"])
        self.assertNotIn("Fish oil", terms)
        self.assertNotIn("Tomato", terms)
        self.assertIn("DHA", terms["Docosahexaenoic acid"])
        self.assertIn("protein intake", terms["Dietary protein intake"])
        self.assertNotIn("NAD+", terms["NAD+"])
        self.assertNotIn("NAD", terms["NAD+"])

    def test_hierarchy_rolls_up_transitively_after_direct_screening(self):
        self.assertEqual(
            monthly.inherited_exposures("Linoleic acid"),
            ["Omega-6 fatty acids", "Polyunsaturated fat (PUFA)"],
        )
        self.assertEqual(
            monthly.inherited_exposures("Mead acid"),
            ["Omega-9 fatty acids", "Polyunsaturated fat (PUFA)"],
        )
        item = {
            "pmid": "123",
            "exposure": "Linoleic acid",
            "direct_exposure": "Linoleic acid",
            "cancer": "Prostate cancer",
            "outcome": "Incidence",
            "extraction": {
                "effect_type": "RR",
                "effect_size": 0.8,
                "comparison_type": "highest versus lowest",
                "exposure_subtype": "dietary_component",
                "exposure_measurement_type": "dietary_intake",
            },
        }
        first_id = monthly.stable_effect_id(item)
        rolled_up = {**item, "exposure": "Omega-6 fatty acids", "hierarchy_inherited": True}
        self.assertEqual(first_id, monthly.stable_effect_id(rolled_up))
        searchable = set(monthly.exposure_terms("combined"))
        self.assertFalse(
            {
                parent
                for parents in monthly.exposure_hierarchy().values()
                for parent in parents
            }.difference(searchable)
        )

    def test_disease_hierarchy_uses_only_explicit_transitive_edges(self):
        expected = [
            "Myocardial infarction",
            "Coronary heart disease",
            "Cardiovascular disease",
        ]
        self.assertEqual(
            monthly.inherited_diseases("Non-ST elevation myocardial infarction"),
            expected,
        )
        self.assertEqual(monthly.inherited_diseases("NSTEMI"), expected)
        self.assertEqual(
            monthly.inherited_diseases("Heart failure with preserved ejection fraction"),
            ["Heart failure", "Cardiovascular disease"],
        )
        self.assertNotIn(
            "Atherosclerotic cardiovascular disease",
            monthly.inherited_diseases("Myocardial infarction"),
        )

    def test_disease_projection_preserves_stable_id_and_direct_risk_provenance(self):
        direct = {
            "pmid": "123",
            "pmcid": "PMC123",
            "published_date": "2026-07-15",
            "title": "NSTEMI incidence example",
            "authors": ["Example A"],
            "journal": "Journal",
            "pubmed_url": "https://pubmed.ncbi.nlm.nih.gov/123/",
            "exposure": "Tomato",
            "direct_exposure": "Tomato",
            "cancer": "Non-ST elevation myocardial infarction",
            "direct_disease": "Non-ST elevation myocardial infarction",
            "outcome": "Incidence",
            "extraction": screening._normalise_extraction(extraction(cases=None)),
            "jbi": screening._strict_jbi(jbi_answers(yes=6)),
        }
        projection = {
            **direct,
            "cancer": "Cardiovascular disease",
            "disease_hierarchy_inherited": True,
            "pool_in_disease_parent_meta_analysis": False,
            "pool_in_parent_meta_analysis": False,
        }

        direct_row = monthly.study_row(direct)
        projected_row = monthly.study_row(projection)
        self.assertEqual(direct_row["Effect ID"], projected_row["Effect ID"])
        self.assertEqual(projected_row["Direct Disease"], direct["direct_disease"])
        self.assertEqual(projected_row["Displayed Disease"], "Cardiovascular disease")
        self.assertTrue(projected_row["Disease Hierarchy Inherited"])
        self.assertFalse(projected_row["pool_in_disease_parent_meta_analysis"])
        self.assertFalse(projected_row["pool_in_parent_meta_analysis"])
        self.assertEqual(projected_row["Baseline Risk"], 0.10)
        self.assertEqual(projected_row["Baseline Risk Basis"], "reported_overall")
        self.assertEqual(projected_row["Estimated Cases"], 100)

    def test_apply_materializes_narrow_disease_into_each_explicit_parent_cache(self):
        item = {
            "context_id": "123|Tomato|Non-ST elevation myocardial infarction",
            "pmid": "123",
            "pmcid": "PMC123",
            "published_date": "2026-07-15",
            "title": "NSTEMI incidence example",
            "authors": ["Example A"],
            "journal": "Journal",
            "pubmed_url": "https://pubmed.ncbi.nlm.nih.gov/123/",
            "track": "chatgpt",
            "exposure": "Tomato",
            "cancer": "Non-ST elevation myocardial infarction",
            "outcome": "Incidence",
            "full_text_status": "INCLUDE_META",
            "final_status": "INCLUDE_META",
            "reason": "The cohort reports incident NSTEMI.",
            "extraction": screening._normalise_extraction(extraction(cases=None)),
            "jbi": screening._strict_jbi(jbi_answers(yes=6)),
        }
        stage_models = {
            "first": screening.CHATGPT_FIRST_MODEL,
            "second": screening.CHATGPT_SECOND_MODEL,
            "full_text": screening.CHATGPT_FULL_TEXT_MODEL,
        }
        final_packet = {
            "canonical_track": "chatgpt",
            "protocol_version": screening.SCREENING_PROTOCOL_VERSION,
            "publication_date_start": "2026-07-01",
            "publication_date_end": "2026-07-31",
            "screening_models": stage_models,
            "screening_input_digests": {stage: "a" * 64 for stage in stage_models},
            "results": [item],
        }

        def fake_meta(frame, *_args, **_kwargs):
            return {
                "success": True,
                "studies": frame.to_dict("records"),
                "summary_html": "direct summary",
                "headline": "direct headline",
                "screening_stats": {},
                "plot_url": None,
                "funnel_plot_url": None,
                "baujat_plot_url": None,
            }

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "run"
            cache_dir = Path(temporary) / "cache"
            monthly.save_json(output / "candidates.json", candidate())
            monthly.save_json(output / "final_screening.json", final_packet)
            with (
                patch.object(monthly, "CACHE_DIR", cache_dir),
                patch.object(
                    monthly, "_validate_current_chatgpt_lineage", return_value={}
                ),
                patch.object(
                    monthly.meta_analysis,
                    "perform_meta_analysis",
                    side_effect=fake_meta,
                ) as meta,
            ):
                changes = monthly.apply_to_saved_results(output)

            expected_diseases = [
                "Non-ST elevation myocardial infarction",
                "Myocardial infarction",
                "Coronary heart disease",
                "Cardiovascular disease",
            ]
            self.assertEqual(
                [change["cancer"] for change in changes["changes"]],
                expected_diseases,
            )
            rows = {}
            summaries = {}
            for disease in expected_diseases:
                safe_disease = monthly.safe_context_part(disease)
                cache = json.loads(
                    (
                        cache_dir
                        / "tomato"
                        / f"{safe_disease}_incidence_true_all.json"
                    ).read_text()
                )
                rows[disease] = cache["studies"][0]
                summaries[disease] = cache["summary_html"]

        meta.assert_called_once()
        effect_ids = {row["Effect ID"] for row in rows.values()}
        self.assertEqual(len(effect_ids), 1)
        self.assertFalse(
            rows["Non-ST elevation myocardial infarction"][
                "Disease Hierarchy Inherited"
            ]
        )
        for disease in expected_diseases[1:]:
            with self.subTest(disease=disease):
                row = rows[disease]
                self.assertEqual(
                    row["Direct Disease"],
                    "Non-ST elevation myocardial infarction",
                )
                self.assertEqual(row["Displayed Disease"], disease)
                self.assertTrue(row["Disease Hierarchy Inherited"])
                self.assertFalse(row["pool_in_disease_parent_meta_analysis"])
                self.assertFalse(row["pool_in_parent_meta_analysis"])
                self.assertIn("not pooled", summaries[disease])

    def test_disease_projection_does_not_replace_same_pmid_legacy_parent_row(self):
        item = {
            "pmid": "123",
            "pmcid": "PMC123",
            "published_date": "2026-07-15",
            "title": "NSTEMI incidence example",
            "authors": ["Example A"],
            "journal": "Journal",
            "pubmed_url": "https://pubmed.ncbi.nlm.nih.gov/123/",
            "track": "chatgpt",
            "exposure": "Tomato",
            "cancer": "Non-ST elevation myocardial infarction",
            "outcome": "Incidence",
            "full_text_status": "INCLUDE_META",
            "final_status": "INCLUDE_META",
            "extraction": screening._normalise_extraction(extraction()),
            "jbi": screening._strict_jbi(jbi_answers(yes=6)),
        }
        projection = {
            **item,
            "cancer": "Cardiovascular disease",
            "direct_exposure": "Tomato",
            "direct_disease": "Non-ST elevation myocardial infarction",
            "hierarchy_inherited": False,
            "disease_hierarchy_inherited": True,
            "pool_in_exposure_parent_meta_analysis": True,
            "pool_in_disease_parent_meta_analysis": False,
            "pool_in_parent_meta_analysis": False,
        }
        stages = ("first", "second", "full_text")
        final_packet = {
            "canonical_track": "chatgpt",
            "protocol_version": screening.SCREENING_PROTOCOL_VERSION,
            "publication_date_start": "2026-07-01",
            "publication_date_end": "2026-07-31",
            "screening_models": {stage: stage for stage in stages},
            "screening_input_digests": {stage: "a" * 64 for stage in stages},
            "results": [item],
        }
        legacy_parent = {
            "PMID": "123",
            "Study": "Legacy direct CVD estimate",
            "Effect Type": "RR",
            "Effect Size": 1.1,
            "Lower CI": 1.0,
            "Upper CI": 1.2,
            "Cases": 10,
            "Sample Size": 100,
        }

        def fake_meta(frame, *_args, **_kwargs):
            return {
                "success": True,
                "studies": frame.to_dict("records"),
                "summary_html": "summary",
                "headline": "headline",
                "screening_stats": {},
                "plot_url": None,
                "funnel_plot_url": None,
                "baujat_plot_url": None,
            }

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "run"
            cache_dir = Path(temporary) / "cache"
            parent_path = (
                cache_dir
                / "tomato"
                / "cardiovascular_disease_incidence_true_all.json"
            )
            monthly.save_json(output / "candidates.json", candidate())
            monthly.save_json(output / "final_screening.json", final_packet)
            monthly.save_json(parent_path, {"studies": [legacy_parent]})
            with (
                patch.object(monthly, "CACHE_DIR", cache_dir),
                patch.object(
                    monthly, "_validate_current_chatgpt_lineage", return_value={}
                ),
                patch.object(
                    monthly,
                    "evidence_hierarchy_projections",
                    return_value=[projection],
                ),
                patch.object(
                    monthly.meta_analysis,
                    "perform_meta_analysis",
                    side_effect=fake_meta,
                ),
            ):
                monthly.apply_to_saved_results(output)
            studies = json.loads(parent_path.read_text())["studies"]

        self.assertEqual(len(studies), 2)
        self.assertIn(legacy_parent, studies)
        inherited = next(study for study in studies if study.get("Effect ID"))
        self.assertEqual(
            inherited["Direct Disease"],
            "Non-ST elevation myocardial infarction",
        )
        self.assertTrue(inherited["Disease Hierarchy Inherited"])
        self.assertFalse(inherited["pool_in_disease_parent_meta_analysis"])

    def test_same_pmid_parent_context_is_not_screened_twice(self):
        contexts = {
            "1": {
                ("Linoleic acid", "Prostate cancer"),
                ("Omega-6 fatty acids", "Prostate cancer"),
                ("Polyunsaturated fat (PUFA)", "Prostate cancer"),
            },
            "2": {("Omega-6 fatty acids", "Prostate cancer")},
        }

        removed = monthly.dedupe_parent_search_contexts(contexts)

        self.assertEqual(len(removed), 2)
        self.assertTrue(all(item["reason"].endswith("omitted.") for item in removed))
        self.assertEqual(contexts["1"], {("Linoleic acid", "Prostate cancer")})
        self.assertEqual(contexts["2"], {("Omega-6 fatty acids", "Prostate cancer")})

    def test_parent_and_child_disease_contexts_are_both_screened_directly(self):
        contexts = {
            "1": {
                ("Tomato", "Myocardial infarction"),
                ("Tomato", "Non-ST elevation myocardial infarction"),
            }
        }

        removed = monthly.dedupe_parent_search_contexts(contexts)

        self.assertEqual(removed, [])
        self.assertEqual(
            contexts["1"],
            {
                ("Tomato", "Myocardial infarction"),
                ("Tomato", "Non-ST elevation myocardial infarction"),
            },
        )

    def test_saved_contexts_use_direct_disease_not_displayed_parent(self):
        cached = {
            "exposure": "Tomato",
            "disease": "Cardiovascular disease",
            "studies": [
                {
                    "PMID": "123",
                    "Direct Exposure": "Tomato",
                    "Displayed Exposure": "Tomato",
                    "Direct Disease": "Non-ST elevation myocardial infarction",
                    "Displayed Disease": "Cardiovascular disease",
                    "Disease Hierarchy Inherited": True,
                }
            ],
        }
        with tempfile.TemporaryDirectory() as temporary:
            cache_dir = Path(temporary) / "cache"
            monthly.save_json(cache_dir / "tomato" / "parent.json", cached)
            with patch.object(monthly, "CACHE_DIR", cache_dir):
                contexts = monthly.saved_contexts()

        self.assertEqual(
            contexts,
            {("123", "tomato", "non_st_elevation_myocardial_infarction")},
        )
        self.assertNotIn(("123", "tomato", "cardiovascular_disease"), contexts)

    def test_vitamin_k_child_discovery_does_not_create_parent_screen_contexts(self):
        records = {
            pmid: {
                "pmid": pmid,
                "published_date": "2026-07-15",
                "journal_publication_date": "2026-07-15",
            }
            for pmid in ("101", "102")
        }
        known = {("101", "vitamin_k", "prostate_cancer")}
        searched = monthly.EntrezSearchIds(
            ["101", "102"],
            {
                "complete": True,
                "reported_count": 2,
                "returned_unique_pmids": 2,
                "request_count": 1,
                "leaf_intervals": [
                    {
                        "publication_date_start": "2026-07-01",
                        "publication_date_end": "2026-07-31",
                        "reported_count": 2,
                        "returned_unique_pmids": 2,
                        "complete": True,
                    }
                ],
            },
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(monthly, "configure_entrez", return_value="working"),
                patch.object(monthly, "saved_contexts", return_value=known),
                patch.object(monthly, "entrez_search", return_value=searched) as search,
                patch.object(monthly, "entrez_fetch", return_value=(records, 1)),
            ):
                packet = monthly.discover(
                    "2026-07-01",
                    "2026-07-31",
                    output,
                    selected_exposures=["Vitamin K1"],
                )

        contexts = {
            article["pmid"]: {
                context["exposure"] for context in article["candidate_contexts"]
            }
            for article in packet["articles"]
        }
        self.assertEqual(search.call_count, len(monthly.DISEASE_QUERIES))
        for search_call in search.call_args_list:
            self.assertIn("phylloquinone", search_call.args[0])
            self.assertNotIn("menaquinone", search_call.args[0])
        self.assertEqual(contexts["101"], {"Vitamin K1"})
        self.assertEqual(contexts["102"], {"Vitamin K1"})
        self.assertEqual(packet["selected_exposures"], ["Vitamin K1"])
        self.assertEqual(
            packet["candidate_contexts"],
            2 * len(monthly.DISEASE_QUERIES),
        )
        self.assertEqual(len(packet["search_completion"]), len(monthly.DISEASE_QUERIES))
        self.assertTrue(
            all(item["reported_count"] == 2 for item in packet["search_completion"])
        )

    def test_discovery_fails_when_efetch_omits_a_requested_pmid(self):
        searched = monthly.EntrezSearchIds(
            ["101"],
            {
                "complete": True,
                "reported_count": 1,
                "returned_unique_pmids": 1,
                "request_count": 1,
                "leaf_intervals": [
                    {
                        "publication_date_start": "2026-07-01",
                        "publication_date_end": "2026-07-31",
                        "reported_count": 1,
                        "returned_unique_pmids": 1,
                        "complete": True,
                    }
                ],
            },
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(monthly, "configure_entrez", return_value="working"),
                patch.object(monthly, "entrez_search", return_value=searched),
                patch.object(monthly, "entrez_fetch", return_value=({}, 1)),
                self.assertRaisesRegex(RuntimeError, "EFetch omitted requested PMIDs.*101"),
            ):
                monthly.discover(
                    "2026-07-01",
                    "2026-07-31",
                    output,
                    selected_exposures=["Vitamin K1"],
                )
            self.assertFalse((output / "candidates.json").exists())

    def test_discovery_resume_skips_checkpointed_ncbi_contexts(self):
        diseases = {
            "Cardiovascular disease": '"cardiovascular disease"[Title/Abstract]',
            "Myocardial infarction": '"myocardial infarction"[Title/Abstract]',
        }
        empty_audit = {
            "complete": True,
            "reported_count": 0,
            "returned_unique_pmids": 0,
            "request_count": 1,
            "leaf_intervals": [],
        }
        empty_search = monthly.EntrezSearchIds([], empty_audit)

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with patch.object(monthly, "DISEASE_QUERIES", diseases):
                terms = monthly.selected_exposure_terms(["Vitamin K1"])
                exposure = "Vitamin K1"
                completed_disease = "Cardiovascular disease"
                completed_query = monthly.build_query(
                    terms[exposure], diseases[completed_disease]
                )
                completed_key = monthly.discovery_search_context_id(
                    exposure, completed_disease
                )
                input_digest = monthly.discovery_progress_input_digest(
                    start_date="2026-07-01",
                    end_date="2026-07-31",
                    catalog="combined",
                    revision_aware=False,
                    rescreen_saved_contexts=False,
                    selected_exposures=[exposure],
                    searched_exposures=[exposure],
                    vocabulary_digest=monthly.exposure_vocabulary_digest(terms),
                )
                monthly.save_json(
                    output / monthly.DISCOVERY_PROGRESS_NAME,
                    {
                        "schema_version": 1,
                        "input_digest": input_digest,
                        "elapsed_seconds": 12.5,
                        "results_by_context": {
                            completed_key: {
                                "exposure": exposure,
                                "cancer": completed_disease,
                                "query_sha256": hashlib.sha256(
                                    completed_query.encode("utf-8")
                                ).hexdigest(),
                                "pmids": [],
                                "audit": empty_audit,
                            }
                        },
                    },
                )

                with (
                    patch.object(monthly, "configure_entrez", return_value="working"),
                    patch.object(monthly, "saved_contexts", return_value=set()),
                    patch.object(
                        monthly, "entrez_search", return_value=empty_search
                    ) as search,
                    patch.object(monthly, "entrez_fetch", return_value=({}, 0)),
                ):
                    packet = monthly.discover(
                        "2026-07-01",
                        "2026-07-31",
                        output,
                        selected_exposures=[exposure],
                    )

            missing_query = monthly.build_query(
                terms[exposure], diseases["Myocardial infarction"]
            )
            search.assert_called_once_with(
                missing_query, "2026-07-01", "2026-07-31"
            )
            self.assertEqual(len(packet["search_completion"]), 2)
            self.assertEqual(packet["ncbi_requests"]["esearch"], 2)
            self.assertTrue((output / "candidates.json").is_file())
            self.assertFalse((output / monthly.DISCOVERY_PROGRESS_NAME).exists())

    def test_matching_old_candidates_do_not_override_resumable_progress(self):
        diseases = {
            "Cardiovascular disease": '"cardiovascular disease"[Title/Abstract]'
        }
        empty_audit = {
            "complete": True,
            "reported_count": 0,
            "returned_unique_pmids": 0,
            "request_count": 1,
            "leaf_intervals": [],
        }
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with patch.object(monthly, "DISEASE_QUERIES", diseases):
                old_candidates = current_discovery_candidate()
                old_candidates["generation_marker"] = "old-sealed-packet"
                monthly.save_json(output / "candidates.json", old_candidates)

                exposure = "Vitamin K1"
                terms = monthly.selected_exposure_terms([exposure])
                query = monthly.build_query(terms[exposure], next(iter(diseases.values())))
                context_key = monthly.discovery_search_context_id(
                    exposure, next(iter(diseases))
                )
                input_digest = monthly.discovery_progress_input_digest(
                    start_date="2026-07-01",
                    end_date="2026-07-31",
                    catalog="combined",
                    revision_aware=False,
                    rescreen_saved_contexts=False,
                    selected_exposures=[exposure],
                    searched_exposures=[exposure],
                    vocabulary_digest=monthly.exposure_vocabulary_digest(terms),
                )
                monthly.save_json(
                    output / monthly.DISCOVERY_PROGRESS_NAME,
                    {
                        "schema_version": 1,
                        "input_digest": input_digest,
                        "elapsed_seconds": 4.0,
                        "results_by_context": {
                            context_key: {
                                "exposure": exposure,
                                "cancer": next(iter(diseases)),
                                "query_sha256": hashlib.sha256(
                                    query.encode("utf-8")
                                ).hexdigest(),
                                "pmids": [],
                                "audit": empty_audit,
                            }
                        },
                    },
                )

                with (
                    patch.object(monthly, "configure_entrez", return_value="working"),
                    patch.object(monthly, "saved_contexts", return_value=set()),
                    patch.object(
                        monthly,
                        "entrez_search",
                        side_effect=AssertionError(
                            "checkpointed ESearch must not be repeated"
                        ),
                    ) as search,
                    patch.object(monthly, "entrez_fetch", return_value=({}, 0)),
                ):
                    packet = monthly.discover(
                        "2026-07-01",
                        "2026-07-31",
                        output,
                        selected_exposures=[exposure],
                    )

            search.assert_not_called()
            self.assertNotIn("generation_marker", packet)
            self.assertEqual(packet["candidate_pmids"], 0)
            self.assertFalse((output / monthly.DISCOVERY_PROGRESS_NAME).exists())

    def test_corrupt_discovery_checkpoint_fails_closed_without_network(self):
        for raw, message in (
            ("{truncated", "unreadable"),
            ("[]", "must contain a JSON object"),
            (
                '{"schema_version": 2, "results_by_context": {}}',
                "schema_version is malformed",
            ),
        ):
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as temporary:
                output = Path(temporary)
                monthly.save_json(
                    output / "candidates.json",
                    current_discovery_candidate(),
                )
                progress_path = output / monthly.DISCOVERY_PROGRESS_NAME
                progress_path.write_text(raw, encoding="utf-8")
                with patch.object(monthly, "configure_entrez") as configure:
                    with self.assertRaisesRegex(RuntimeError, message):
                        monthly.discover(
                            "2026-07-01",
                            "2026-07-31",
                            output,
                            selected_exposures=["Vitamin K1"],
                        )

                configure.assert_not_called()
                self.assertEqual(progress_path.read_text(encoding="utf-8"), raw)

    def test_discovery_checkpoint_rejects_bad_audit_before_network(self):
        diseases = {
            "Cardiovascular disease": '"cardiovascular disease"[Title/Abstract]'
        }
        cases = (
            (["not-a-pmid"], 1, [], 1),
            ([], "bad", [], 0),
            ([], 1, None, 0),
        )
        for pmids, request_count, leaves, reported_count in cases:
            with (
                self.subTest(
                    pmids=pmids,
                    request_count=request_count,
                    leaves=leaves,
                ),
                tempfile.TemporaryDirectory() as temporary,
            ):
                output = Path(temporary)
                with patch.object(monthly, "DISEASE_QUERIES", diseases):
                    exposure = "Vitamin K1"
                    terms = monthly.selected_exposure_terms([exposure])
                    disease = next(iter(diseases))
                    query = monthly.build_query(terms[exposure], diseases[disease])
                    context_key = monthly.discovery_search_context_id(
                        exposure, disease
                    )
                    input_digest = monthly.discovery_progress_input_digest(
                        start_date="2026-07-01",
                        end_date="2026-07-31",
                        catalog="combined",
                        revision_aware=False,
                        rescreen_saved_contexts=False,
                        selected_exposures=[exposure],
                        searched_exposures=[exposure],
                        vocabulary_digest=monthly.exposure_vocabulary_digest(terms),
                    )
                    checkpoint = {
                        "schema_version": 1,
                        "input_digest": input_digest,
                        "results_by_context": {
                            context_key: {
                                "exposure": exposure,
                                "cancer": disease,
                                "query_sha256": hashlib.sha256(
                                    query.encode("utf-8")
                                ).hexdigest(),
                                "pmids": pmids,
                                "audit": {
                                    "complete": True,
                                    "reported_count": reported_count,
                                    "returned_unique_pmids": reported_count,
                                    "request_count": request_count,
                                    "leaf_intervals": leaves,
                                },
                            }
                        },
                    }
                    progress_path = output / monthly.DISCOVERY_PROGRESS_NAME
                    monthly.save_json(progress_path, checkpoint)
                    original = progress_path.read_bytes()
                    with patch.object(monthly, "configure_entrez") as configure:
                        with self.assertRaisesRegex(
                            RuntimeError,
                            "incomplete or stale",
                        ):
                            monthly.discover(
                                "2026-07-01",
                                "2026-07-31",
                                output,
                                selected_exposures=[exposure],
                            )

                configure.assert_not_called()
                self.assertEqual(progress_path.read_bytes(), original)

    def test_discovery_serializes_esearch_and_checkpoints_before_failure(self):
        diseases = {
            f"Disease {index:02d}": f'"disease {index:02d}"[Title/Abstract]'
            for index in range(30)
        }
        audit = {
            "complete": True,
            "reported_count": 0,
            "returned_unique_pmids": 0,
            "request_count": 1,
            "leaf_intervals": [],
        }
        calls = []
        calls_lock = threading.Lock()
        active_calls = 0
        max_active_calls = 0

        def controlled_search(query, _start, _end):
            nonlocal active_calls, max_active_calls
            with calls_lock:
                calls.append(query)
                active_calls += 1
                max_active_calls = max(max_active_calls, active_calls)
            try:
                # Make overlapping workers observable if the one-worker safety
                # contract is accidentally relaxed.
                threading.Event().wait(0.01)
                if '"disease 04"' in query:
                    raise RuntimeError("simulated fatal ESearch failure")
                return monthly.EntrezSearchIds([], audit)
            finally:
                with calls_lock:
                    active_calls -= 1

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(monthly, "DISEASE_QUERIES", diseases),
                patch.object(monthly, "configure_entrez", return_value="working"),
                patch.object(monthly, "saved_contexts", return_value=set()),
                patch.object(
                    monthly,
                    "entrez_search",
                    side_effect=controlled_search,
                ),
                patch.object(monthly, "entrez_fetch") as fetch,
                self.assertRaisesRegex(
                    RuntimeError,
                    "simulated fatal ESearch failure",
                ),
            ):
                monthly.discover(
                    "2026-07-01",
                    "2026-07-31",
                    output,
                    selected_exposures=["Vitamin K1"],
                )

            progress = json.loads(
                (output / monthly.DISCOVERY_PROGRESS_NAME).read_text(
                    encoding="utf-8"
                )
            )
            fetch.assert_not_called()
            self.assertEqual(max_active_calls, 1)
            self.assertEqual(len(calls), 5)
            self.assertEqual(progress["completed_searches"], 4)
            self.assertEqual(
                progress["completed_searches"],
                len(progress["results_by_context"]),
            )
            self.assertFalse((output / "candidates.json").exists())

    def test_discovery_input_digest_mismatch_resets_stale_checkpoint(self):
        diseases = {
            "Cardiovascular disease": '"cardiovascular disease"[Title/Abstract]',
            "Myocardial infarction": '"myocardial infarction"[Title/Abstract]',
        }
        empty_audit = {
            "complete": True,
            "reported_count": 0,
            "returned_unique_pmids": 0,
            "request_count": 1,
            "leaf_intervals": [],
        }
        empty_search = monthly.EntrezSearchIds([], empty_audit)

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            monthly.save_json(
                output / monthly.DISCOVERY_PROGRESS_NAME,
                {
                    "schema_version": 1,
                    "input_digest": "0" * 64,
                    "elapsed_seconds": 999,
                    "results_by_context": {
                        "stale-context": {
                            "exposure": "Vitamin K1",
                            "cancer": "Cardiovascular disease",
                            "query_sha256": "0" * 64,
                            "pmids": ["999"],
                            "audit": {
                                "complete": True,
                                "reported_count": 1,
                                "returned_unique_pmids": 1,
                                "request_count": 1,
                            },
                        }
                    },
                },
            )
            with (
                patch.object(monthly, "DISEASE_QUERIES", diseases),
                patch.object(monthly, "configure_entrez", return_value="working"),
                patch.object(monthly, "saved_contexts", return_value=set()),
                patch.object(
                    monthly, "entrez_search", return_value=empty_search
                ) as search,
                patch.object(monthly, "entrez_fetch", return_value=({}, 0)) as fetch,
            ):
                packet = monthly.discover(
                    "2026-07-01",
                    "2026-07-31",
                    output,
                    selected_exposures=["Vitamin K1"],
                )

            self.assertEqual(search.call_count, 2)
            fetch.assert_called_once_with([])
            self.assertEqual(packet["candidate_pmids"], 0)
            self.assertEqual(packet["ncbi_requests"]["esearch"], 2)
            self.assertFalse((output / monthly.DISCOVERY_PROGRESS_NAME).exists())

    def test_discovery_keeps_search_progress_until_candidates_are_sealed(self):
        diseases = {
            "Cardiovascular disease": '"cardiovascular disease"[Title/Abstract]'
        }
        empty_search = monthly.EntrezSearchIds(
            [],
            {
                "complete": True,
                "reported_count": 0,
                "returned_unique_pmids": 0,
                "request_count": 1,
                "leaf_intervals": [],
            },
        )

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(monthly, "DISEASE_QUERIES", diseases),
                patch.object(monthly, "DISCOVERY_CHECKPOINT_INTERVAL", 1),
                patch.object(monthly, "configure_entrez", return_value="working"),
                patch.object(monthly, "saved_contexts", return_value=set()),
                patch.object(monthly, "entrez_search", return_value=empty_search),
                patch.object(
                    monthly,
                    "entrez_fetch",
                    side_effect=RuntimeError("simulated EFetch interruption"),
                ),
                self.assertRaisesRegex(RuntimeError, "simulated EFetch interruption"),
            ):
                monthly.discover(
                    "2026-07-01",
                    "2026-07-31",
                    output,
                    selected_exposures=["Vitamin K1"],
                )

            progress_path = output / monthly.DISCOVERY_PROGRESS_NAME
            progress = json.loads(progress_path.read_text(encoding="utf-8"))
            self.assertEqual(progress["completed_searches"], 1)
            self.assertEqual(progress["total_searches"], 1)
            self.assertEqual(len(progress["results_by_context"]), 1)
            self.assertFalse((output / "candidates.json").exists())

            with (
                patch.object(monthly, "DISEASE_QUERIES", diseases),
                patch.object(monthly, "configure_entrez", return_value="working"),
                patch.object(monthly, "saved_contexts", return_value=set()),
                patch.object(
                    monthly,
                    "entrez_search",
                    side_effect=AssertionError(
                        "completed ESearch context must not be repeated"
                    ),
                ) as search,
                patch.object(monthly, "entrez_fetch", return_value=({}, 0)),
            ):
                packet = monthly.discover(
                    "2026-07-01",
                    "2026-07-31",
                    output,
                    selected_exposures=["Vitamin K1"],
                )

            search.assert_not_called()
            self.assertTrue(packet["discovery_complete"])
            self.assertTrue((output / "candidates.json").is_file())
            self.assertFalse(progress_path.exists())

    def test_downstream_stage_rejects_candidates_while_discovery_is_incomplete(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            monthly.save_json(output / "candidates.json", current_discovery_candidate())
            monthly.save_json(
                output / monthly.DISCOVERY_PROGRESS_NAME,
                {"schema_version": 1, "status": "in_progress"},
            )

            with self.assertRaisesRegex(RuntimeError, "NCBI discovery is incomplete"):
                monthly.require_candidate_generation_ready(output)

            self.assertIsNone(
                monthly.require_candidate_generation_ready(
                    output, allow_discovery_progress=True
                )
            )

    def test_live_discovery_lock_blocks_downstream_and_concurrent_discovery(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            monthly.save_json(output / "candidates.json", current_discovery_candidate())
            progress_path = output / monthly.DISCOVERY_PROGRESS_NAME
            monthly.save_json(
                progress_path,
                {"schema_version": 1, "owner": "first-discovery"},
            )
            original_progress = progress_path.read_bytes()

            with monthly._exclusive_discovery_lock(output):
                with self.assertRaisesRegex(RuntimeError, "NCBI discovery is running"):
                    monthly.require_candidate_generation_ready(output)
                with self.assertRaisesRegex(
                    RuntimeError,
                    "NCBI discovery is already running",
                ):
                    monthly.discover(
                        "2026-07-01",
                        "2026-07-31",
                        output,
                        selected_exposures=["Vitamin K1"],
                    )
                self.assertEqual(progress_path.read_bytes(), original_progress)

            self.assertFalse(monthly._discovery_lock_is_active(output))
            with self.assertRaisesRegex(RuntimeError, "NCBI discovery is incomplete"):
                monthly.require_candidate_generation_ready(output)

    def test_unlocked_stale_discovery_lock_does_not_block_crash_resume(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            lock_path = output / monthly.DISCOVERY_LOCK_NAME
            lock_path.write_text('{"pid": 999999}', encoding="utf-8")

            self.assertFalse(monthly._discovery_lock_is_active(output))
            self.assertIsNone(monthly.require_candidate_generation_ready(output))
            with monthly._exclusive_discovery_lock(output):
                self.assertTrue(monthly._discovery_lock_is_active(output))
            self.assertFalse(monthly._discovery_lock_is_active(output))

    def test_matching_window_discovery_reuses_immutable_candidates(self):
        original = current_discovery_candidate()
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            monthly.save_json(output / "candidates.json", original)
            leftover = (
                output
                / monthly.DISCOVERY_EFETCH_PROGRESS_DIR_NAME
                / ("0" * 64)
                / "batch_000000.json"
            )
            monthly.save_json(leftover, {"stale": True})
            with patch.object(
                monthly,
                "configure_entrez",
                side_effect=AssertionError("network discovery should not rerun"),
            ):
                reused = monthly.discover(
                    "2026-07-01",
                    "2026-07-31",
                    output,
                    selected_exposures=["Vitamin K1"],
                )
            persisted = json.loads((output / "candidates.json").read_text())
            fetch_progress_exists = (
                output / monthly.DISCOVERY_EFETCH_PROGRESS_DIR_NAME
            ).exists()

        self.assertEqual(reused, original)
        self.assertEqual(persisted, original)
        self.assertFalse(fetch_progress_exists)

    def test_all_history_discovery_reuses_explicit_null_lower_bound(self):
        original = current_discovery_candidate()
        original["publication_date_start"] = None
        original["publication_date_end"] = "2026-06-30"
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            monthly.save_json(output / "candidates.json", original)
            with patch.object(
                monthly,
                "configure_entrez",
                side_effect=AssertionError("network discovery should not rerun"),
            ):
                reused = monthly.discover(
                    None,
                    "2026-06-30",
                    output,
                    selected_exposures=["Vitamin K1"],
                )

        self.assertIsNone(reused["publication_date_start"])
        self.assertEqual(reused["publication_date_end"], "2026-06-30")

    def test_discovery_rejects_stale_incomplete_disease_candidate_scope(self):
        original = current_discovery_candidate()
        original["disease_types"] = [
            disease
            for disease in original["disease_types"]
            if disease != "Aortic stenosis"
        ]
        original["searched_contexts"] = [
            context
            for context in original["searched_contexts"]
            if context["cancer"] != "Aortic stenosis"
        ]
        empty_search = monthly.EntrezSearchIds(
            [],
            {
                "complete": True,
                "reported_count": 0,
                "returned_unique_pmids": 0,
                "request_count": 1,
                "leaf_intervals": [
                    {
                        "publication_date_start": "2026-07-01",
                        "publication_date_end": "2026-07-31",
                        "reported_count": 0,
                        "returned_unique_pmids": 0,
                        "complete": True,
                    }
                ],
            },
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            monthly.save_json(output / "candidates.json", original)
            with (
                patch.object(monthly, "configure_entrez", return_value="working") as configure,
                patch.object(monthly, "saved_contexts", return_value=set()),
                patch.object(monthly, "entrez_search", return_value=empty_search) as search,
                patch.object(monthly, "entrez_fetch", return_value=({}, 0)),
            ):
                refreshed = monthly.discover(
                    "2026-07-01",
                    "2026-07-31",
                    output,
                    selected_exposures=["Vitamin K1"],
                )

        configure.assert_called_once_with()
        self.assertEqual(search.call_count, len(monthly.DISEASE_QUERIES))
        self.assertEqual(refreshed["disease_types"], list(monthly.DISEASE_QUERIES))
        self.assertIn(
            "Aortic stenosis",
            {context["cancer"] for context in refreshed["searched_contexts"]},
        )

    def test_all_history_esearch_uses_year_one_sentinel_to_make_maxdate_effective(self):
        class FakeHandle:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        with (
            patch.object(monthly.Entrez, "esearch", return_value=FakeHandle()) as search,
            patch.object(
                monthly.Entrez,
                "read",
                return_value={"Count": "1", "IdList": ["123"]},
            ),
        ):
            found = monthly.entrez_search("example query", None, "2026-06-30")

        self.assertEqual(found, ["123"])
        self.assertEqual(search.call_args.kwargs["mindate"], "0001/01/01")
        self.assertEqual(search.call_args.kwargs["maxdate"], "2026/06/30")
        self.assertEqual(search.call_args.kwargs["datetype"], "pdat")
        self.assertEqual(search.call_args.kwargs["retstart"], 0)

    def test_bounded_esearch_keeps_the_requested_lower_bound(self):
        class FakeHandle:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        with (
            patch.object(monthly.Entrez, "esearch", return_value=FakeHandle()) as search,
            patch.object(
                monthly.Entrez,
                "read",
                return_value={"Count": "0", "IdList": []},
            ),
        ):
            monthly.entrez_search("example query", "2026-07-01", "2026-07-31")

        self.assertEqual(search.call_args.kwargs["mindate"], "2026/07/01")
        self.assertEqual(search.call_args.kwargs["maxdate"], "2026/07/31")

    def test_esearch_retries_wrapped_429_and_5xx_runtime_errors(self):
        class FakeHandle:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        for status in (429, 502, 503):
            with self.subTest(status=status):
                with (
                    patch.object(
                        monthly.Entrez,
                        "esearch",
                        side_effect=[
                            RuntimeError(
                                f"HTTP Error {status}: transient backend failure"
                            ),
                            FakeHandle(),
                        ],
                    ) as search,
                    patch.object(
                        monthly.Entrez,
                        "read",
                        return_value={"Count": "1", "IdList": ["123"]},
                    ),
                    patch.object(monthly.time, "sleep") as sleep,
                ):
                    found = monthly.entrez_search(
                        "example query", "2026-07-01", "2026-07-31"
                    )
                self.assertEqual(found, ["123"])
                self.assertEqual(search.call_count, 2)
                sleep.assert_called_once_with(1)

    def test_esearch_does_not_retry_400_or_payload_invariants(self):
        class FakeHandle:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        with (
            patch.object(
                monthly.Entrez,
                "esearch",
                side_effect=RuntimeError("HTTP Error 400: Bad Request"),
            ) as search,
            patch.object(monthly.time, "sleep") as sleep,
            self.assertRaisesRegex(RuntimeError, "Bad Request"),
        ):
            monthly.entrez_search(
                "bad query", "2026-07-01", "2026-07-31"
            )
        self.assertEqual(search.call_count, 1)
        sleep.assert_not_called()

        with (
            patch.object(monthly.Entrez, "esearch", return_value=FakeHandle()) as search,
            patch.object(monthly.Entrez, "read", return_value=[]),
            patch.object(monthly.time, "sleep") as sleep,
            self.assertRaisesRegex(RuntimeError, "non-object"),
        ):
            monthly.entrez_search(
                "example query", "2026-07-01", "2026-07-31"
            )
        self.assertEqual(search.call_count, 1)
        sleep.assert_not_called()

    def test_efetch_uses_the_same_transient_retry_taxonomy(self):
        class FakeHandle:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        parsed = {"pmid": "123", "title": "Fetched"}
        with (
            patch.object(
                monthly.Entrez,
                "efetch",
                side_effect=[RuntimeError("HTTP Error 502: Bad Gateway"), FakeHandle()],
            ) as fetch,
            patch.object(
                monthly.Entrez,
                "read",
                return_value={"PubmedArticle": [{}], "PubmedBookArticle": []},
            ),
            patch.object(monthly, "article_record", return_value=parsed),
            patch.object(monthly.time, "sleep") as sleep,
        ):
            records, requests = monthly.entrez_fetch(["123"])
        self.assertEqual(records, {"123": parsed})
        self.assertEqual(requests, 2)
        self.assertEqual(fetch.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_efetch_retries_production_shaped_incomplete_read_499_bytes(self):
        class FakeHandle:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        parsed = {"pmid": "123", "title": "Fetched"}
        incomplete = http.client.IncompleteRead(b"x" * 499, None)
        # The generic status parser sees the byte count as 499; the concrete
        # exception type must take precedence over that false HTTP-status hit.
        self.assertEqual(monthly.entrez_http_status_codes(incomplete), [499])
        self.assertTrue(monthly.retryable_entrez_error(incomplete))
        with (
            patch.object(
                monthly.Entrez,
                "efetch",
                side_effect=[incomplete, FakeHandle()],
            ) as fetch,
            patch.object(
                monthly.Entrez,
                "read",
                return_value={"PubmedArticle": [{}], "PubmedBookArticle": []},
            ),
            patch.object(monthly, "article_record", return_value=parsed),
            patch.object(monthly.time, "sleep") as sleep,
        ):
            records, requests = monthly.entrez_fetch(["123"])

        self.assertEqual(records, {"123": parsed})
        self.assertEqual(requests, 2)
        self.assertEqual(fetch.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_efetch_retries_transient_efetch_result_error_envelope(self):
        class FakeHandle:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        parsed = {"pmid": "123", "title": "Fetched"}
        envelope_error = EntrezValidationError("eFetchResult")
        with (
            patch.object(monthly.Entrez, "efetch", return_value=FakeHandle()) as fetch,
            patch.object(
                monthly.Entrez,
                "read",
                side_effect=[
                    envelope_error,
                    {"PubmedArticle": [{}], "PubmedBookArticle": []},
                ],
            ),
            patch.object(monthly, "article_record", return_value=parsed),
            patch.object(monthly.time, "sleep") as sleep,
        ):
            records, requests = monthly.entrez_fetch(["123"])

        self.assertEqual(records, {"123": parsed})
        self.assertEqual(requests, 2)
        self.assertEqual(fetch.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_efetch_rejects_duplicate_parsed_pmids_before_dict_overwrite(self):
        class FakeHandle:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        with (
            patch.object(monthly.Entrez, "efetch", return_value=FakeHandle()) as fetch,
            patch.object(
                monthly.Entrez,
                "read",
                return_value={"PubmedArticle": [{}, {}], "PubmedBookArticle": []},
            ),
            patch.object(
                monthly,
                "article_record",
                side_effect=[{"pmid": "123"}, {"pmid": "123"}],
            ),
            patch.object(monthly.time, "sleep") as sleep,
            self.assertRaisesRegex(RuntimeError, "duplicate PMIDs: 123"),
        ):
            monthly.entrez_fetch(["123"])

        fetch.assert_called_once()
        sleep.assert_not_called()

    def test_discovery_efetch_resumes_completed_atomic_batches(self):
        pmids = [str(100000 + index) for index in range(205)]

        def records_for(batch):
            return {pmid: {"pmid": pmid, "title": f"Article {pmid}"} for pmid in batch}

        first_calls = []

        def interrupted_fetch(batch):
            first_calls.append(list(batch))
            if len(first_calls) == 2:
                raise RuntimeError("simulated EFetch interruption")
            return records_for(batch), 1

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(monthly, "entrez_fetch", side_effect=interrupted_fetch),
                self.assertRaisesRegex(RuntimeError, "simulated EFetch interruption"),
            ):
                monthly.resumable_discovery_efetch(
                    pmids,
                    output,
                    "1" * 64,
                )

            input_digest = monthly.discovery_efetch_input_digest(pmids, "1" * 64)
            first_checkpoint = monthly._discovery_efetch_checkpoint_path(
                output,
                input_digest,
                0,
            )
            second_checkpoint = monthly._discovery_efetch_checkpoint_path(
                output,
                input_digest,
                1,
            )
            self.assertTrue(first_checkpoint.is_file())
            self.assertFalse(second_checkpoint.exists())
            self.assertEqual(first_calls, [pmids[:100], pmids[100:200]])

            resumed_calls = []

            def resumed_fetch(batch):
                resumed_calls.append(list(batch))
                return records_for(batch), 1

            with patch.object(monthly, "entrez_fetch", side_effect=resumed_fetch):
                records, requests = monthly.resumable_discovery_efetch(
                    pmids,
                    output,
                    "1" * 64,
                )

            self.assertEqual(resumed_calls, [pmids[100:200], pmids[200:]])
            self.assertEqual(list(records), pmids)
            self.assertEqual(requests, 3)
            self.assertTrue(second_checkpoint.is_file())

    def test_discovery_efetch_ignores_stale_generation_directory(self):
        pmids = ["101", "102"]
        discovery_digest = "2" * 64
        input_digest = monthly.discovery_efetch_input_digest(pmids, discovery_digest)
        stale_input_digest = monthly.discovery_efetch_input_digest(
            pmids,
            "9" * 64,
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            stale_checkpoint_path = monthly._discovery_efetch_checkpoint_path(
                output,
                stale_input_digest,
                0,
            )
            monthly.save_json(
                stale_checkpoint_path,
                {
                    "stale_generation": True,
                },
            )
            fetched = {pmid: {"pmid": pmid} for pmid in pmids}
            with patch.object(
                monthly,
                "entrez_fetch",
                return_value=(fetched, 1),
            ) as fetch:
                records, requests = monthly.resumable_discovery_efetch(
                    pmids,
                    output,
                    discovery_digest,
                )

            fetch.assert_called_once_with(pmids)
            self.assertEqual(records, fetched)
            self.assertEqual(requests, 1)
            self.assertTrue(stale_checkpoint_path.is_file())
            checkpoint_path = monthly._discovery_efetch_checkpoint_path(
                output,
                input_digest,
                0,
            )
            replaced = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            self.assertEqual(replaced["input_digest"], input_digest)
            self.assertEqual(replaced["returned_pmids"], pmids)

    def test_discovery_efetch_rejects_contradictory_digest_in_current_shard(self):
        pmids = ["101"]
        discovery_digest = "8" * 64
        input_digest = monthly.discovery_efetch_input_digest(pmids, discovery_digest)
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            checkpoint_path = monthly._discovery_efetch_checkpoint_path(
                output,
                input_digest,
                0,
            )
            monthly.save_json(
                checkpoint_path,
                {
                    "schema_version": 1,
                    "status": "complete",
                    "input_digest": "0" * 64,
                },
            )
            original = checkpoint_path.read_bytes()
            with (
                patch.object(monthly, "entrez_fetch") as fetch,
                self.assertRaisesRegex(RuntimeError, "incomplete or corrupt"),
            ):
                monthly.resumable_discovery_efetch(
                    pmids,
                    output,
                    discovery_digest,
                )

            fetch.assert_not_called()
            self.assertEqual(checkpoint_path.read_bytes(), original)

    def test_discovery_efetch_fails_closed_on_corrupt_matching_checkpoint(self):
        pmids = ["101", "102"]
        discovery_digest = "3" * 64
        input_digest = monthly.discovery_efetch_input_digest(pmids, discovery_digest)
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            checkpoint_path = monthly._discovery_efetch_checkpoint_path(
                output,
                input_digest,
                0,
            )
            monthly.save_json(
                checkpoint_path,
                {
                    "schema_version": 1,
                    "status": "complete",
                    "input_digest": input_digest,
                    "batch_index": 0,
                    "requested_pmids": pmids,
                    "returned_pmids": ["101"],
                    "records": [{"pmid": "101"}],
                    "request_count": 1,
                },
            )
            original = checkpoint_path.read_bytes()
            with (
                patch.object(monthly, "entrez_fetch") as fetch,
                self.assertRaisesRegex(RuntimeError, "incomplete or corrupt"),
            ):
                monthly.resumable_discovery_efetch(
                    pmids,
                    output,
                    discovery_digest,
                )

            fetch.assert_not_called()
            self.assertEqual(checkpoint_path.read_bytes(), original)

    def test_discovery_efetch_does_not_checkpoint_incomplete_response(self):
        pmids = ["101", "102"]
        discovery_digest = "4" * 64
        input_digest = monthly.discovery_efetch_input_digest(pmids, discovery_digest)
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(
                    monthly,
                    "entrez_fetch",
                    return_value=({"101": {"pmid": "101"}}, 1),
                ),
                self.assertRaisesRegex(
                    RuntimeError,
                    "EFetch omitted requested PMIDs: 102",
                ),
            ):
                monthly.resumable_discovery_efetch(
                    pmids,
                    output,
                    discovery_digest,
                )

            self.assertFalse(
                monthly._discovery_efetch_checkpoint_path(
                    output,
                    input_digest,
                    0,
                ).exists()
            )

    def test_api_key_validation_uses_the_same_retry_taxonomy(self):
        class FakeHandle:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        environment = {
            "NCBI_EMAIL": "screening@example.org",
            "NCBI_API_KEY": "test-key",
        }
        with (
            patch.dict(monthly.os.environ, environment, clear=True),
            patch.object(monthly, "load_dotenv"),
            patch.object(
                monthly.Entrez,
                "esearch",
                side_effect=[RuntimeError("HTTP Error 502: Bad Gateway"), FakeHandle()],
            ) as search,
            patch.object(monthly.Entrez, "read", return_value={}),
            patch.object(monthly.time, "sleep") as sleep,
        ):
            self.assertEqual(monthly.configure_entrez(), "working")
        self.assertEqual(search.call_count, 2)
        sleep.assert_called_once_with(1)

        with (
            patch.dict(monthly.os.environ, environment, clear=True),
            patch.object(monthly, "load_dotenv"),
            patch.object(
                monthly.Entrez,
                "esearch",
                side_effect=RuntimeError("HTTP Error 400: Bad Request"),
            ) as search,
            patch.object(monthly.time, "sleep") as sleep,
        ):
            self.assertEqual(monthly.configure_entrez(), "rejected_http_400")
        self.assertEqual(search.call_count, 1)
        sleep.assert_not_called()

    def test_esearch_splits_large_date_ranges_without_10k_pagination(self):
        class FakeHandle:
            def __init__(self, record):
                self.record = record

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        records = {
            ("2026/07/01", "2026/07/02"): {
                "Count": "10001",
                "IdList": [],
            },
            ("2026/07/01", "2026/07/01"): {
                "Count": "5000",
                "IdList": [str(value) for value in range(1, 5001)],
            },
            ("2026/07/02", "2026/07/02"): {
                "Count": "5001",
                "IdList": [str(value) for value in range(5001, 10002)],
            },
        }
        calls = []

        def fake_search(**kwargs):
            calls.append(kwargs)
            return FakeHandle(records[(kwargs["mindate"], kwargs["maxdate"])])

        with (
            patch.object(monthly.Entrez, "esearch", side_effect=fake_search),
            patch.object(monthly.Entrez, "read", side_effect=lambda handle: handle.record),
        ):
            found = monthly.entrez_search(
                "example query", "2026-07-01", "2026-07-02"
            )

        self.assertEqual(len(calls), 3)
        self.assertTrue(all(call["retstart"] == 0 for call in calls))
        self.assertEqual(len(found), 10001)
        self.assertEqual(found.audit["reported_count"], 10001)
        self.assertEqual(found.audit["returned_unique_pmids"], 10001)
        self.assertEqual(found.audit["leaf_reported_count_sum"], 10001)
        self.assertEqual(found.audit["overlap_pmids_deduplicated"], 0)
        self.assertEqual(len(found.audit["leaf_intervals"]), 2)
        self.assertEqual(len(found.audit["split_intervals"]), 1)
        self.assertEqual(
            found.audit["split_intervals"][0]["returned_unique_pmids"],
            10001,
        )

    def test_esearch_accepts_fuzzy_pdat_overlap_when_child_union_matches_parent(self):
        class FakeHandle:
            def __init__(self, record):
                self.record = record

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        # PubMed can assign an imprecisely dated PMID to both adjacent pdat
        # leaves. These counts reproduce the persistent Calcium/CHD failure:
        # 3,455 + 7,036 leaf hits, with 61 shared PMIDs, yield 10,430 unique.
        left_ids = [str(value) for value in range(1, 3456)]
        right_ids = [str(value) for value in range(3395, 10431)]
        records = {
            ("2026/07/01", "2026/07/02"): {
                "Count": "10430",
                "IdList": [],
            },
            ("2026/07/01", "2026/07/01"): {
                "Count": "3455",
                "IdList": left_ids,
            },
            ("2026/07/02", "2026/07/02"): {
                "Count": "7036",
                "IdList": right_ids,
            },
        }

        def fake_search(**kwargs):
            return FakeHandle(records[(kwargs["mindate"], kwargs["maxdate"])])

        with (
            patch.object(monthly.Entrez, "esearch", side_effect=fake_search),
            patch.object(monthly.Entrez, "read", side_effect=lambda handle: handle.record),
            patch.object(monthly.time, "sleep") as sleep,
        ):
            found = monthly.entrez_search(
                "calcium and coronary heart disease",
                "2026-07-01",
                "2026-07-02",
            )

        self.assertEqual(len(found), 10430)
        self.assertEqual(len(set(found)), 10430)
        self.assertEqual(found.audit["reported_count"], 10430)
        self.assertEqual(found.audit["leaf_reported_count_sum"], 10491)
        self.assertEqual(found.audit["overlap_pmids_deduplicated"], 61)
        self.assertEqual(found.audit["snapshot_attempts"], 1)
        self.assertEqual(found.audit["request_count"], 3)
        self.assertEqual(
            found.audit["split_intervals"],
            [
                {
                    "publication_date_start": "2026-07-01",
                    "publication_date_end": "2026-07-02",
                    "parent_reported_count": 10430,
                    "left_reported_count": 3455,
                    "right_reported_count": 7036,
                    "child_reported_count_sum": 10491,
                    "returned_unique_pmids": 10430,
                    "overlap_pmids_deduplicated": 61,
                    "complete": True,
                }
            ],
        )
        sleep.assert_not_called()

    def test_esearch_retries_the_whole_query_after_live_count_drift(self):
        class FakeHandle:
            def __init__(self, record):
                self.record = record

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        left_ids = [str(value) for value in range(1, 4001)]
        first_right_ids = [str(value) for value in range(4001, 10001)]
        right_ids = [str(value) for value in range(4001, 10003)]
        records = iter(
            [
                {"Count": "10001", "IdList": []},
                {"Count": "4000", "IdList": left_ids},
                {"Count": "6000", "IdList": first_right_ids},
                {"Count": "10002", "IdList": []},
                {"Count": "4000", "IdList": left_ids},
                {"Count": "6002", "IdList": right_ids},
            ]
        )
        calls = []

        def fake_search(**kwargs):
            calls.append((kwargs["mindate"], kwargs["maxdate"]))
            return FakeHandle(next(records))

        with (
            patch.object(monthly.Entrez, "esearch", side_effect=fake_search),
            patch.object(monthly.Entrez, "read", side_effect=lambda handle: handle.record),
            patch.object(monthly.time, "sleep") as sleep,
        ):
            found = monthly.entrez_search(
                "example query", "2026-07-01", "2026-07-02"
            )

        expected_traversal = [
            ("2026/07/01", "2026/07/02"),
            ("2026/07/01", "2026/07/01"),
            ("2026/07/02", "2026/07/02"),
        ]
        self.assertEqual(calls, expected_traversal * 2)
        self.assertEqual(len(found), 10002)
        self.assertEqual(found.audit["reported_count"], 10002)
        self.assertEqual(found.audit["request_count"], 6)
        self.assertEqual(found.audit["snapshot_attempts"], 2)
        self.assertEqual(found.audit["leaf_reported_count_sum"], 10002)
        self.assertEqual(found.audit["overlap_pmids_deduplicated"], 0)
        self.assertEqual(len(found.audit["leaf_intervals"]), 2)
        sleep.assert_called_once_with(1)

    def test_esearch_fails_closed_after_bounded_live_count_drift_retries(self):
        class FakeHandle:
            def __init__(self, record):
                self.record = record

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        records = {
            ("2026/07/01", "2026/07/02"): {
                "Count": "10001",
                "IdList": [],
            },
            ("2026/07/01", "2026/07/01"): {
                "Count": "5000",
                "IdList": [str(value) for value in range(1, 5001)],
            },
            ("2026/07/02", "2026/07/02"): {
                "Count": "5002",
                "IdList": [str(value) for value in range(5001, 10003)],
            },
        }
        calls = []

        def fake_search(**kwargs):
            interval = (kwargs["mindate"], kwargs["maxdate"])
            calls.append(interval)
            return FakeHandle(records[interval])

        with (
            patch.object(monthly.Entrez, "esearch", side_effect=fake_search),
            patch.object(monthly.Entrez, "read", side_effect=lambda handle: handle.record),
            patch.object(monthly.time, "sleep") as sleep,
            self.assertRaisesRegex(
                RuntimeError,
                "stable complete-query snapshot after 3 attempts",
            ),
        ):
            monthly.entrez_search(
                "example query", "2026-07-01", "2026-07-02"
            )

        self.assertEqual(len(calls), 9)
        self.assertEqual(
            calls[0::3],
            [("2026/07/01", "2026/07/02")] * 3,
        )
        self.assertEqual(
            [item.args[0] for item in sleep.call_args_list],
            [1, 2],
        )

    def test_esearch_fails_when_one_day_exceeds_10000(self):
        class FakeHandle:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        with (
            patch.object(monthly.Entrez, "esearch", return_value=FakeHandle()),
            patch.object(
                monthly.Entrez,
                "read",
                return_value={"Count": "10001", "IdList": []},
            ),
            self.assertRaisesRegex(RuntimeError, "single publication day"),
        ):
            monthly.entrez_search(
                "example query", "2026-07-01", "2026-07-01"
            )

    def test_esearch_rejects_leaf_count_unique_mismatch(self):
        class FakeHandle:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        with (
            patch.object(monthly.Entrez, "esearch", return_value=FakeHandle()),
            patch.object(
                monthly.Entrez,
                "read",
                return_value={"Count": "2", "IdList": ["123", "123"]},
            ),
            self.assertRaisesRegex(RuntimeError, "Count/IdList mismatch"),
        ):
            monthly.entrez_search(
                "example query", "2026-07-01", "2026-07-01"
            )

    def test_all_history_date_filter_has_only_an_inclusive_upper_bound(self):
        self.assertTrue(monthly.date_overlaps_window("1850", None, "2026-06-30"))
        self.assertTrue(monthly.date_overlaps_window("2026-06-30", None, "2026-06-30"))
        self.assertFalse(monthly.date_overlaps_window("2026-07-01", None, "2026-06-30"))
        self.assertEqual(
            monthly.select_in_window_publication_date(
                {
                    "journal_publication_date": "2026-07-01",
                    "electronic_publication_date": "2026-06-30",
                },
                None,
                "2026-06-30",
            ),
            "2026-06-30",
        )

    def test_all_history_window_text_never_renders_none(self):
        self.assertEqual(
            monthly.publication_window_text(None, "2026-06-30"),
            "no lower publication-date limit through 2026-06-30",
        )
        self.assertEqual(
            monthly.publication_window_text("2026-07-01", "2026-07-31"),
            "2026-07-01 through 2026-07-31",
        )

    def test_all_history_cli_uses_a_separate_default_subdirectory(self):
        report_root = Path("/tmp/metavir-test-reports")
        with patch(
            "sys.argv",
            [
                "monthly_evidence_update.py",
                "--all-history-through",
                "2026-06-30",
                "--monthly-report-subdir",
                "--report-dir",
                str(report_root),
            ],
        ):
            args = monthly.parse_args()

        self.assertIsNone(args.start_date)
        self.assertEqual(args.end_date, "2026-06-30")
        self.assertEqual(
            args.output_dir,
            monthly.DATA_DIR / "monthly_updates" / "all_history_through_2026-06-30",
        )
        self.assertEqual(
            args.report_dir,
            report_root / "all_history_through_2026-06-30",
        )

    def test_all_history_cli_disallows_force(self):
        with patch(
            "sys.argv",
            [
                "monthly_evidence_update.py",
                "--all-history-through",
                "2026-06-30",
                "--force",
            ],
        ):
            with self.assertRaises(SystemExit):
                monthly.parse_args()

    def test_default_models_and_provider_specific_api_shapes(self):
        configured, gpt_api, deepseek_api = runtimes(
            [{"results": [{"context_id": "x", "decision": "PASS", "reason": "Relevant."}]}],
            [{"results": [{"context_id": "x", "decision": "PASS", "reason": "Relevant."}]}],
        )
        screening.call_json(
            configured["chatgpt"], "first", "system", "prompt", screening.empty_usage("gpt")
        )
        screening.call_json(
            configured["deepseek"], "first", "system", "prompt", screening.empty_usage("deepseek")
        )

        self.assertEqual(gpt_api.calls[0]["model"], "gpt-5.6-luna")
        self.assertEqual(
            [
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
            ],
            ["gpt-5.6-luna", "gpt-5.6-sol", "gpt-5.6-luna"],
        )
        self.assertIn("text", gpt_api.calls[0])
        self.assertEqual(gpt_api.calls[0]["text"]["format"]["type"], "json_schema")
        self.assertNotIn("messages", gpt_api.calls[0])
        self.assertEqual(deepseek_api.calls[0]["model"], "deepseek-v4-flash")
        self.assertEqual(deepseek_api.calls[0]["response_format"], {"type": "json_object"})
        self.assertIn("OUTPUT CONTRACT", deepseek_api.calls[0]["messages"][1]["content"])
        self.assertEqual(deepseek_api.calls[0]["max_tokens"], 8192)

    def test_tracks_share_cornell_gateway_but_keep_separate_clients(self):
        calls = []

        def factory(**kwargs):
            calls.append(kwargs)
            return object()

        environment = {
            "CORNELL_API_KEY": "cornell-secret",
            "CORNELL_API_BASE_URL": "https://gateway.example/v1",
            "CHATGPT_API_KEY": "ignored-direct-gpt-secret",
            "DEEPSEEK_API_KEY": "ignored-direct-deepseek-secret",
        }
        with patch.dict("os.environ", environment, clear=True):
            gpt = screening.configure_runtime("chatgpt", Path("/missing"), factory)
            deepseek = screening.configure_runtime("deepseek", Path("/missing"), factory)

        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["api_key"], "cornell-secret")
        self.assertEqual(calls[1]["api_key"], "cornell-secret")
        self.assertEqual(calls[0]["base_url"], "https://gateway.example/v1")
        self.assertEqual(calls[1]["base_url"], "https://gateway.example/v1")
        self.assertEqual(calls[0]["timeout"], 600.0)
        self.assertEqual(calls[1]["timeout"], 600.0)
        self.assertEqual(calls[0]["max_retries"], 0)
        self.assertEqual(calls[1]["max_retries"], 0)
        self.assertEqual(gpt.api_style, "responses")
        self.assertEqual(deepseek.api_style, "chat_completions")

    def test_gateway_timeout_is_configurable_and_validated(self):
        calls = []

        def factory(**kwargs):
            calls.append(kwargs)
            return object()

        environment = {
            "CORNELL_API_KEY": "cornell-secret",
            "CORNELL_API_BASE_URL": "https://gateway.example/v1",
            "LLM_REQUEST_TIMEOUT_SECONDS": "725.5",
        }
        with patch.dict("os.environ", environment, clear=True):
            screening.configure_runtime("chatgpt", Path("/missing"), factory)
        self.assertEqual(calls[0]["timeout"], 725.5)
        self.assertEqual(calls[0]["max_retries"], 0)

        for invalid in ("", "zero", "0", "-1", "nan", "inf"):
            with self.subTest(invalid=invalid), patch.dict(
                "os.environ",
                {**environment, "LLM_REQUEST_TIMEOUT_SECONDS": invalid},
                clear=True,
            ):
                with self.assertRaisesRegex(
                    RuntimeError,
                    "LLM_REQUEST_TIMEOUT_SECONDS",
                ):
                    screening.configure_runtime(
                        "chatgpt",
                        Path("/missing"),
                        factory,
                    )

    def test_cornell_gateway_credentials_are_required_for_both_tracks(self):
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "CORNELL_API_KEY"):
                screening.configure_runtime("chatgpt", Path("/missing"), lambda **_: object())

        with patch.dict("os.environ", {"CORNELL_API_KEY": "secret"}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "CORNELL_API_BASE_URL"):
                screening.configure_runtime("deepseek", Path("/missing"), lambda **_: object())

    def test_existing_mykey_aliases_configure_both_cornell_tracks(self):
        calls = []

        def factory(**kwargs):
            calls.append(kwargs)
            return object()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mykey.env").write_text(
                'Cornell_API_Key = "local-cornell-secret"\n'
                'API_Base_URI = "https://gateway.example/v1"\n',
                encoding="utf-8",
            )
            with patch.dict("os.environ", {}, clear=True):
                screening.configure_runtime("chatgpt", root, factory)
                screening.configure_runtime("deepseek", root, factory)

        self.assertEqual([call["api_key"] for call in calls], [
            "local-cornell-secret",
            "local-cornell-secret",
        ])
        self.assertEqual([call["base_url"] for call in calls], [
            "https://gateway.example/v1",
            "https://gateway.example/v1",
        ])

    def test_full_text_trigger_is_exact_and_moderate_can_pool(self):
        complete = screening._normalise_extraction(extraction())
        moderate = screening._strict_jbi(jbi_answers(yes=6))
        fair = screening._strict_jbi(jbi_answers(yes=5))
        incomplete = screening._normalise_extraction(extraction(cases=None))

        self.assertFalse(screening.needs_full_text(complete, moderate))
        self.assertTrue(screening.is_poolable(complete, moderate))
        self.assertTrue(screening.needs_full_text(complete, fair))
        self.assertFalse(screening.is_poolable(complete, fair))
        self.assertFalse(screening.needs_full_text(incomplete, moderate))
        self.assertTrue(screening.is_poolable(incomplete, moderate))

        missing_comparison = screening._normalise_extraction(extraction())
        missing_comparison["comparison_type"] = None
        self.assertFalse(screening.needs_full_text(missing_comparison, moderate))
        self.assertTrue(screening.is_poolable(missing_comparison, moderate))

    def test_wald_ci_from_p_completes_key_evidence(self):
        raw = extraction()
        raw["p_value_is_two_sided_wald"] = True
        raw["ci_lower"] = None
        raw["ci_upper"] = None
        raw["evidence"]["confidence_interval"] = None

        normalized = screening._normalise_extraction(raw)
        moderate = screening._strict_jbi(jbi_answers(yes=6))

        self.assertLess(normalized["ci_lower"], normalized["effect_size"])
        self.assertGreater(normalized["ci_upper"], normalized["effect_size"])
        self.assertEqual(
            normalized["ci_method"], screening.WALD_CONFIDENCE_INTERVAL_METHOD
        )
        self.assertTrue(screening.is_poolable(normalized, moderate))

    def test_wald_p_value_from_ci_is_retained_with_provenance(self):
        raw = extraction()
        raw["p_value"] = None
        raw["evidence"]["p_value"] = None

        normalized = screening._normalise_extraction(raw)

        self.assertGreater(normalized["p_value"], 0)
        self.assertLess(normalized["p_value"], 1)
        self.assertEqual(
            normalized["p_value_method"], screening.WALD_P_VALUE_METHOD
        )

    def test_p_value_boundary_accepts_one_and_rejects_zero(self):
        self.assertEqual(screening._number_or_none(1, "p_value"), 1)
        self.assertEqual(screening._wald_p_value_input(1), 1.0)
        self.assertIsNone(screening._wald_p_value_input(0))
        self.assertIsNone(
            screening.wald_ratio_ci_from_effect_p(0.82, 1, "HR")
        )
        with self.assertRaisesRegex(
            screening.ScreeningValidationError, "greater than zero"
        ):
            screening._number_or_none(0, "p_value")

    def test_p_value_wrappers_preserve_reported_form_and_bound_semantics(self):
        for reported, expected, exact in (
            ("P = 0.03", 0.03, True),
            ("p<0.01", 0.01, False),
            ("P(trend) ≤ 0.05", 0.05, False),
            ("P less than .05", 0.05, False),
            ("P-value ≥ 0.20", 0.20, False),
        ):
            with self.subTest(reported=reported):
                raw = extraction()
                raw["p_value"] = reported
                raw["evidence"]["p_value"] = evidence_entry(
                    f"The reported result was {reported}."
                )
                normalized = screening._normalise_extraction(raw)

                self.assertEqual(normalized["p_value"], expected)
                self.assertEqual(normalized["p_value_reported_as"], reported)
                self.assertIs(normalized["p_value_is_exact"], exact)

    def test_unparseable_qualitative_p_value_becomes_missing_not_invalid(self):
        self.assertIsNone(
            screening._number_or_none("P reported only as highly significant", "p_value")
        )
        self.assertIsNone(
            screening._number_or_none("P reported as 5%", "p_value")
        )
        raw = extraction()
        raw["ci_lower"] = None
        raw["ci_upper"] = None
        raw["p_value"] = "significance could not be estimated from the abstract"
        raw["evidence"]["confidence_interval"] = None
        raw["evidence"]["p_value"] = evidence_entry(
            "Statistical significance could not be estimated from the abstract."
        )

        normalized = screening._normalise_extraction(raw)

        self.assertIsNone(normalized["p_value"])
        self.assertEqual(
            normalized["p_value_reported_as"],
            "significance could not be estimated from the abstract",
        )
        self.assertFalse(normalized["p_value_is_exact"])
        self.assertIn("ci_lower", screening.missing_key_fields(normalized))

    def test_reported_trend_p_without_excerpt_cannot_drive_wald_ci(self):
        raw = extraction()
        raw["ci_lower"] = None
        raw["ci_upper"] = None
        raw["p_value"] = "P(trend) = 0.03"
        raw["evidence"]["confidence_interval"] = None
        raw["evidence"]["p_value"] = None

        normalized = screening._normalise_extraction(raw)

        self.assertEqual(normalized["p_value"], 0.03)
        self.assertFalse(normalized["p_value_is_exact"])
        self.assertIsNone(normalized["ci_lower"])
        self.assertIsNone(normalized["ci_upper"])

    def test_special_bound_and_qualitative_p_reports_cannot_drive_wald_ci(self):
        special_reports = (
            "P for linear trend = 0.03",
            "P linear trend = 0.03",
            "P-value for trend = 0.03",
            "P for nonlinearity = 0.03",
            "P for curvature = 0.03",
            "likelihood-ratio-test p = 0.03",
            "log-rank p = 0.03",
            "joint-test p = 0.03",
            "ANOVA P = 0.03",
            "chi-square test P = 0.03",
            "LRT P = 0.03",
            "P for homogeneity = 0.03",
        )
        for reported in special_reports:
            with self.subTest(reported=reported):
                raw = extraction()
                raw["ci_lower"] = None
                raw["ci_upper"] = None
                raw["p_value"] = reported
                raw["evidence"]["confidence_interval"] = None
                raw["evidence"]["p_value"] = None

                normalized = screening._normalise_extraction(raw)

                self.assertEqual(normalized["p_value"], 0.03)
                self.assertEqual(normalized["p_value_reported_as"], reported)
                self.assertFalse(normalized["p_value_is_exact"])
                self.assertIsNone(normalized["ci_lower"])
                self.assertIsNone(normalized["ci_upper"])

        for reported in (
            "P under 0.05",
            "P over 0.05",
            "P not exceeding 0.05",
            "P did not exceed 0.05",
            "P does not exceed 0.05",
            "P approximately 0.05",
            "P about 0.05",
            "P ≈ 0.05",
        ):
            with self.subTest(reported=reported):
                raw = extraction()
                raw["ci_lower"] = None
                raw["ci_upper"] = None
                raw["p_value"] = reported
                raw["evidence"]["confidence_interval"] = None
                raw["evidence"]["p_value"] = None
                normalized = screening._normalise_extraction(raw)
                self.assertEqual(normalized["p_value"], 0.05)
                self.assertFalse(normalized["p_value_is_exact"])
                self.assertIsNone(normalized["ci_lower"])

        qualitative = extraction()
        qualitative["p_value"] = "not statistically significant at 0.05"
        normalized = screening._normalise_extraction(qualitative)
        self.assertIsNotNone(normalized["p_value"])
        self.assertEqual(
            normalized["p_value_reported_as"],
            "not statistically significant at 0.05",
        )
        self.assertEqual(normalized["p_value_method"], screening.WALD_P_VALUE_METHOD)

        for reported in (
            "P unavailable for the endpoint; subgroup category 0.5",
            "P was not reported for the endpoint; category 0.5",
        ):
            with self.subTest(reported=reported):
                raw = extraction()
                raw["p_value"] = reported
                normalized = screening._normalise_extraction(raw)
                self.assertIsNotNone(normalized["p_value"])
                self.assertEqual(normalized["p_value_reported_as"], reported)
                self.assertFalse(normalized["p_value_is_exact"])
                self.assertEqual(normalized["p_value_method"], screening.WALD_P_VALUE_METHOD)

    def test_exact_p_is_not_bounded_by_unrelated_comparison_prose(self):
        raw = extraction()
        raw["p_value_is_two_sided_wald"] = True
        raw["ci_lower"] = None
        raw["ci_upper"] = None
        raw["p_value"] = "P = 0.03"
        raw["evidence"]["confidence_interval"] = None
        raw["evidence"]["p_value"] = evidence_entry(
            "Participants were older than 50 years and above the median; P = 0.03."
        )

        normalized = screening._normalise_extraction(raw)

        self.assertTrue(normalized["p_value_is_exact"])
        self.assertIsNotNone(normalized["ci_lower"])
        self.assertIsNotNone(normalized["ci_upper"])

    def test_wald_ci_is_not_inverted_from_a_p_value_lower_bound(self):
        raw = extraction()
        raw["ci_lower"] = None
        raw["ci_upper"] = None
        raw["p_value"] = ">0.05"
        raw["evidence"]["confidence_interval"] = None
        raw["evidence"]["p_value"] = evidence_entry("The p value was >0.05.")

        normalized = screening._normalise_extraction(raw)

        self.assertIsNone(normalized["ci_lower"])
        self.assertIsNone(normalized["ci_upper"])

    def test_wald_ci_rejects_trend_p_value_for_target_estimate(self):
        raw = extraction()
        raw["ci_lower"] = None
        raw["ci_upper"] = None
        raw["evidence"]["confidence_interval"] = None
        raw["evidence"]["p_value"] = evidence_entry(
            "The p for trend across intake quartiles was 0.03."
        )

        normalized = screening._normalise_extraction(raw)

        self.assertIsNone(normalized["ci_lower"])
        self.assertIsNone(normalized["ci_upper"])

    def test_invalid_quantitative_fields_trigger_third_round_gate(self):
        extraction_record = screening._normalise_extraction(extraction())
        extraction_record["p_value"] = 0
        moderate = screening._strict_jbi(jbi_answers(yes=6))

        self.assertEqual(screening.invalid_key_fields(extraction_record), [])
        self.assertTrue(screening.is_poolable(extraction_record, moderate))
        extraction_record["ci_lower"] = None
        extraction_record["ci_upper"] = None
        self.assertEqual(screening.invalid_key_fields(extraction_record), ["p_value"])
        self.assertTrue(screening.needs_full_text(extraction_record, moderate))
        self.assertFalse(screening.is_poolable(extraction_record, moderate))

    def test_manual_full_text_adjudications_are_conservative_and_validated(self):
        context_id = "123|Tomato|Prostate cancer"
        packet = {
            "schema_version": 1,
            "recorded_at": "2026-08-21T01:20:00+08:00",
            "adjudications": [
                {
                    "context_id": context_id,
                    "full_text_status": "ELIGIBLE_NOT_POOLABLE",
                    "exclusion_code": None,
                    "reason": "The full text reports no poolable ratio estimate.",
                }
            ],
        }
        with tempfile.TemporaryDirectory() as temporary:
            output_dir = Path(temporary)
            (output_dir / screening.FULL_TEXT_MANUAL_ADJUDICATIONS_FILENAME).write_text(
                json.dumps(packet), encoding="utf-8"
            )
            adjudications = screening.load_full_text_manual_adjudications(
                output_dir, {context_id: {"context_id": context_id}}
            )

        self.assertEqual(
            adjudications[context_id]["full_text_status"],
            "ELIGIBLE_NOT_POOLABLE",
        )

    def test_unclear_comparison_direction_is_imputed_without_triggering_full_text(self):
        unclear = extraction()
        unclear["comparison_type"] = "unclear"
        unclear["evidence"]["comparison"] = evidence_entry(
            "The comparison direction was unclear."
        )
        normalized = screening._normalise_extraction(unclear)
        moderate = screening._strict_jbi(jbi_answers(yes=6))

        self.assertEqual(normalized["comparison_type"], "Higher versus lower")
        self.assertTrue(normalized["effect_direction_imputed"])
        self.assertNotIn("comparison_type", screening.missing_key_fields(normalized))
        self.assertFalse(screening.needs_full_text(normalized, moderate))

    def test_jbi_na_answers_cannot_inflate_quality(self):
        answers = {f"q{index}": "NA" for index in range(1, 14)}
        answers["q1"] = "Yes"
        rated = screening._strict_jbi(
            {"checklist_type": "cohort", "answers": answers}
        )
        self.assertEqual(rated["score_percent"], 9.1)
        self.assertEqual(rated["grade"], "Fair")

    def test_quantitative_validation_keeps_values_and_blanks_bad_excerpts(self):
        bad_number = extraction()
        bad_number["effect_size"] = "not ascertainable"
        with self.assertRaises(screening.ScreeningValidationError):
            screening._normalise_extraction(bad_number)

        candidates = candidate()
        expected = screening.expected_contexts(candidates)
        cid = next(iter(expected))
        unsupported = extraction()
        unsupported["evidence"]["effect_size"] = evidence_entry(
            "This sentence is not present in the supplied abstract."
        )
        result = screening.validate_second(
            {
                "results": [
                    {
                        "context_id": cid,
                        "eligibility": "INCLUDE",
                        "exclusion_code": None,
                        "reason": "The study reports an eligible estimate.",
                        "extraction": unsupported,
                        "jbi": jbi_answers(yes=6),
                    }
                ]
            },
            expected,
        )[0]
        self.assertEqual(result["extraction"]["effect_size"], 0.82)
        self.assertIn(
            "adjusted hazard ratio was 0.82",
            result["extraction"]["evidence"]["effect_size"]["excerpt"],
        )

        wrong_url = extraction()
        wrong_url["evidence"]["effect_size"] = evidence_entry(
            "The adjusted hazard ratio was 0.82.",
            url="https://pubmed.ncbi.nlm.nih.gov/51234/",
        )
        with self.assertRaises(screening.ScreeningValidationError):
            screening.validate_second(
                {
                    "results": [
                        {
                            "context_id": cid,
                            "eligibility": "INCLUDE",
                            "exclusion_code": None,
                            "reason": "The study reports an eligible estimate.",
                            "extraction": wrong_url,
                            "jbi": jbi_answers(yes=6),
                        }
                    ]
                },
                expected,
            )

    def test_percent_effect_uses_relevant_text_without_printed_ratio(self):
        raw = extraction()
        raw.update(
            {
                "effect_size": 1.19,
                "effect_type": "percent higher risk",
                "ci_lower": None,
                "ci_upper": None,
                "p_value": None,
            }
        )
        raw["evidence"]["effect_size"] = evidence_entry(
            "Observed biopsies suggested a 19% higher risk of high-grade prostate cancer."
        )
        raw["evidence"]["confidence_interval"] = None
        raw["evidence"]["p_value"] = None
        source = (
            "Observed biopsies suggested a 19% higher risk of high-grade prostate cancer."
        )

        normalized = screening._normalise_extraction(
            raw,
            required_source="abstract",
            source_text=source,
            source_identifier="123",
        )

        self.assertEqual(normalized["effect_type"], "RR")
        self.assertEqual(normalized["effect_size"], 1.19)
        self.assertIn("19% higher risk", normalized["evidence"]["effect_size"]["excerpt"])

    def test_raw_percentage_effect_is_converted_to_ratio(self):
        for raw_value, label, statement, expected in (
            (91, "percent increase in risk", "Risk increased by 91%.", 1.91),
            (63, "63% higher risk", "Participants had a 63% higher risk.", 1.63),
            (37, "percent lower risk", "Participants had a 37% lower risk.", 0.63),
            (1.91, "percent increase in risk", "Risk increased by 91%.", 1.91),
        ):
            raw = extraction()
            raw.update(
                {
                    "effect_size": raw_value,
                    "effect_type": label,
                    "ci_lower": None,
                    "ci_upper": None,
                    "p_value": None,
                }
            )
            raw["evidence"]["effect_size"] = evidence_entry(statement)
            raw["evidence"]["confidence_interval"] = None
            raw["evidence"]["p_value"] = None

            normalized = screening._normalise_extraction(raw, source_text=statement)

            self.assertAlmostEqual(normalized["effect_size"], expected)

    def test_missing_audit_excerpts_and_qualitative_p_value_are_handled(self):
        raw = extraction()
        raw["p_value"] = "not statistically significant"
        raw["total_n"] = 398
        raw["cases"] = 133
        raw["evidence"]["sample_size"] = None
        raw["evidence"]["cases"] = None
        raw["evidence"]["design"] = evidence_entry("This quotation is not in the source.")
        raw["evidence"]["exposure_measurement"] = None

        normalized = screening._normalise_extraction(raw, source_text="No numerical sample statement.")

        self.assertIsNotNone(normalized["p_value"])
        self.assertEqual(normalized["p_value_method"], screening.WALD_P_VALUE_METHOD)
        self.assertEqual(normalized["total_n"], 398)
        self.assertEqual(normalized["cases"], 133)
        self.assertIsNone(normalized["evidence"]["sample_size"])
        self.assertEqual(normalized["evidence"]["design"]["excerpt"], "")

    def test_absolute_mean_difference_is_excluded_from_ratio_meta_analysis(self):
        candidates = candidate()
        expected = screening.expected_contexts(candidates)
        cid = next(iter(expected))
        raw = extraction()
        raw["effect_size"] = 0
        raw["effect_type"] = "absolute mean difference in serum concentration"

        result = screening.validate_second(
            {
                "results": [
                    {
                        "context_id": cid,
                        "eligibility": "INCLUDE",
                        "exclusion_code": None,
                        "reason": "The study reports a mean difference.",
                        "extraction": raw,
                        "jbi": jbi_answers(yes=6),
                    }
                ]
            },
            expected,
        )[0]

        self.assertEqual(result["eligibility"], "EXCLUDE")
        self.assertEqual(result["exclusion_code"], "S2-NO-TARGET-ESTIMATE")
        self.assertIsNone(result["extraction"])

    def test_model_exclusion_with_extraction_or_jbi_fails_closed(self):
        candidates = candidate()
        expected = screening.expected_contexts(candidates)
        for field, value, omit in (
            ("extraction", extraction(), False),
            ("jbi", jbi_answers(yes=6), False),
            ("extraction", None, True),
            ("jbi", None, True),
        ):
            with self.subTest(field=field, omit=omit):
                payload = second_exclude_payload("123")
                if omit:
                    del payload["results"][0][field]
                else:
                    payload["results"][0][field] = value
                with self.assertRaisesRegex(
                    screening.ScreeningValidationError,
                    rf"must have null {field}",
                ):
                    screening.validate_second(payload, expected)

    def test_gender_ethnicity_and_field_specific_evidence_are_saved(self):
        normalized = screening._normalise_extraction(extraction())
        self.assertEqual(normalized["ethnicity"], "NA")
        self.assertEqual(normalized["location"], "Sweden")

        no_ethnicity_evidence = extraction()
        no_ethnicity_evidence["evidence"]["ethnicity"] = None
        ethnicity_na = screening._normalise_extraction(no_ethnicity_evidence)
        self.assertEqual(ethnicity_na["ethnicity"], "NA")

        china = screening.infer_ethnicity(
            {
                "country": "China",
                "population": "Chinese adults",
                "evidence": {"ethnicity": {"excerpt": "Participants in China"}},
            }
        )
        self.assertEqual(china[0], "NA")
        for country in ("Japan", "Finland", "Nigeria", "United States"):
            inferred = screening.infer_ethnicity(
                {
                    "country": country,
                    "population": None,
                    "evidence": {"ethnicity": {"excerpt": f"Participants in {country}"}},
                }
            )
            self.assertEqual(inferred[0], "NA")
        explicit_white = screening.infer_ethnicity(
            {
                "country": "United States",
                "ethnicity": "Caucasian",
                "population": "Caucasian participants",
                "evidence": {"ethnicity": {"excerpt": "Caucasian participants"}},
            }
        )
        self.assertEqual(explicit_white[0], "Caucasian")
        mixed = screening.infer_ethnicity(
            {
                "country": "Sweden and China",
                "ethnicity": "Swedish and Chinese",
                "population": "Swedish and Chinese men",
                "evidence": {"ethnicity": {"excerpt": "Swedish and Chinese men"}},
            }
        )
        self.assertEqual(mixed[0], "Swedish and Chinese")

        country_only = extraction(country="China")
        country_only["ethnicity"] = "Asian"
        country_only["evidence"]["ethnicity"] = evidence_entry(
            "Participants were recruited in China."
        )
        country_only["evidence"]["location"] = evidence_entry(
            "Participants were recruited in China."
        )
        country_only["gender"] = "male"
        country_only["evidence"]["gender"] = evidence_entry(
            "The analytic cohort included men."
        )
        normalized_country_only = screening._normalise_extraction(
            country_only,
            required_source="abstract",
            source_text=(
                "Participants were recruited in China. "
                "The analytic cohort included men."
            ),
            source_identifier="123",
        )
        self.assertEqual(normalized_country_only["ethnicity"], "NA")
        self.assertEqual(normalized_country_only["gender"], "male")

        r3_attempt = copy.deepcopy(normalized_country_only)
        r3_attempt["ethnicity"] = "Asian"
        r3_attempt["location"] = "Beijing"
        r3_attempt["gender"] = "female"
        r3_attempt["evidence"]["ethnicity"] = evidence_entry(
            "The full text describes Asian participants.", source="full_text"
        )
        r3_attempt["evidence"]["location"] = evidence_entry(
            "Participants were recruited in Beijing.", source="full_text"
        )
        r3_attempt["evidence"]["gender"] = evidence_entry(
            "The full text describes women.", source="full_text"
        )
        merged = screening._merge_extractions(normalized_country_only, r3_attempt)
        self.assertEqual(merged["ethnicity"], "NA")
        self.assertEqual(merged["location"], "China")
        self.assertEqual(merged["gender"], "male")

        mixed = extraction()
        mixed["gender"] = "mixed"
        mixed["evidence"]["gender"] = evidence_entry(
            "The analytic population included men and women."
        )
        normalized_mixed = screening._normalise_extraction(
            mixed,
            required_source="abstract",
            source_text="The analytic population included men and women.",
            source_identifier="123",
        )
        self.assertEqual(normalized_mixed["gender"], "mixed")

        unsupported = extraction()
        unsupported["gender"] = "female"
        unsupported["evidence"]["gender"] = None
        self.assertEqual(
            screening._normalise_extraction(unsupported)["gender"],
            "NA",
        )

        item = {
            "pmid": "123",
            "pmcid": "PMC123",
            "published_date": "2026-07-15",
            "title": "Example",
            "authors": ["Example A"],
            "journal": "Journal",
            "pubmed_url": "https://pubmed.ncbi.nlm.nih.gov/123/",
            "cancer": "Prostate cancer",
            "extraction": normalized,
            "jbi": screening._strict_jbi(jbi_answers(yes=6)),
        }
        row = monthly.study_row(item)
        self.assertEqual(row["PMCID"], "PMC123")
        self.assertEqual(row["Ethnicity"], "NA")
        self.assertEqual(row["Gender"], "NA")
        self.assertEqual(row["Location"], "Sweden")
        self.assertIn("1,000 participants", row["extraction_supporting_text"]["sample_size"])
        self.assertIn("0.70 to 0.96", row["extraction_supporting_text"]["confidence_interval"])
        self.assertEqual(row["exposure_subtype"], "whole_food")

    def test_missing_gender_and_ethnicity_do_not_trigger_full_text(self):
        normalized = screening._normalise_extraction(extraction())
        self.assertEqual(normalized["gender"], "NA")
        self.assertEqual(normalized["ethnicity"], "NA")
        jbi = screening._strict_jbi(jbi_answers(yes=6))
        self.assertFalse(screening.needs_full_text(normalized, jbi))
        self.assertFalse(
            screening.is_full_text_candidate(
                {
                    "eligibility": "INCLUDE",
                    "pmcid": "PMC123",
                    "extraction": normalized,
                    "jbi": jbi,
                }
            )
        )

    def test_numeric_evidence_excerpt_is_repaired_from_supplied_abstract(self):
        raw = extraction()
        raw["ci_upper"] = 0.97
        raw["evidence"]["confidence_interval"] = evidence_entry(
            "The adjusted hazard ratio was 0.82."
        )
        source_text = candidate()["articles"][0]["abstract"].replace("0.96", "0.97")

        normalized = screening._normalise_extraction(
            raw,
            required_source="abstract",
            source_text=source_text,
            source_identifier="123",
        )

        repaired = normalized["evidence"]["confidence_interval"]["excerpt"]
        self.assertIn("0.70 to 0.97", repaired)

    def test_hyphenated_confidence_interval_does_not_make_upper_bound_negative(self):
        for interval in ("0.70-0.97", "0.70--0.97", "0.70 -0.97"):
            self.assertEqual(
                screening._numbers_in_text(f"OR 0.82; 95% CI: {interval}"),
                [0.82, 95.0, 0.70, 0.97],
            )
        excerpt, components = screening._source_excerpt_for_numeric_field(
            "ci_upper",
            0.97,
            "Tomato products were associated with risk (OR 0.82; 95% CI: 0.70-0.97).",
            {"effect_size": 0.82, "ci_lower": 0.70},
        )
        self.assertIn("0.70-0.97", excerpt)
        self.assertEqual(components, ())

    def test_unusual_decimal_typography_is_normalized_for_matching(self):
        self.assertEqual(screening._numbers_in_text("HR 0·53; CI 0·34, 0·85"), [0.53, 0.34, 0.85])
        self.assertEqual(screening._numbers_in_text("CI 0. 46-0.99"), [0.46, 0.99])

    def test_spaced_thousands_are_recognized_as_one_sample_size(self):
        for text in (
            "We examined 142 251 men in the cohort.",
            "Using data from 27\u2009859 men, we emulated a target trial.",
        ):
            excerpt, components = screening._source_excerpt_for_numeric_field(
                "total_n",
                screening._numbers_in_text(text)[0],
                text,
            )
            self.assertTrue(excerpt)
            self.assertEqual(components, ())

    def test_total_sample_can_be_derived_from_reported_cases_and_controls(self):
        source_text = (
            "Cases (n = 193) were men with prostate cancer diagnosed in three hospitals, "
            "and controls (n = 197) were matched by age and county."
        )
        excerpt, components = screening._source_excerpt_for_numeric_field(
            "total_n",
            390,
            source_text,
            {"cases": 193},
        )
        self.assertIn("193", excerpt)
        self.assertIn("197", excerpt)
        self.assertEqual(components, (193.0, 197.0))

        evidence = evidence_entry("Cases (n = 193) were enrolled.")
        screening._require_numeric_support(
            "total_n",
            390,
            evidence,
            source_text=source_text,
            extraction={"cases": 193},
        )
        self.assertIn("193", evidence["excerpt"])
        self.assertIn("193 + 197 = 390", evidence["location"])

    def test_written_and_semantically_derived_sample_sizes_are_supported(self):
        for total_n, source_text, expected_components in (
            (60, "Sixty volunteers with HG-PIN were enrolled.", ()),
            (312, "A prospective case-control study included 156 pairs of cases and controls.", (156.0, 156.0)),
            (
                394,
                "The study included 197 cases and an equal number of matched controls.",
                (197.0, 197.0),
            ),
            (
                81,
                "A 1:2 matched case-control study included Twenty-seven cases of prostate cancer.",
                (27.0, 54.0),
            ),
        ):
            excerpt, components = screening._source_excerpt_for_numeric_field(
                "total_n",
                total_n,
                source_text,
            )
            self.assertTrue(excerpt)
            self.assertEqual(components, expected_components)

    def test_cases_can_be_derived_from_arm_specific_counts(self):
        source_text = "No difference in prostate cancer cases was observed: 5 of 49 versus 9 of 48."
        excerpt, components = screening._source_excerpt_for_numeric_field(
            "cases",
            14,
            source_text,
        )
        self.assertTrue(excerpt)
        self.assertEqual(components, (5.0, 9.0))

    def test_mr_and_genotype_interactions_receive_explicit_exclusion_codes(self):
        for title, expected_code in (
            ("Mendelian randomization of tomato and prostate cancer", "S2-MENDELIAN-RANDOMIZATION"),
            ("Two-sample MR of tomato and prostate cancer", "S2-MENDELIAN-RANDOMIZATION"),
            ("MR analysis of lycopene and prostate cancer", "S2-MENDELIAN-RANDOMIZATION"),
            ("An MR study of tomato intake", "S2-MENDELIAN-RANDOMIZATION"),
            ("Genetically predicted lycopene and prostate cancer", "S2-MENDELIAN-RANDOMIZATION"),
            ("Genetic variants as instrumental variables for lycopene", "S2-MENDELIAN-RANDOMIZATION"),
            ("Instrumental-variable analysis using SNPs", "S2-MENDELIAN-RANDOMIZATION"),
            ("Genotype-diet interaction and prostate cancer", "S2-GENOTYPE-INTERACTION"),
            ("Interaction between tomato intake and rs123 genotype", "S2-GENOTYPE-INTERACTION"),
            ("Effect modification by genotype in a tomato cohort", "S2-GENOTYPE-INTERACTION"),
            ("G×E analysis of diet and prostate cancer", "S2-GENOTYPE-INTERACTION"),
            ("Gene–diet interaction and prostate cancer", "S2-GENOTYPE-INTERACTION"),
            ("Association stratified according to GSTM1 genotype", "S2-GENOTYPE-INTERACTION"),
            ("The association differed by rs123 status", "S2-GENOTYPE-INTERACTION"),
            ("SNP modifies the tomato association", "S2-GENOTYPE-INTERACTION"),
            ("Gene by diet interaction and prostate cancer", "S2-GENOTYPE-INTERACTION"),
            ("G*E analysis of diet and prostate cancer", "S2-GENOTYPE-INTERACTION"),
        ):
            candidates = candidate(title)
            expected = screening.expected_contexts(candidates)
            cid = next(iter(expected))
            first = screening.validate_first(
                {"results": [{"context_id": cid, "decision": "FAIL", "reason": "Not relevant."}]},
                expected,
            )
            self.assertEqual(first[0]["decision"], "PASS")
            second = screening.validate_second(
                {
                    "results": [
                        {
                            "context_id": cid,
                            "eligibility": "INCLUDE",
                            "exclusion_code": None,
                            "reason": "Appears relevant.",
                            "extraction": None,
                            "jbi": None,
                        }
                    ]
                },
                expected,
            )
            self.assertEqual(second[0]["eligibility"], "EXCLUDE")
            self.assertEqual(second[0]["exclusion_code"], expected_code)
        for negative in (
            "MRI analysis of prostate tissue",
            "Instrumental-variable analysis of food prices and cancer incidence",
        ):
            self.assertIsNone(screening.protocol_exclusion(candidate(negative)["articles"][0]))

    def test_apply_guard_cannot_save_model_misclassified_genetic_evidence(self):
        final_item = {
            "context_id": "123|Tomato|Prostate cancer",
            "pmid": "123",
            "track": "chatgpt",
            "exposure": "Tomato",
            "cancer": "Prostate cancer",
            "full_text_status": "INCLUDE_META",
            "final_status": "INCLUDE_META",
            "reason": "The model marked this record eligible.",
            "extraction": {"exposure_subtype": "whole_food"},
        }
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "run"
            cache = Path(temporary) / "cache"
            monthly.save_json(
                output / "final_screening.json",
                {"canonical_track": "chatgpt", "results": [final_item]},
            )
            monthly.save_json(
                output / "candidates.json",
                candidate("Two-sample MR of tomato and prostate cancer"),
            )
            with patch.object(monthly, "CACHE_DIR", cache), patch.object(
                monthly, "_validate_current_chatgpt_lineage", return_value={}
            ):
                with self.assertRaisesRegex(
                    RuntimeError,
                    "rerun --stage finalize.*S2-MENDELIAN-RANDOMIZATION",
                ):
                    monthly.apply_to_saved_results(output)
            unchanged = json.loads((output / "final_screening.json").read_text())

        self.assertEqual(unchanged["results"][0], final_item)
        self.assertFalse(cache.exists())
        self.assertFalse((output / "protocol_guard_exclusions.json").exists())

    def test_misclassified_mr_is_excluded_consistently_from_every_final_artifact(self):
        cid = "123|Tomato|Prostate cancer"
        first_payload = {
            "results": [
                {
                    "context_id": cid,
                    "decision": "PASS",
                    "reason": "The report appears relevant to prostate cancer risk.",
                }
            ]
        }
        mistaken_include = {
            "results": [
                {
                    "context_id": cid,
                    "eligibility": "INCLUDE",
                    "exclusion_code": None,
                    "reason": "The model mistakenly considered the estimate eligible.",
                    "extraction": extraction(),
                    "jbi": jbi_answers(yes=6),
                }
            ]
        }
        configured, _, _ = runtimes(
            [first_payload, mistaken_include],
            [first_payload, mistaken_include],
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "run"
            reports = Path(temporary) / "reports"
            monthly.save_json(
                output / "candidates.json",
                candidate("Two-sample MR of tomato and prostate cancer"),
            )
            monthly.first_screen(output, runtimes=configured)
            monthly.second_screen(output, runtimes=configured)
            monthly.full_text_review(output, runtimes=configured)
            canonical = monthly.finalize_evidence(output, reports)

            for filename in (
                "chatgpt_final_screening.json",
                "deepseek_final_screening.json",
                "final_screening.json",
            ):
                packet = json.loads((output / filename).read_text())
                self.assertEqual(packet["results"][0]["final_status"], "EXCLUDE", filename)
                self.assertEqual(
                    packet["results"][0]["exclusion_code"],
                    "S2-MENDELIAN-RANDOMIZATION",
                    filename,
                )

            exclusions = json.loads((output / "exclusions.json").read_text())
            self.assertEqual(exclusions["records"][0]["pmid"], "123")
            self.assertEqual(
                exclusions["records"][0]["exclusion_code"],
                "S2-MENDELIAN-RANDOMIZATION",
            )
            discrepancy = json.loads((output / "discrepancies.json").read_text())
            self.assertEqual(
                discrepancy["track_final_status_counts"],
                {"chatgpt": {"EXCLUDE": 1}, "deepseek": {"EXCLUDE": 1}},
            )
            self.assertEqual(discrepancy["discrepancy_count"], 0)
            study_report = (reports / "newStudies.txt").read_text()
            exclusion_report = (reports / "newStudyExclusions.txt").read_text()
            discrepancy_report = (reports / "modelDiscrepancies.txt").read_text()

            self.assertEqual(canonical["results"][0]["screen_layer"], "deterministic_protocol")
            self.assertIn("Final status: EXCLUDE", study_report)
            self.assertIn("S2-MENDELIAN-RANDOMIZATION", exclusion_report)
            self.assertIn('ChatGPT final-status counts: {"EXCLUDE": 1}', discrepancy_report)
            self.assertIn('DeepSeek final-status counts: {"EXCLUDE": 1}', discrepancy_report)
            self.assertNotIn("Final status: INCLUDE_META", study_report)
            self.assertNotIn('"INCLUDE_META": 1', discrepancy_report)
            self.assertFalse((output / "applied_changes.json").exists())

    def test_mocked_dual_workflow_is_independent_and_chatgpt_is_canonical(self):
        cid = "123|Tomato|Prostate cancer"
        gpt_payloads = [
            {"results": [{"context_id": cid, "decision": "PASS", "reason": "The study is relevant."}]},
            {
                "results": [
                    {
                        "context_id": cid,
                        "eligibility": "INCLUDE",
                        "exclusion_code": None,
                        "reason": "The cohort evaluates incident prostate cancer.",
                        "extraction": extraction(),
                        "jbi": jbi_answers(yes=6),
                    }
                ]
            },
        ]
        deepseek_payloads = [
            {"results": [{"context_id": cid, "decision": "PASS", "reason": "The study is relevant."}]},
            {
                "results": [
                    {
                        "context_id": cid,
                        "eligibility": "EXCLUDE",
                        "exclusion_code": "S2-EXPOSURE-MISMATCH",
                        "reason": "The requested exposure is incidental.",
                        "extraction": None,
                        "jbi": None,
                    }
                ]
            },
        ]
        configured, gpt_api, deepseek_api = runtimes(gpt_payloads, deepseek_payloads)
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "run"
            reports = Path(temporary) / "reports"
            monthly.save_json(output / "candidates.json", candidate())
            monthly.first_screen(output, runtimes=configured)
            monthly.second_screen(output, runtimes=configured)
            monthly.full_text_review(output, runtimes=configured)
            canonical = monthly.finalize_evidence(output, reports)

            self.assertEqual(canonical["canonical_track"], "chatgpt")
            self.assertEqual(canonical["results"][0]["final_status"], "INCLUDE_META")
            deep_final = json.loads((output / "deepseek_final_screening.json").read_text())
            self.assertEqual(deep_final["results"][0]["final_status"], "EXCLUDE")
            discrepancy = json.loads((output / "discrepancies.json").read_text())
            self.assertEqual(discrepancy["discrepancy_count"], 1)
            self.assertTrue((reports / "modelDiscrepancies.txt").is_file())
            self.assertEqual(len(gpt_api.calls), 2)
            self.assertEqual(len(deepseek_api.calls), 2)

    def test_finalize_fails_closed_on_packet_lineage_or_header_tampering(self):
        candidates = {
            "schema_version": 1,
            "publication_date_start": "2026-07-01",
            "publication_date_end": "2026-07-31",
            "articles": [],
        }
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "run"
            reports = Path(temporary) / "reports"
            monthly.save_json(output / "candidates.json", candidates)
            monthly.first_screen(output)
            monthly.second_screen(output)
            monthly.full_text_review(output)
            originals = {
                stage: json.loads((output / f"chatgpt_{stage}.json").read_text())
                for stage in ("first_screen", "second_screen", "full_text_review")
            }
            cases = (
                ("first_screen", lambda packet: packet.update(track="deepseek"), "integrity seal"),
                ("first_screen", lambda packet: packet.update(model="substituted-model"), "integrity seal"),
                ("first_screen", lambda packet: packet.update(protocol_version=0), "integrity seal"),
                ("first_screen", lambda packet: packet.update(input_digest="0" * 64), "integrity seal"),
                (
                    "second_screen",
                    lambda packet: packet.update(source_first_input_digest="0" * 64),
                    "integrity seal",
                ),
                (
                    "second_screen",
                    lambda packet: packet.update(
                        results=[
                            {
                                "context_id": "unexpected",
                                "eligibility": "EXCLUDE",
                            }
                        ]
                    ),
                    "integrity seal",
                ),
                (
                    "full_text_review",
                    lambda packet: packet.update(source_second_model="substituted-model"),
                    "integrity seal",
                ),
                (
                    "full_text_review",
                    lambda packet: packet.update(model="gpt-5.6-sol"),
                    "integrity seal",
                ),
                (
                    "full_text_review",
                    lambda packet: packet.update(input_digest="0" * 64),
                    "integrity seal",
                ),
            )
            for stage, mutate, error in cases:
                with self.subTest(stage=stage, error=error):
                    changed = copy.deepcopy(originals[stage])
                    mutate(changed)
                    monthly.save_json(output / f"chatgpt_{stage}.json", changed)
                    with self.assertRaisesRegex(screening.ScreeningValidationError, error):
                        monthly.finalize_evidence(output, reports)
                    monthly.save_json(
                        output / f"chatgpt_{stage}.json",
                        originals[stage],
                    )

            final = monthly.finalize_evidence(output, reports)

        self.assertEqual(final["results"], [])
        self.assertEqual(
            set(final["screening_input_digests"]),
            {"first", "second", "full_text"},
        )

    def test_actual_packet_models_are_propagated_to_final_and_cache(self):
        cid = "123|Tomato|Prostate cancer"
        first_payload = {
            "results": [
                {"context_id": cid, "decision": "PASS", "reason": "The study is relevant."}
            ]
        }
        second_payload = {
            "results": [
                {
                    "context_id": cid,
                    "eligibility": "INCLUDE",
                    "exclusion_code": None,
                    "reason": "The cohort evaluates incident prostate cancer.",
                    "extraction": extraction(),
                    "jbi": jbi_answers(yes=6),
                }
            ]
        }
        model_names = {
            "CHATGPT_FIRST_SCREEN_MODEL": screening.CHATGPT_FIRST_MODEL,
            "CHATGPT_SECOND_SCREEN_MODEL": screening.CHATGPT_SECOND_MODEL,
            "CHATGPT_FULL_TEXT_MODEL": screening.CHATGPT_FULL_TEXT_MODEL,
            "DEEPSEEK_FIRST_SCREEN_MODEL": "deepseek-first-deployment",
            "DEEPSEEK_SECOND_SCREEN_MODEL": "deepseek-second-deployment",
            "DEEPSEEK_FULL_TEXT_MODEL": "deepseek-full-deployment",
        }
        gpt_api = FakeResponses([first_payload, second_payload])
        deepseek_api = FakeCompletions([first_payload, second_payload])
        configured = {
            "chatgpt": screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=gpt_api),
                model_names["CHATGPT_FIRST_SCREEN_MODEL"],
                model_names["CHATGPT_SECOND_SCREEN_MODEL"],
                model_names["CHATGPT_FULL_TEXT_MODEL"],
                "responses",
            ),
            "deepseek": screening.TrackRuntime(
                "deepseek",
                SimpleNamespace(chat=SimpleNamespace(completions=deepseek_api)),
                model_names["DEEPSEEK_FIRST_SCREEN_MODEL"],
                model_names["DEEPSEEK_SECOND_SCREEN_MODEL"],
                model_names["DEEPSEEK_FULL_TEXT_MODEL"],
                "chat_completions",
            ),
        }

        def fake_meta(frame, *_args, **_kwargs):
            return {
                "success": True,
                "studies": frame.to_dict("records"),
                "summary_html": "summary",
                "headline": "headline",
                "screening_stats": {},
                "plot_url": None,
                "funnel_plot_url": None,
                "baujat_plot_url": None,
            }

        with tempfile.TemporaryDirectory() as temporary, patch.dict(
            "os.environ", model_names, clear=False
        ):
            output = Path(temporary) / "run"
            reports = Path(temporary) / "reports"
            cache_dir = Path(temporary) / "cache"
            monthly.save_json(output / "candidates.json", candidate())
            monthly.first_screen(output, runtimes=configured)
            monthly.second_screen(output, runtimes=configured)
            monthly.full_text_review(output, runtimes=configured)
            canonical = monthly.finalize_evidence(output, reports)
            with patch.object(monthly, "CACHE_DIR", cache_dir), patch.object(
                monthly.meta_analysis,
                "perform_meta_analysis",
                side_effect=fake_meta,
            ):
                monthly.apply_to_saved_results(output)
            saved_cache = json.loads(
                (
                    cache_dir
                    / "tomato"
                    / "prostate_cancer_incidence_true_all.json"
                ).read_text()
            )

        expected_chatgpt_models = {
            "first": model_names["CHATGPT_FIRST_SCREEN_MODEL"],
            "second": model_names["CHATGPT_SECOND_SCREEN_MODEL"],
            "full_text": model_names["CHATGPT_FULL_TEXT_MODEL"],
        }
        self.assertEqual(canonical["screening_models"], expected_chatgpt_models)
        self.assertEqual(saved_cache["screening_models"], expected_chatgpt_models)
        self.assertEqual(
            saved_cache["screening_input_digests"],
            canonical["screening_input_digests"],
        )
        self.assertEqual(
            saved_cache["screening_protocol_version"],
            screening.SCREENING_PROTOCOL_VERSION,
        )

    def test_discrepancy_audit_covers_direction_jbi_and_evidence(self):
        gpt_extraction = screening._normalise_extraction(extraction())
        deep_extraction = json.loads(json.dumps(gpt_extraction))
        deep_extraction["comparison_type"] = "Per serving"
        deep_extraction["needs_inversion"] = True
        deep_extraction["p_value"] = 0.01
        deep_extraction["design"] = "Nested case-control"
        deep_extraction["country"] = "China"
        deep_extraction["evidence"]["comparison"]["excerpt"] = "Per serving tomato intake."
        gpt_jbi = screening._strict_jbi(jbi_answers(yes=6))
        deep_jbi = json.loads(json.dumps(gpt_jbi))
        deep_jbi["answers"]["q1"] = "No"
        common = {
            "context_id": "123|Tomato|Prostate cancer",
            "pmid": "123",
            "exposure": "Tomato",
            "cancer": "Prostate cancer",
            "final_status": "INCLUDE_META",
            "full_text_status": "INCLUDE_META",
            "reason": "Eligible evidence.",
        }
        compared = screening.compare_tracks(
            {"results": [{**common, "extraction": gpt_extraction, "jbi": gpt_jbi}]},
            {"results": [{**common, "extraction": deep_extraction, "jbi": deep_jbi}]},
        )

        self.assertEqual(compared["discrepancy_count"], 1)
        fields = set(compared["records"][0]["different_fields"])
        self.assertTrue(
            {
                "comparison_type",
                "needs_inversion",
                "p_value",
                "design",
                "country",
                "jbi_answers",
                "extraction_evidence",
            }.issubset(fields)
        )

    def test_changed_abstract_invalidates_resumable_first_screen(self):
        cid = "123|Tomato|Prostate cancer"
        payloads = [
            {"results": [{"context_id": cid, "decision": "PASS", "reason": "Relevant."}]},
            {"results": [{"context_id": cid, "decision": "FAIL", "reason": "No longer relevant."}]},
        ]
        fake_api = FakeResponses(payloads)
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=fake_api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        first_candidates = candidate()
        changed_candidates = candidate()
        changed_candidates["articles"][0]["abstract"] += " Updated source metadata."
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            screening.run_first_track(output, first_candidates, runtime)
            rerun = screening.run_first_track(output, changed_candidates, runtime)

        self.assertEqual(len(fake_api.calls), 2)
        self.assertEqual(rerun["results"][0]["decision"], "FAIL")
        self.assertIn("input_digest", rerun)

    def test_first_screen_defers_gateway_error_continues_then_revisits(self):
        candidates = candidate_with_pmids("123", "124", "125")
        actions = [
            OSError("Connection error"),
            first_payload("124"),
            first_payload("125"),
            first_payload("123"),
        ]
        fake_api = FakeResponses(actions)
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=fake_api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )

        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening.time, "sleep", return_value=None
        ):
            output = Path(temporary)
            packet = screening.run_first_track(
                output, candidates, runtime, batch_size=1
            )
            ledger = json.loads(
                (output / "screening_problem_ledger.json").read_text(encoding="utf-8")
            )
            progress_exists = (output / "chatgpt_first_screen_progress.json").exists()

        call_contexts = [
            next(
                context_id
                for context_id in (
                    "123|Tomato|Prostate cancer",
                    "124|Tomato|Prostate cancer",
                    "125|Tomato|Prostate cancer",
                )
                if context_id in call["input"]
            )
            for call in fake_api.calls
        ]
        self.assertEqual(call_contexts, [
            "123|Tomato|Prostate cancer",
            "124|Tomato|Prostate cancer",
            "125|Tomato|Prostate cancer",
            "123|Tomato|Prostate cancer",
        ])
        self.assertEqual(len(packet["results"]), 3)
        self.assertEqual(ledger["pending_count"], 0)
        self.assertEqual([item["event"] for item in ledger["events"]], [
            "deferred",
            "resolved",
        ])
        self.assertEqual(ledger["events"][0]["problem_type"], "gateway")
        self.assertEqual(ledger["events"][0]["pmids"], ["123"])
        self.assertEqual(ledger["events"][0]["exposures"], ["Tomato"])
        self.assertEqual(
            ledger["events"][0]["disease_scopes"], ["Prostate cancer"]
        )
        self.assertFalse(progress_exists)

    def test_strict_validation_problem_is_audited_and_revisited(self):
        candidates = candidate_with_pmids("123", "124", "125")
        fake_api = FakeResponses(
            [
                {"results": []},
                {"results": []},
                first_payload("124"),
                first_payload("125"),
                first_payload("123"),
            ]
        )
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=fake_api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            packet = screening.run_first_track(
                output, candidates, runtime, batch_size=1
            )
            ledger = json.loads(
                (output / "screening_problem_ledger.json").read_text(
                    encoding="utf-8"
                )
            )

        self.assertEqual(len(packet["results"]), 3)
        self.assertEqual(ledger["pending_count"], 0)
        self.assertEqual(
            [item["event"] for item in ledger["events"]],
            ["deferred", "resolved"],
        )
        deferred = ledger["events"][0]
        self.assertEqual(deferred["problem_type"], "strict_validation")
        self.assertEqual(deferred["pmids"], ["123"])
        self.assertEqual(deferred["exposures"], ["Tomato"])
        self.assertEqual(deferred["disease_scopes"], ["Prostate cancer"])
        self.assertEqual(
            deferred["contexts"],
            [
                {
                    "context_id": "123|Tomato|Prostate cancer",
                    "pmid": "123",
                    "exposure": "Tomato",
                    "disease_scope": "Prostate cancer",
                }
            ],
        )

    def test_unresolved_gateway_batches_are_marked_after_full_stage_sweep(self):
        candidates = candidate_with_pmids("123", "124")
        fake_api = FakeResponses([OSError("Connection error")] * 4)
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=fake_api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )

        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening.time, "sleep", return_value=None
        ):
            output = Path(temporary)
            with self.assertRaisesRegex(
                screening.UnresolvedScreeningProblems,
                "2 unresolved deferred screening work unit",
            ):
                screening.run_first_track(output, candidates, runtime, batch_size=1)
            checkpoint = json.loads(
                (output / "chatgpt_first_screen_progress.json").read_text(encoding="utf-8")
            )
            ledger = json.loads(
                (output / "screening_problem_ledger.json").read_text(encoding="utf-8")
            )

        self.assertEqual(len(fake_api.calls), 4)
        self.assertEqual(checkpoint["results_by_context"], {})
        self.assertEqual(len(checkpoint["deferred_screening_problems"]), 2)
        self.assertEqual(ledger["pending_count"], 2)
        self.assertEqual(
            [item["event"] for item in ledger["events"]],
            ["deferred", "deferred", "deferred", "deferred"],
        )

    def test_second_screen_uses_the_same_defer_then_revisit_contract(self):
        candidates = candidate_with_pmids("123", "124", "125")
        first_packet = completed_first_packet(candidates)
        fake_api = FakeResponses(
            [
                OSError("Connection error"),
                second_exclude_payload("124"),
                second_exclude_payload("125"),
                second_exclude_payload("123"),
            ]
        )
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=fake_api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )

        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening.time, "sleep", return_value=None
        ):
            output = Path(temporary)
            packet = screening.run_second_track(
                output, candidates, first_packet, runtime, batch_size=1
            )
            ledger = json.loads(
                (output / "screening_problem_ledger.json").read_text(encoding="utf-8")
            )

        self.assertEqual(len(packet["results"]), 3)
        self.assertEqual(packet["exclude"], 3)
        self.assertEqual(len(fake_api.calls), 4)
        self.assertEqual(ledger["pending_count"], 0)
        self.assertEqual(
            [item["event"] for item in ledger["events"]],
            ["deferred", "resolved"],
        )

    def test_smaller_resume_batches_resolve_older_grouped_problem_records(self):
        candidates = candidate_with_pmids("123", "124")
        first_packet = completed_first_packet(candidates)
        failing_runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(
                # Each grouped failure bisects to a singleton, which receives
                # one feedback-bearing correction before the unit is deferred.
                responses=FakeResponses([{"results": []} for _ in range(6)])
            ),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with self.assertRaises(screening.UnresolvedScreeningProblems):
                screening.run_second_track(
                    output, candidates, first_packet, failing_runtime, batch_size=2
                )

            recovery_runtime = screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(
                    responses=FakeResponses(
                        [second_exclude_payload("123"), second_exclude_payload("124")]
                    )
                ),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )
            packet = screening.run_second_track(
                output, candidates, first_packet, recovery_runtime, batch_size=1
            )
            ledger = json.loads(
                (output / "screening_problem_ledger.json").read_text(
                    encoding="utf-8"
                )
            )

        self.assertEqual(len(packet["results"]), 2)
        self.assertEqual(ledger["pending_count"], 0)
        self.assertEqual(
            [item["event"] for item in ledger["events"]],
            ["deferred", "deferred", "resolved"],
        )

    def test_first_screen_concurrency_configuration_is_bounded_and_validated(self):
        with patch.dict(screening.os.environ, {}, clear=True):
            self.assertEqual(
                screening._first_screen_concurrency(),
                screening.DEFAULT_FIRST_SCREEN_CONCURRENCY,
            )
        for raw, expected in (
            ("1", 1),
            ("2", 2),
            ("3", 3),
            ("4", 4),
            ("5", 5),
            ("6", 6),
            ("7", 7),
            ("8", 8),
            (" 2 ", 2),
        ):
            with self.subTest(raw=raw), patch.dict(
                screening.os.environ,
                {"FIRST_SCREEN_CONCURRENCY": raw},
                clear=False,
            ):
                self.assertEqual(screening._first_screen_concurrency(), expected)
        for raw in ("", "0", "-1", "9", "2.0", "many"):
            with self.subTest(raw=raw), patch.dict(
                screening.os.environ,
                {"FIRST_SCREEN_CONCURRENCY": raw},
                clear=False,
            ), self.assertRaisesRegex(ValueError, "between 1 and 8"):
                screening._first_screen_concurrency()
        with self.assertRaisesRegex(ValueError, "between 1 and 8"):
            screening._first_screen_concurrency(True)

    def test_concurrent_first_screen_preserves_exact_batch20_prompts_and_serializes_writes(self):
        candidates = candidate_with_pmids(
            *(str(value) for value in range(1000, 1040))
        )

        def runtime_for(api):
            return screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )

        sequential_api = PromptAwareConcurrentResponses()
        concurrent_api = PromptAwareConcurrentResponses(barrier_parties=2)
        original_save = screening.save_json
        write_guard = threading.Lock()
        active_writes = 0
        max_active_writes = 0

        def observed_save(path, data):
            nonlocal active_writes, max_active_writes
            with write_guard:
                active_writes += 1
                max_active_writes = max(max_active_writes, active_writes)
            try:
                time.sleep(0.002)
                return original_save(path, data)
            finally:
                with write_guard:
                    active_writes -= 1

        with tempfile.TemporaryDirectory() as first_temporary, tempfile.TemporaryDirectory() as second_temporary:
            with (
                patch.object(
                    screening,
                    "utc_now",
                    return_value="2026-09-03T00:00:00-04:00",
                ),
                patch.object(screening, "_update_cost_report"),
            ):
                sequential = screening.run_first_track(
                    Path(first_temporary),
                    candidates,
                    runtime_for(sequential_api),
                    batch_size=20,
                    concurrency=1,
                )
            with (
                patch.object(screening, "save_json", side_effect=observed_save),
                patch.object(
                    screening,
                    "utc_now",
                    return_value="2026-09-03T00:00:00-04:00",
                ),
                patch.object(screening, "_update_cost_report"),
            ):
                concurrent = screening.run_first_track(
                    Path(second_temporary),
                    candidates,
                    runtime_for(concurrent_api),
                    batch_size=20,
                    concurrency=2,
                )
            temporary_files = list(Path(second_temporary).rglob("*.tmp"))

        self.assertEqual(concurrent_api.max_active, 2)
        self.assertEqual(len(concurrent_api.calls), 2)
        self.assertEqual(
            sorted(len(values) for values in concurrent_api.contexts_by_call),
            [20, 20],
        )
        sequential_prompts = {
            tuple(contexts): call["input"]
            for contexts, call in zip(
                sequential_api.contexts_by_call,
                sequential_api.calls,
            )
        }
        concurrent_prompts = {
            tuple(contexts): call["input"]
            for contexts, call in zip(
                concurrent_api.contexts_by_call,
                concurrent_api.calls,
            )
        }
        self.assertEqual(concurrent_prompts, sequential_prompts)
        self.assertEqual(concurrent, sequential)
        self.assertEqual(concurrent["usage"]["calls"], 2)
        self.assertEqual(concurrent["usage"]["input_tokens"], 20)
        self.assertEqual(concurrent["usage"]["output_tokens"], 10)
        self.assertEqual(max_active_writes, 1)
        self.assertEqual(temporary_files, [])

    def test_w4_reverse_completion_keeps_ordered_commits_exact_accounting_and_one_temp_writer(self):
        candidates = candidate_with_pmids(
            *(str(value) for value in range(2000, 2080))
        )
        for article in candidates["articles"]:
            article["candidate_contexts"][0]["exposure"] = (
                f"Exposure {article['pmid']}"
            )
        first_context_ids = [
            f"{pmid}|Exposure {pmid}|Prostate cancer"
            for pmid in ("2000", "2020", "2040", "2060")
        ]
        delays = {
            first_context_ids[0]: 0.06,
            first_context_ids[1]: 0.04,
            first_context_ids[2]: 0.02,
            first_context_ids[3]: 0.0,
        }
        sequential_api = PromptAwareConcurrentResponses()
        concurrent_api = PromptAwareConcurrentResponses(
            barrier_parties=4,
            completion_delays=delays,
        )

        def runtime_for(api):
            return screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )

        original_save = screening.save_json
        original_writer = screening._write_screening_result_shard
        write_guard = threading.Lock()
        active_writes = 0
        max_active_writes = 0
        shard_commit_order = []

        def observed_save(path, data):
            nonlocal active_writes, max_active_writes
            with write_guard:
                active_writes += 1
                max_active_writes = max(max_active_writes, active_writes)
            try:
                time.sleep(0.01)
                return original_save(path, data)
            finally:
                with write_guard:
                    active_writes -= 1

        def observed_shard_writer(*args, **kwargs):
            shard_commit_order.append(kwargs["results"][0]["context_id"])
            return original_writer(*args, **kwargs)

        fixed_time = "2026-09-03T00:00:00-04:00"
        with tempfile.TemporaryDirectory() as serial_temporary, tempfile.TemporaryDirectory() as concurrent_temporary:
            with (
                patch.object(screening, "utc_now", return_value=fixed_time),
                patch.object(screening, "_update_cost_report"),
            ):
                serial_packet = screening.run_first_track(
                    Path(serial_temporary),
                    candidates,
                    runtime_for(sequential_api),
                    batch_size=20,
                    concurrency=1,
                )
            with (
                patch.object(screening, "save_json", side_effect=observed_save),
                patch.object(
                    screening,
                    "_write_screening_result_shard",
                    side_effect=observed_shard_writer,
                ),
                patch.object(screening, "utc_now", return_value=fixed_time),
                patch.object(screening, "_update_cost_report"),
            ):
                concurrent_packet = screening.run_first_track(
                    Path(concurrent_temporary),
                    candidates,
                    runtime_for(concurrent_api),
                    batch_size=20,
                    concurrency=4,
                )
            temporary_files = list(Path(concurrent_temporary).rglob("*.tmp"))

        self.assertEqual(concurrent_api.max_active, 4)
        self.assertEqual(
            [values[0] for values in concurrent_api.completed_contexts_by_call],
            list(reversed(first_context_ids)),
        )
        self.assertEqual(shard_commit_order, first_context_ids)
        self.assertTrue(
            all(len(contexts) == 20 for contexts in concurrent_api.contexts_by_call)
        )
        serial_prompts = {
            tuple(contexts): call["input"]
            for contexts, call in zip(
                sequential_api.contexts_by_call,
                sequential_api.calls,
            )
        }
        concurrent_prompts = {
            tuple(contexts): call["input"]
            for contexts, call in zip(
                concurrent_api.contexts_by_call,
                concurrent_api.calls,
            )
        }
        self.assertEqual(concurrent_prompts, serial_prompts)
        self.assertEqual(concurrent_packet, serial_packet)
        self.assertEqual(
            json.dumps(concurrent_packet, ensure_ascii=False, indent=2),
            json.dumps(serial_packet, ensure_ascii=False, indent=2),
        )
        self.assertEqual(concurrent_packet["usage"]["calls"], 4)
        self.assertEqual(concurrent_packet["usage"]["input_tokens"], 40)
        self.assertEqual(concurrent_packet["usage"]["output_tokens"], 20)
        self.assertEqual(max_active_writes, 1)
        self.assertEqual(temporary_files, [])

    def test_w8_reverse_completion_preserves_prompt_bytes_accounting_and_temp_safety(self):
        candidates = candidate_with_pmids(
            *(str(value) for value in range(8000, 8160))
        )
        for article in candidates["articles"]:
            article["candidate_contexts"][0]["exposure"] = (
                f"Exposure {article['pmid']}"
            )
        first_context_ids = [
            f"{pmid}|Exposure {pmid}|Prostate cancer"
            for pmid in ("8000", "8020", "8040", "8060", "8080", "8100", "8120", "8140")
        ]
        delays = {
            context_id: (len(first_context_ids) - index - 1) * 0.025
            for index, context_id in enumerate(first_context_ids)
        }
        sequential_api = PromptAwareConcurrentResponses()
        concurrent_api = PromptAwareConcurrentResponses(
            barrier_parties=8,
            completion_delays=delays,
        )

        def runtime_for(api):
            return screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )

        original_save = screening.save_json
        original_writer = screening._write_screening_result_shard
        write_guard = threading.Lock()
        active_writes = 0
        max_active_writes = 0
        shard_commit_order = []

        def observed_save(path, data):
            nonlocal active_writes, max_active_writes
            with write_guard:
                active_writes += 1
                max_active_writes = max(max_active_writes, active_writes)
            try:
                time.sleep(0.005)
                return original_save(path, data)
            finally:
                with write_guard:
                    active_writes -= 1

        def observed_shard_writer(*args, **kwargs):
            shard_commit_order.append(kwargs["results"][0]["context_id"])
            return original_writer(*args, **kwargs)

        fixed_time = "2026-09-03T00:00:00-04:00"
        with tempfile.TemporaryDirectory() as serial_temporary, tempfile.TemporaryDirectory() as concurrent_temporary:
            with (
                patch.object(screening, "utc_now", return_value=fixed_time),
                patch.object(screening, "_update_cost_report"),
            ):
                serial_packet = screening.run_first_track(
                    Path(serial_temporary),
                    candidates,
                    runtime_for(sequential_api),
                    batch_size=20,
                    concurrency=1,
                )
            with (
                patch.object(screening, "save_json", side_effect=observed_save),
                patch.object(
                    screening,
                    "_write_screening_result_shard",
                    side_effect=observed_shard_writer,
                ),
                patch.object(screening, "utc_now", return_value=fixed_time),
                patch.object(screening, "_update_cost_report"),
            ):
                concurrent_packet = screening.run_first_track(
                    Path(concurrent_temporary),
                    candidates,
                    runtime_for(concurrent_api),
                    batch_size=20,
                    concurrency=8,
                )
            temporary_files = list(Path(concurrent_temporary).rglob("*.tmp"))

        self.assertEqual(concurrent_api.max_active, 8)
        self.assertEqual(
            [values[0] for values in concurrent_api.completed_contexts_by_call],
            list(reversed(first_context_ids)),
        )
        self.assertEqual(shard_commit_order, first_context_ids)
        self.assertTrue(
            all(len(contexts) == 20 for contexts in concurrent_api.contexts_by_call)
        )
        serial_prompts = {
            tuple(contexts): call["input"].encode("utf-8")
            for contexts, call in zip(
                sequential_api.contexts_by_call,
                sequential_api.calls,
            )
        }
        concurrent_prompts = {
            tuple(contexts): call["input"].encode("utf-8")
            for contexts, call in zip(
                concurrent_api.contexts_by_call,
                concurrent_api.calls,
            )
        }
        self.assertEqual(concurrent_prompts, serial_prompts)
        self.assertEqual(concurrent_packet, serial_packet)
        self.assertEqual(
            json.dumps(concurrent_packet, ensure_ascii=False, indent=2).encode(),
            json.dumps(serial_packet, ensure_ascii=False, indent=2).encode(),
        )
        self.assertEqual(concurrent_packet["usage"]["calls"], 8)
        self.assertEqual(concurrent_packet["usage"]["input_tokens"], 80)
        self.assertEqual(concurrent_packet["usage"]["output_tokens"], 40)
        self.assertEqual(max_active_writes, 1)
        self.assertEqual(temporary_files, [])

    def test_w4_validation_repair_counts_each_response_once(self):
        candidates = candidate_with_pmids("4000", "4001", "4002", "4003")
        for article in candidates["articles"]:
            article["candidate_contexts"][0]["exposure"] = (
                f"Exposure {article['pmid']}"
            )
        repaired_context = "4000|Exposure 4000|Prostate cancer"
        api = PromptAwareConcurrentResponses(
            barrier_parties=4,
            invalid_first_contexts={repaired_context},
        )
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )

        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening, "_update_cost_report"
        ):
            packet = screening.run_first_track(
                Path(temporary),
                candidates,
                runtime,
                batch_size=1,
                concurrency=4,
            )

        self.assertEqual(api.max_active, 4)
        self.assertEqual(len(api.calls), 5)
        self.assertEqual(api.attempts_by_first_context[repaired_context], 2)
        self.assertTrue(
            all(
                api.attempts_by_first_context[
                    f"{pmid}|Exposure {pmid}|Prostate cancer"
                ]
                == 1
                for pmid in ("4001", "4002", "4003")
            )
        )
        self.assertEqual(packet["usage"]["calls"], 5)
        self.assertEqual(packet["usage"]["input_tokens"], 50)
        self.assertEqual(packet["usage"]["output_tokens"], 25)
        self.assertEqual(
            packet["usage"]["by_exposure"]["Exposure 4000"]["calls"],
            2,
        )
        for pmid in ("4001", "4002", "4003"):
            self.assertEqual(
                packet["usage"]["by_exposure"][f"Exposure {pmid}"]["calls"],
                1,
            )
        self.assertEqual(
            list(packet["usage"]["by_exposure"]),
            sorted(packet["usage"]["by_exposure"], key=str.casefold),
        )
        self.assertEqual(len(packet["results"]), 4)

    def test_concurrent_interruption_drains_started_result_and_resume_does_not_recall_it(self):
        candidates = candidate_with_pmids("123", "124", "125")
        interrupted_api = PromptAwareConcurrentResponses(barrier_parties=2)
        interrupted_runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=interrupted_api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        original_writer = screening._write_screening_result_shard
        writer_calls = 0

        def write_then_interrupt(*args, **kwargs):
            nonlocal writer_calls
            writer_calls += 1
            durable = original_writer(*args, **kwargs)
            if writer_calls == 1:
                raise KeyboardInterrupt("interrupt after first concurrent shard seal")
            return durable

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(
                    screening,
                    "_write_screening_result_shard",
                    side_effect=write_then_interrupt,
                ),
                patch.object(screening, "_update_cost_report"),
                self.assertRaisesRegex(KeyboardInterrupt, "concurrent shard seal"),
            ):
                screening.run_first_track(
                    output,
                    candidates,
                    interrupted_runtime,
                    batch_size=1,
                    concurrency=2,
                )

            state = json.loads(
                (output / "chatgpt_first_screen_progress.json").read_text(
                    encoding="utf-8"
                )
            )
            shards = list(
                screening._screening_progress_root(
                    output, "chatgpt", "first"
                ).rglob("shard_*.json")
            )
            self.assertEqual(interrupted_api.max_active, 2)
            self.assertEqual(len(interrupted_api.calls), 2)
            self.assertEqual(state["usage"]["calls"], 2)
            self.assertEqual(state["completed_contexts"], 2)
            self.assertEqual(len(shards), 2)

            resumed_api = PromptAwareConcurrentResponses()
            resumed_runtime = screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=resumed_api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_first_track(
                    output,
                    candidates,
                    resumed_runtime,
                    batch_size=1,
                    concurrency=2,
                )

        self.assertEqual(
            resumed_api.contexts_by_call,
            [["125|Tomato|Prostate cancer"]],
        )
        self.assertEqual(packet["usage"]["calls"], 3)
        self.assertEqual(len(packet["results"]), 3)

    def test_w4_multiple_fatals_are_isolated_and_all_started_results_resume_without_recall(self):
        candidates = candidate_with_pmids("3000", "3001", "3002", "3003", "3004")
        interrupted_api = PromptAwareConcurrentResponses(barrier_parties=4)
        interrupted_runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=interrupted_api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        original_writer = screening._write_screening_result_shard
        writer_attempts = Counter()
        fatal_contexts = {
            "3000|Tomato|Prostate cancer": KeyboardInterrupt(
                "primary W4 coordinator interruption"
            ),
            "3001|Tomato|Prostate cancer": RuntimeError(
                "secondary W4 commit failure"
            ),
            "3002|Tomato|Prostate cancer": RuntimeError(
                "third W4 commit failure"
            ),
        }

        def write_then_fail_once(*args, **kwargs):
            context_id = kwargs["results"][0]["context_id"]
            writer_attempts[context_id] += 1
            durable = original_writer(*args, **kwargs)
            if writer_attempts[context_id] == 1 and context_id in fatal_contexts:
                raise fatal_contexts[context_id]
            return durable

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(
                    screening,
                    "_write_screening_result_shard",
                    side_effect=write_then_fail_once,
                ),
                patch.object(screening, "_update_cost_report"),
                self.assertRaisesRegex(
                    KeyboardInterrupt,
                    "primary W4 coordinator interruption",
                ),
            ):
                screening.run_first_track(
                    output,
                    candidates,
                    interrupted_runtime,
                    batch_size=1,
                    concurrency=4,
                )

            state = json.loads(
                (output / "chatgpt_first_screen_progress.json").read_text(
                    encoding="utf-8"
                )
            )
            shards = list(
                screening._screening_progress_root(
                    output, "chatgpt", "first"
                ).rglob("shard_*.json")
            )
            self.assertEqual(interrupted_api.max_active, 4)
            self.assertEqual(len(interrupted_api.calls), 4)
            self.assertEqual(state["usage"]["calls"], 4)
            self.assertEqual(state["completed_contexts"], 4)
            self.assertEqual(len(shards), 4)
            for context_id in fatal_contexts:
                self.assertEqual(writer_attempts[context_id], 2)
            self.assertEqual(
                writer_attempts["3003|Tomato|Prostate cancer"],
                1,
            )

            resumed_api = PromptAwareConcurrentResponses()
            resumed_runtime = screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=resumed_api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_first_track(
                    output,
                    candidates,
                    resumed_runtime,
                    batch_size=1,
                    concurrency=4,
                )

        self.assertEqual(
            resumed_api.contexts_by_call,
            [["3004|Tomato|Prostate cancer"]],
        )
        self.assertEqual(packet["usage"]["calls"], 5)
        self.assertEqual(packet["usage"]["input_tokens"], 50)
        self.assertEqual(len(packet["results"]), 5)

    def test_w8_multiple_fatals_drain_all_started_and_resume_only_untouched_work(self):
        pmids = tuple(str(value) for value in range(8200, 8209))
        candidates = candidate_with_pmids(*pmids)
        interrupted_api = PromptAwareConcurrentResponses(barrier_parties=8)
        interrupted_runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=interrupted_api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        original_writer = screening._write_screening_result_shard
        writer_attempts = Counter()
        started_contexts = [
            f"{pmid}|Tomato|Prostate cancer" for pmid in pmids[:8]
        ]
        fatal_contexts = {
            started_contexts[0]: KeyboardInterrupt(
                "primary W8 coordinator interruption"
            ),
            started_contexts[1]: RuntimeError("secondary W8 commit failure 1"),
            started_contexts[2]: ValueError("secondary W8 commit failure 2"),
            started_contexts[3]: SystemExit("secondary W8 commit failure 3"),
            started_contexts[4]: RuntimeError("secondary W8 commit failure 4"),
            started_contexts[5]: ValueError("secondary W8 commit failure 5"),
            started_contexts[6]: SystemExit("secondary W8 commit failure 6"),
            started_contexts[7]: RuntimeError("secondary W8 commit failure 7"),
        }

        def write_then_fail_once(*args, **kwargs):
            context_id = kwargs["results"][0]["context_id"]
            writer_attempts[context_id] += 1
            durable = original_writer(*args, **kwargs)
            if writer_attempts[context_id] == 1:
                raise fatal_contexts[context_id]
            return durable

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(
                    screening,
                    "_write_screening_result_shard",
                    side_effect=write_then_fail_once,
                ),
                patch.object(screening, "_update_cost_report"),
                self.assertRaisesRegex(
                    KeyboardInterrupt,
                    "primary W8 coordinator interruption",
                ),
            ):
                screening.run_first_track(
                    output,
                    candidates,
                    interrupted_runtime,
                    batch_size=1,
                    concurrency=8,
                )

            state = json.loads(
                (output / "chatgpt_first_screen_progress.json").read_text(
                    encoding="utf-8"
                )
            )
            shards = list(
                screening._screening_progress_root(
                    output, "chatgpt", "first"
                ).rglob("shard_*.json")
            )
            self.assertEqual(interrupted_api.max_active, 8)
            self.assertEqual(len(interrupted_api.calls), 8)
            self.assertEqual(state["usage"]["calls"], 8)
            self.assertEqual(state["completed_contexts"], 8)
            self.assertEqual(len(shards), 8)
            self.assertEqual(set(writer_attempts), set(started_contexts))
            self.assertTrue(
                all(writer_attempts[context_id] == 2 for context_id in started_contexts)
            )
            self.assertEqual(list(output.rglob("*.tmp")), [])

            resumed_api = PromptAwareConcurrentResponses()
            resumed_runtime = screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=resumed_api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_first_track(
                    output,
                    candidates,
                    resumed_runtime,
                    batch_size=1,
                    concurrency=8,
                )

        self.assertEqual(
            resumed_api.contexts_by_call,
            [[f"{pmids[8]}|Tomato|Prostate cancer"]],
        )
        self.assertEqual(packet["usage"]["calls"], 9)
        self.assertEqual(packet["usage"]["input_tokens"], 90)
        self.assertEqual(packet["usage"]["output_tokens"], 45)
        self.assertEqual(len(packet["results"]), 9)

    def test_concurrent_circuit_stops_dispatch_and_audits_started_failure(self):
        units = list(range(5000))
        runtime = screening.TrackRuntime(
            "chatgpt",
            None,
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        attempts = []
        attempt_lock = threading.Lock()
        deferred = {}

        def process(unit):
            with attempt_lock:
                attempts.append(unit)
            raise screening.ScreeningGatewayError("global gateway outage")

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with patch("builtins.print"), self.assertRaisesRegex(
                screening.UnresolvedScreeningProblems,
                "3 consecutive recoverable",
            ):
                screening._run_units_with_problem_deferral(
                    output,
                    runtime,
                    "first",
                    units,
                    process,
                    lambda unit: [f"{unit}|Exposure|Disease"],
                    lambda unit: f"unit {unit}",
                    deferred,
                    lambda: None,
                    max_workers=2,
                    state_lock=threading.RLock(),
                )
            ledger = json.loads(
                (output / "screening_problem_ledger.json").read_text(
                    encoding="utf-8"
                )
            )
        self.assertEqual(set(attempts), {0, 1, 2, 3})
        self.assertEqual(len(attempts), 4)
        self.assertFalse(set(attempts) & set(range(4, len(units))))
        self.assertEqual(len(deferred), 4)
        self.assertEqual(ledger["pending_count"], 4)
        self.assertEqual(len(ledger["events"]), 4)

    def test_w4_main_circuit_audits_six_started_units_and_dispatches_no_seventh(self):
        units = list(range(5000))
        runtime = screening.TrackRuntime(
            "chatgpt",
            None,
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        attempts = []
        attempt_lock = threading.Lock()
        deferred = {}

        def process(unit):
            with attempt_lock:
                attempts.append(unit)
            raise screening.ScreeningGatewayError("global gateway outage")

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with patch("builtins.print"), self.assertRaisesRegex(
                screening.UnresolvedScreeningProblems,
                "3 consecutive recoverable",
            ):
                screening._run_units_with_problem_deferral(
                    output,
                    runtime,
                    "first",
                    units,
                    process,
                    lambda unit: [f"{unit}|Exposure|Disease"],
                    lambda unit: f"unit {unit}",
                    deferred,
                    lambda: None,
                    max_workers=4,
                    state_lock=threading.RLock(),
                )
            ledger = json.loads(
                (output / "screening_problem_ledger.json").read_text(
                    encoding="utf-8"
                )
            )

        self.assertEqual(set(attempts), set(range(6)))
        self.assertEqual(len(attempts), 6)
        self.assertFalse(set(attempts) & set(range(6, len(units))))
        self.assertEqual(len(deferred), 6)
        self.assertEqual(ledger["pending_count"], 6)
        self.assertEqual(len(ledger["events"]), 6)

    def test_w8_main_circuit_audits_ten_started_units_and_dispatches_no_eleventh(self):
        units = list(range(5000))
        runtime = screening.TrackRuntime(
            "chatgpt",
            None,
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        attempts = []
        attempt_lock = threading.Lock()
        deferred = {}

        def process(unit):
            with attempt_lock:
                attempts.append(unit)
            raise screening.ScreeningGatewayError("global gateway outage")

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with patch("builtins.print"), self.assertRaisesRegex(
                screening.UnresolvedScreeningProblems,
                "3 consecutive recoverable",
            ):
                screening._run_units_with_problem_deferral(
                    output,
                    runtime,
                    "first",
                    units,
                    process,
                    lambda unit: [f"{unit}|Exposure|Disease"],
                    lambda unit: f"unit {unit}",
                    deferred,
                    lambda: None,
                    max_workers=8,
                    state_lock=threading.RLock(),
                )
            ledger = json.loads(
                (output / "screening_problem_ledger.json").read_text(
                    encoding="utf-8"
                )
            )

        expected_started = (
            screening.MAX_CONSECUTIVE_RECOVERABLE_UNIT_FAILURES + (8 - 1)
        )
        self.assertEqual(expected_started, 10)
        self.assertEqual(set(attempts), set(range(expected_started)))
        self.assertEqual(len(attempts), expected_started)
        self.assertFalse(
            set(attempts) & set(range(expected_started, len(units)))
        )
        self.assertEqual(len(deferred), expected_started)
        self.assertEqual(ledger["pending_count"], expected_started)
        self.assertEqual(len(ledger["events"]), expected_started)

    def test_w4_circuit_drain_isolates_fatal_and_classifies_every_started_unit(self):
        units = list(range(100))
        runtime = screening.TrackRuntime(
            "chatgpt",
            None,
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        attempts = Counter()
        commits = Counter()
        deferred = {}

        def process(unit):
            attempts[unit] += 1
            if unit in {0, 1, 2, 5}:
                raise screening.ScreeningGatewayError("gateway outage")
            return unit

        def commit(_unit, result):
            commits[result] += 1
            if result == 3 and commits[result] == 1:
                raise RuntimeError("fatal while draining unit 3")

        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening, "_write_problem_event"
        ), patch("builtins.print"), self.assertRaisesRegex(
            RuntimeError,
            "fatal while draining unit 3",
        ):
            screening._run_units_with_problem_deferral(
                Path(temporary),
                runtime,
                "first",
                units,
                process,
                lambda unit: [f"{unit}|Exposure|Disease"],
                lambda unit: f"unit {unit}",
                deferred,
                lambda: None,
                max_workers=4,
                state_lock=threading.RLock(),
                commit_unit=commit,
            )

        self.assertEqual(set(attempts), set(range(6)))
        self.assertTrue(all(count == 1 for count in attempts.values()))
        self.assertEqual(commits, Counter({3: 2, 4: 1}))
        self.assertEqual(
            {
                record["context_ids"][0].split("|", 1)[0]
                for record in deferred.values()
            },
            {"0", "1", "2", "5"},
        )

    def test_concurrent_deferred_retry_circuit_leaves_untouched_units_for_resume(self):
        units = list(range(20))
        runtime = screening.TrackRuntime(
            "chatgpt",
            None,
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        attempts = Counter()
        attempt_lock = threading.Lock()

        def process(unit):
            with attempt_lock:
                attempts[unit] += 1
            if unit % 2 == 0:
                raise screening.ScreeningGatewayError("intermittent outage")

        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening, "_write_problem_event"
        ), patch("builtins.print"), self.assertRaisesRegex(
            screening.UnresolvedScreeningProblems,
            "3 consecutive deferred-retry",
        ):
            screening._run_units_with_problem_deferral(
                Path(temporary),
                runtime,
                "first",
                units,
                process,
                lambda unit: [f"{unit}|Exposure|Disease"],
                lambda unit: f"unit {unit}",
                {},
                lambda: None,
                max_workers=2,
                state_lock=threading.RLock(),
            )

        self.assertEqual(sum(attempts.values()), len(units) + 4)
        self.assertEqual(
            {unit for unit, count in attempts.items() if count == 2},
            {0, 2, 4, 6},
        )
        self.assertTrue(all(attempts[unit] == 1 for unit in range(8, 20, 2)))

    def test_w4_retry_circuit_retries_six_deferred_units_and_leaves_rest_untouched(self):
        units = list(range(20))
        runtime = screening.TrackRuntime(
            "chatgpt",
            None,
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        attempts = Counter()
        attempt_lock = threading.Lock()

        def process(unit):
            with attempt_lock:
                attempts[unit] += 1
            if unit % 2 == 0:
                raise screening.ScreeningGatewayError("intermittent outage")

        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening, "_write_problem_event"
        ), patch("builtins.print"), self.assertRaisesRegex(
            screening.UnresolvedScreeningProblems,
            "3 consecutive deferred-retry",
        ):
            screening._run_units_with_problem_deferral(
                Path(temporary),
                runtime,
                "first",
                units,
                process,
                lambda unit: [f"{unit}|Exposure|Disease"],
                lambda unit: f"unit {unit}",
                {},
                lambda: None,
                max_workers=4,
                state_lock=threading.RLock(),
            )

        self.assertEqual(sum(attempts.values()), len(units) + 6)
        self.assertEqual(
            {unit for unit, count in attempts.items() if count == 2},
            {0, 2, 4, 6, 8, 10},
        )
        self.assertTrue(all(attempts[unit] == 1 for unit in range(12, 20, 2)))

    def test_w8_retry_circuit_retries_ten_units_and_leaves_later_work_untouched(self):
        units = list(range(40))
        runtime = screening.TrackRuntime(
            "chatgpt",
            None,
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        attempts = Counter()
        attempt_lock = threading.Lock()

        def process(unit):
            with attempt_lock:
                attempts[unit] += 1
            if unit % 2 == 0:
                raise screening.ScreeningGatewayError("intermittent outage")

        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening, "_write_problem_event"
        ), patch("builtins.print"), self.assertRaisesRegex(
            screening.UnresolvedScreeningProblems,
            "3 consecutive deferred-retry",
        ):
            screening._run_units_with_problem_deferral(
                Path(temporary),
                runtime,
                "first",
                units,
                process,
                lambda unit: [f"{unit}|Exposure|Disease"],
                lambda unit: f"unit {unit}",
                {},
                lambda: None,
                max_workers=8,
                state_lock=threading.RLock(),
            )

        expected_retried = (
            screening.MAX_CONSECUTIVE_RECOVERABLE_UNIT_FAILURES + (8 - 1)
        )
        self.assertEqual(expected_retried, 10)
        self.assertEqual(sum(attempts.values()), len(units) + expected_retried)
        self.assertEqual(
            {unit for unit, count in attempts.items() if count == 2},
            set(range(0, expected_retried * 2, 2)),
        )
        self.assertTrue(
            all(
                attempts[unit] == 1
                for unit in range(expected_retried * 2, len(units), 2)
            )
        )
        self.assertTrue(all(attempts[unit] == 1 for unit in range(1, len(units), 2)))

    def test_first_shard_resume_survives_force_interruption_and_preserves_usage(self):
        candidates = candidate_with_pmids("123", "124", "125")
        old_packet = completed_first_packet(candidates, decision="FAIL")
        interrupted_api = FakeResponses([first_payload("123")])
        interrupted_runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=interrupted_api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        original_writer = screening._write_screening_result_shard

        def write_then_interrupt(*args, **kwargs):
            original_writer(*args, **kwargs)
            raise KeyboardInterrupt("simulated process interruption after shard seal")

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            screening.save_json(output / "chatgpt_first_screen.json", old_packet)
            with (
                patch.object(
                    screening,
                    "_write_screening_result_shard",
                    side_effect=write_then_interrupt,
                ),
                patch.object(screening, "_update_cost_report") as cost_update,
                self.assertRaisesRegex(KeyboardInterrupt, "after shard seal"),
            ):
                screening.run_first_track(
                    output,
                    candidates,
                    interrupted_runtime,
                    batch_size=1,
                    force=True,
                )

            self.assertFalse((output / "chatgpt_first_screen.json").exists())
            state = json.loads(
                (output / "chatgpt_first_screen_progress.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(state["checkpoint_layout"], screening.SCREENING_PROGRESS_LAYOUT)
            self.assertEqual(state["completed_contexts"], 0)
            self.assertEqual(state["usage"]["calls"], 1)
            self.assertEqual(
                len(
                    list(
                        screening._screening_progress_root(
                            output, "chatgpt", "first"
                        ).rglob("shard_*.json")
                    )
                ),
                1,
            )
            cost_update.assert_not_called()

            resumed_api = FakeResponses([first_payload("124"), first_payload("125")])
            resumed_runtime = screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=resumed_api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )
            with patch.object(screening, "_update_cost_report") as cost_update:
                packet = screening.run_first_track(
                    output,
                    candidates,
                    resumed_runtime,
                    batch_size=1,
                )

            self.assertEqual(len(resumed_api.calls), 2)
            self.assertEqual(packet["usage"]["calls"], 3)
            self.assertEqual(len(packet["results"]), 3)
            self.assertTrue(all(item["decision"] == "PASS" for item in packet["results"]))
            self.assertFalse((output / "chatgpt_first_screen_progress.json").exists())
            self.assertFalse(
                screening._screening_progress_root(output, "chatgpt", "first").exists()
            )
            cost_update.assert_called_once()

    def test_second_shard_resume_skips_durable_context_and_preserves_usage(self):
        candidates = candidate_with_pmids("123", "124", "125")
        first_packet = completed_first_packet(candidates)
        interrupted_api = FakeResponses([second_exclude_payload("123")])
        interrupted_runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=interrupted_api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        original_writer = screening._write_screening_result_shard

        def write_then_interrupt(*args, **kwargs):
            original_writer(*args, **kwargs)
            raise KeyboardInterrupt("simulated R2 interruption")

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(
                    screening,
                    "_write_screening_result_shard",
                    side_effect=write_then_interrupt,
                ),
                patch.object(screening, "_update_cost_report"),
                self.assertRaisesRegex(KeyboardInterrupt, "R2 interruption"),
            ):
                screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    interrupted_runtime,
                    batch_size=1,
                )

            resumed_api = FakeResponses(
                [second_exclude_payload("124"), second_exclude_payload("125")]
            )
            resumed_runtime = screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=resumed_api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )
            with patch.object(screening, "_update_cost_report") as cost_update:
                packet = screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    resumed_runtime,
                    batch_size=1,
                )

            self.assertEqual(len(resumed_api.calls), 2)
            self.assertEqual(packet["usage"]["calls"], 3)
            self.assertEqual(packet["exclude"], 3)
            cost_update.assert_called_once()

    def test_interruption_after_usage_before_shard_recalls_context_and_adds_usage(self):
        candidates = candidate()
        first_runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=FakeResponses([first_payload("123")])),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(
                    screening,
                    "_write_screening_result_shard",
                    side_effect=KeyboardInterrupt("before shard"),
                ),
                patch.object(screening, "_update_cost_report"),
                self.assertRaisesRegex(KeyboardInterrupt, "before shard"),
            ):
                screening.run_first_track(output, candidates, first_runtime)

            state = json.loads(
                (output / "chatgpt_first_screen_progress.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(state["usage"]["calls"], 1)
            self.assertEqual(state["completed_contexts"], 0)
            self.assertEqual(
                list(
                    screening._screening_progress_root(
                        output, "chatgpt", "first"
                    ).rglob("shard_*.json")
                ),
                [],
            )

            resumed_api = FakeResponses([first_payload("123")])
            resumed_runtime = screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=resumed_api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_first_track(output, candidates, resumed_runtime)

        self.assertEqual(len(resumed_api.calls), 1)
        self.assertEqual(packet["usage"]["calls"], 2)

    def test_legacy_monolithic_first_checkpoint_migrates_before_next_call(self):
        candidates = candidate_with_pmids("123", "124")
        expected = screening.expected_contexts(candidates)
        input_digest = screening.first_input_digest(
            candidates, screening.CHATGPT_FIRST_MODEL
        )
        context_digests = screening.first_context_input_digests(
            candidates, screening.CHATGPT_FIRST_MODEL
        )
        cid = "123|Tomato|Prostate cancer"
        migrated_result = screening.validate_first(
            first_payload("123"),
            {cid: expected[cid]},
        )[0]
        usage = screening.empty_usage(screening.CHATGPT_FIRST_MODEL)
        usage["calls"] = 1

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            screening.save_json(
                output / "chatgpt_first_screen_progress.json",
                {
                    "model": screening.CHATGPT_FIRST_MODEL,
                    "input_digest": input_digest,
                    "usage": usage,
                    "results_by_context": {cid: migrated_result},
                    "context_input_digests": {cid: context_digests[cid]},
                    "deferred_screening_problems": [],
                },
            )
            interrupted_runtime = screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=FakeResponses([KeyboardInterrupt("stop")])) ,
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )
            with (
                patch.object(screening, "_update_cost_report"),
                self.assertRaisesRegex(KeyboardInterrupt, "stop"),
            ):
                screening.run_first_track(
                    output,
                    candidates,
                    interrupted_runtime,
                    batch_size=1,
                )

            state = json.loads(
                (output / "chatgpt_first_screen_progress.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(state["checkpoint_layout"], screening.SCREENING_PROGRESS_LAYOUT)
            self.assertEqual(state["results_by_context"], {})
            self.assertEqual(state["completed_contexts"], 1)
            self.assertEqual(
                len(
                    list(
                        screening._screening_progress_root(
                            output, "chatgpt", "first"
                        ).rglob("shard_*.json")
                    )
                ),
                1,
            )

            resumed_api = FakeResponses([first_payload("124")])
            resumed_runtime = screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=resumed_api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_first_track(
                    output,
                    candidates,
                    resumed_runtime,
                    batch_size=1,
                )

        self.assertEqual(len(resumed_api.calls), 1)
        self.assertEqual(packet["usage"]["calls"], 2)
        self.assertEqual(len(packet["results"]), 2)

    def test_legacy_monolithic_second_checkpoint_migrates_and_resumes(self):
        candidates = candidate_with_pmids("123", "124")
        first_packet = completed_first_packet(candidates)
        expected_all = screening.expected_contexts(candidates)
        expected = {
            cid: expected_all[cid]
            for cid in ("123|Tomato|Prostate cancer",)
        }
        result = screening.validate_second(second_exclude_payload("123"), expected)[0]
        input_digest = screening.second_input_digest(
            candidates, first_packet, screening.CHATGPT_SECOND_MODEL
        )
        usage = screening.empty_usage(screening.CHATGPT_SECOND_MODEL)
        usage["calls"] = 1
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            screening.save_json(
                output / "chatgpt_second_screen_progress.json",
                {
                    "model": screening.CHATGPT_SECOND_MODEL,
                    "input_digest": input_digest,
                    "usage": usage,
                    "results_by_context": {result["context_id"]: result},
                    "deferred_screening_problems": [],
                },
            )
            api = FakeResponses([second_exclude_payload("124")])
            runtime = screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    runtime,
                    batch_size=1,
                )

        self.assertEqual(len(api.calls), 1)
        self.assertEqual(packet["usage"]["calls"], 2)
        self.assertEqual(packet["exclude"], 2)

    def test_matching_corrupt_result_shard_fails_before_paid_call(self):
        candidates = candidate()
        expected = screening.expected_contexts(candidates)
        input_digest = screening.first_input_digest(
            candidates, screening.CHATGPT_FIRST_MODEL
        )
        context_digests = screening.first_context_input_digests(
            candidates, screening.CHATGPT_FIRST_MODEL
        )
        result = screening.validate_first(
            first_payload("123"), expected
        )
        usage = screening.empty_usage(screening.CHATGPT_FIRST_MODEL)
        usage["calls"] = 1
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            screening._write_screening_result_shard(
                output,
                track="chatgpt",
                stage="first",
                model=screening.CHATGPT_FIRST_MODEL,
                input_digest=input_digest,
                results=result,
                expected=expected,
                context_input_digests=context_digests,
            )
            screening._write_screening_progress_state(
                output / "chatgpt_first_screen_progress.json",
                track="chatgpt",
                stage="first",
                model=screening.CHATGPT_FIRST_MODEL,
                input_digest=input_digest,
                usage=usage,
                completed_contexts=1,
                deferred_by_key={},
            )
            shard_path = next(
                screening._screening_progress_root(
                    output, "chatgpt", "first"
                ).rglob("shard_*.json")
            )
            shard = json.loads(shard_path.read_text(encoding="utf-8"))
            shard["results"][0]["decision"] = "FAIL"
            screening.save_json(shard_path, shard)
            api = FakeResponses([])
            runtime = screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )
            with self.assertRaisesRegex(
                screening.ScreeningValidationError,
                "incomplete or corrupt",
            ):
                screening.run_first_track(output, candidates, runtime)

        self.assertEqual(api.calls, [])

    def test_tampered_manifest_usage_fails_closed_before_paid_call(self):
        candidates = candidate()
        input_digest = screening.first_input_digest(
            candidates, screening.CHATGPT_FIRST_MODEL
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            progress_path = output / "chatgpt_first_screen_progress.json"
            screening._write_screening_progress_state(
                progress_path,
                track="chatgpt",
                stage="first",
                model=screening.CHATGPT_FIRST_MODEL,
                input_digest=input_digest,
                usage=screening.empty_usage(screening.CHATGPT_FIRST_MODEL),
                completed_contexts=0,
                deferred_by_key={},
            )
            state = json.loads(progress_path.read_text(encoding="utf-8"))
            state["usage"]["calls"] = 99
            screening.save_json(progress_path, state)
            original = progress_path.read_bytes()
            api = FakeResponses([])
            runtime = screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )
            with self.assertRaisesRegex(
                screening.ScreeningValidationError,
                "checkpoint state is incomplete or corrupt",
            ):
                screening.run_first_track(output, candidates, runtime)

            self.assertEqual(progress_path.read_bytes(), original)
            self.assertEqual(api.calls, [])

    def test_valid_final_packet_wins_over_corrupt_leftover_progress(self):
        candidates = candidate()
        packet = completed_first_packet(candidates)
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            screening.save_json(output / "chatgpt_first_screen.json", packet)
            progress_path = output / "chatgpt_first_screen_progress.json"
            progress_path.write_text("{truncated", encoding="utf-8")
            junk = (
                screening._screening_progress_root(output, "chatgpt", "first")
                / "junk.json"
            )
            junk.parent.mkdir(parents=True)
            junk.write_text("{bad", encoding="utf-8")
            api = FakeResponses([])
            runtime = screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )
            with patch.object(screening, "_update_cost_report") as cost_update:
                reused = screening.run_first_track(output, candidates, runtime)

            self.assertEqual(reused, packet)
            self.assertEqual(api.calls, [])
            self.assertFalse(progress_path.exists())
            self.assertFalse(
                screening._screening_progress_root(output, "chatgpt", "first").exists()
            )
            cost_update.assert_called_once()

    def test_current_final_packet_seal_rejects_semantic_tampering(self):
        candidates = candidate()
        api = FakeResponses([first_payload("123")])
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with patch.object(screening, "_update_cost_report"):
                screening.run_first_track(output, candidates, runtime)
            output_path = output / "chatgpt_first_screen.json"
            packet = json.loads(output_path.read_text(encoding="utf-8"))
            packet["results"][0]["reason"] = "Another valid-looking reason."
            screening.save_json(output_path, packet)
            original = output_path.read_bytes()
            no_calls = FakeResponses([])
            replay_runtime = screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=no_calls),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )
            with self.assertRaisesRegex(
                screening.ScreeningValidationError,
                "final packet seal is invalid",
            ):
                screening.run_first_track(output, candidates, replay_runtime)

            self.assertEqual(output_path.read_bytes(), original)
            self.assertEqual(no_calls.calls, [])

    def test_partial_final_seal_metadata_cannot_downgrade_to_legacy(self):
        candidates = candidate()
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=FakeResponses([first_payload("123")])),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with patch.object(screening, "_update_cost_report"):
                original = screening.run_first_track(output, candidates, runtime)
            output_path = output / "chatgpt_first_screen.json"
            cases = []
            missing_version = copy.deepcopy(original)
            missing_version.pop("packet_seal_version")
            cases.append(missing_version)
            null_version = copy.deepcopy(original)
            null_version["packet_seal_version"] = None
            cases.append(null_version)
            missing_sha = copy.deepcopy(original)
            missing_sha.pop("packet_sha256")
            cases.append(missing_sha)
            for broken in cases:
                screening.save_json(output_path, broken)
                no_calls = FakeResponses([])
                replay_runtime = screening.TrackRuntime(
                    "chatgpt",
                    SimpleNamespace(responses=no_calls),
                    screening.CHATGPT_FIRST_MODEL,
                    screening.CHATGPT_SECOND_MODEL,
                    screening.CHATGPT_FULL_TEXT_MODEL,
                    "responses",
                )
                with self.assertRaisesRegex(
                    screening.ScreeningValidationError,
                    "final packet seal is invalid",
                ):
                    screening.run_first_track(output, candidates, replay_runtime)
                self.assertEqual(no_calls.calls, [])

    def test_same_stage_lock_prevents_duplicate_paid_calls(self):
        candidates = candidate()
        api = FakeResponses([])
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with screening._exclusive_screening_stage_lock(
                output, "chatgpt", "first"
            ), self.assertRaisesRegex(RuntimeError, "already running"):
                screening.run_first_track(output, candidates, runtime)
        self.assertEqual(api.calls, [])

    def test_r2_shard_preserves_nonexact_p_value_without_renormalizing(self):
        candidates = candidate()
        candidates["articles"][0]["abstract"] = candidates["articles"][0][
            "abstract"
        ].replace(
            "The two-sided p value for this hazard ratio was 0.03.",
            "The two-sided p value for this hazard ratio was P<0.01.",
        )
        expected = screening.expected_contexts(candidates)
        raw_extraction = extraction()
        raw_extraction["p_value"] = "<0.01"
        raw_extraction["evidence"]["p_value"] = evidence_entry(
            "The two-sided p value for this hazard ratio was P<0.01."
        )
        normalised = screening.validate_second(
            second_include_payload("123", extracted=raw_extraction),
            expected,
        )
        self.assertEqual(normalised[0]["extraction"]["p_value_reported_as"], "<0.01")
        self.assertFalse(normalised[0]["extraction"]["p_value_is_exact"])

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            input_digest = "a" * 64
            stored = screening._write_screening_result_shard(
                output,
                track="chatgpt",
                stage="second",
                model=screening.CHATGPT_SECOND_MODEL,
                input_digest=input_digest,
                results=normalised,
                expected=expected,
            )
            replayed = screening._load_screening_result_shards(
                output,
                track="chatgpt",
                stage="second",
                model=screening.CHATGPT_SECOND_MODEL,
                input_digest=input_digest,
                expected=expected,
            )

        self.assertEqual(stored, normalised)
        self.assertEqual(replayed[normalised[0]["context_id"]], normalised[0])
        self.assertEqual(
            replayed[normalised[0]["context_id"]]["extraction"]["p_value_reported_as"],
            "<0.01",
        )
        self.assertFalse(
            replayed[normalised[0]["context_id"]]["extraction"]["p_value_is_exact"]
        )

    def test_r2_rejects_invalid_first_lineage_before_paid_call(self):
        candidates = candidate()
        first_packet = completed_first_packet(candidates)
        first_packet["input_digest"] = "0" * 64
        api = FakeResponses([])
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        with tempfile.TemporaryDirectory() as temporary, self.assertRaisesRegex(
            screening.ScreeningValidationError,
            "first-screen final packet",
        ):
            screening.run_second_track(
                Path(temporary), candidates, first_packet, runtime
            )
        self.assertEqual(api.calls, [])

    def test_r2_proactively_caps_contexts_within_one_article(self):
        candidates = candidate()
        candidates["articles"][0]["candidate_contexts"] = [
            {
                "exposure": f"Exposure {index:02d}",
                "cancer": "Prostate cancer",
                "outcome": "Incidence",
            }
            for index in range(17)
        ]
        first_packet = completed_first_packet(candidates)
        context_ids = list(screening.expected_contexts(candidates))

        def payload(values):
            return {
                "results": [
                    {
                        "context_id": context_id,
                        "eligibility": "EXCLUDE",
                        "exclusion_code": "S2-EXPOSURE-MISMATCH",
                        "reason": "The requested exposure is not evaluated.",
                        "extraction": None,
                        "jbi": None,
                    }
                    for context_id in values
                ]
            }

        chunks = list(
            screening._chunks(
                context_ids,
                screening.SECOND_SCREEN_CONTEXTS_PER_CALL,
            )
        )
        api = FakeResponses([payload(chunk) for chunk in chunks])
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening, "_update_cost_report"
        ) as cost_update:
            packet = screening.run_second_track(
                Path(temporary),
                candidates,
                first_packet,
                runtime,
                batch_size=1,
            )

        prompt_context_counts = []
        for call in api.calls:
            article_payload = call["input"].split("\n\nARTICLES:\n", 1)[1].split(
                "\n\nOUTPUT CONTRACT:", 1
            )[0]
            prompt_context_counts.append(
                sum(
                    len(article["contexts"])
                    for article in json.loads(article_payload)
                )
            )
        self.assertEqual(prompt_context_counts, [8, 8, 1])
        self.assertEqual(len(packet["results"]), 17)
        self.assertEqual(packet["usage"]["calls"], 3)
        cost_update.assert_called_once()

    def test_r2_strict_failure_splits_without_recalling_successful_contexts(self):
        candidates = candidate()
        candidates["articles"][0]["candidate_contexts"] = [
            {
                "exposure": f"Exposure {index:02d}",
                "cancer": "Prostate cancer",
                "outcome": "Incidence",
            }
            for index in range(4)
        ]
        first_packet = completed_first_packet(candidates)
        context_ids = list(screening.expected_contexts(candidates))

        def payload(values):
            return {
                "results": [
                    {
                        "context_id": context_id,
                        "eligibility": "EXCLUDE",
                        "exclusion_code": "S2-EXPOSURE-MISMATCH",
                        "reason": "The requested exposure is not evaluated.",
                        "extraction": None,
                        "jbi": None,
                    }
                    for context_id in values
                ]
            }

        api = FakeResponses(
            [
                {"results": []},
                payload(context_ids[:2]),
                payload(context_ids[2:]),
            ]
        )
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening, "_update_cost_report"
        ):
            packet = screening.run_second_track(
                Path(temporary), candidates, first_packet, runtime, batch_size=1
            )

        call_memberships = [
            [context_id for context_id in context_ids if context_id in call["input"]]
            for call in api.calls
        ]
        self.assertEqual(
            call_memberships,
            [context_ids, context_ids[:2], context_ids[2:]],
        )
        self.assertEqual(packet["usage"]["calls"], 3)
        self.assertEqual(len(packet["results"]), 4)

    def test_r2_singleton_omission_gets_feedback_repair(self):
        candidates = candidate()
        first_packet = completed_first_packet(candidates)
        api = FakeResponses(
            [
                {"results": []},
                second_exclude_payload("123"),
            ]
        )
        runtime = chatgpt_runtime(api)

        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening, "_update_cost_report"
        ):
            output = Path(temporary)
            packet = screening.run_second_track(
                output,
                candidates,
                first_packet,
                runtime,
                batch_size=1,
                concurrency=1,
            )
            ledger_exists = (output / "screening_problem_ledger.json").exists()

        self.assertEqual(len(api.calls), 2)
        self.assertNotIn("VALIDATION FEEDBACK", api.calls[0]["input"])
        self.assertIn("VALIDATION FEEDBACK", api.calls[1]["input"])
        self.assertIn("Model omitted contexts", api.calls[1]["input"])
        self.assertIn("123|Tomato|Prostate cancer", api.calls[1]["input"])
        self.assertEqual(packet["usage"]["calls"], 2)
        self.assertEqual(packet["exclude"], 1)
        self.assertFalse(ledger_exists)

    def test_r2_persistent_singleton_omission_is_durable_and_resumable(self):
        candidates = candidate()
        first_packet = completed_first_packet(candidates)
        failing_api = FakeResponses([{"results": []} for _ in range(4)])

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(screening, "_update_cost_report"),
                self.assertRaisesRegex(
                    screening.UnresolvedScreeningProblems,
                    "1 unresolved deferred screening work unit",
                ),
            ):
                screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(failing_api),
                    batch_size=1,
                    concurrency=1,
                )

            checkpoint = json.loads(
                (output / "chatgpt_second_screen_progress.json").read_text()
            )
            ledger_before = json.loads(
                (output / "screening_problem_ledger.json").read_text()
            )
            resumed_api = FakeResponses([second_exclude_payload("123")])
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(resumed_api),
                    batch_size=1,
                    concurrency=1,
                )
            ledger_after = json.loads(
                (output / "screening_problem_ledger.json").read_text()
            )

        self.assertEqual(len(failing_api.calls), 4)
        self.assertEqual(
            ["VALIDATION FEEDBACK" in call["input"] for call in failing_api.calls],
            [False, True, False, True],
        )
        self.assertEqual(checkpoint["completed_contexts"], 0)
        self.assertEqual(checkpoint["usage"]["calls"], 4)
        self.assertEqual(checkpoint["usage"]["input_tokens"], 40)
        self.assertEqual(checkpoint["usage"]["output_tokens"], 20)
        self.assertEqual(len(checkpoint["deferred_screening_problems"]), 1)
        self.assertEqual(ledger_before["pending_count"], 1)
        self.assertEqual(
            [event["event"] for event in ledger_before["events"]],
            ["deferred", "deferred"],
        )
        self.assertEqual(
            [event["deferrals"] for event in ledger_before["events"]],
            [1, 2],
        )
        self.assertEqual(len(resumed_api.calls), 1)
        self.assertEqual(packet["usage"]["calls"], 5)
        self.assertEqual(packet["usage"]["input_tokens"], 50)
        self.assertEqual(packet["usage"]["output_tokens"], 25)
        self.assertEqual(packet["exclude"], 1)
        self.assertEqual(ledger_after["pending_count"], 0)
        self.assertEqual(
            [event["event"] for event in ledger_after["events"]],
            ["deferred", "deferred", "resolved"],
        )

    def test_r2_singleton_repair_interruption_preserves_usage_for_resume(self):
        candidates = candidate()
        first_packet = completed_first_packet(candidates)
        interrupted_api = FakeResponses(
            [
                {"results": []},
                KeyboardInterrupt("singleton correction interrupted"),
            ]
        )

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(screening, "_update_cost_report"),
                self.assertRaisesRegex(
                    KeyboardInterrupt,
                    "singleton correction interrupted",
                ),
            ):
                screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(interrupted_api),
                    batch_size=1,
                    concurrency=1,
                )
            checkpoint = json.loads(
                (output / "chatgpt_second_screen_progress.json").read_text()
            )
            resumed_api = FakeResponses([second_exclude_payload("123")])
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(resumed_api),
                    batch_size=1,
                    concurrency=1,
                )
            ledger_exists = (output / "screening_problem_ledger.json").exists()

        self.assertEqual(len(interrupted_api.calls), 2)
        self.assertIn("VALIDATION FEEDBACK", interrupted_api.calls[1]["input"])
        self.assertEqual(checkpoint["completed_contexts"], 0)
        self.assertEqual(checkpoint["usage"]["calls"], 1)
        self.assertEqual(len(resumed_api.calls), 1)
        self.assertEqual(packet["usage"]["calls"], 2)
        self.assertEqual(packet["exclude"], 1)
        self.assertFalse(ledger_exists)

    def test_r2_singleton_feedback_obeys_circuit_gate_and_resumes(self):
        candidates = candidate_with_pmids("123", "124", "125", "126")
        first_packet = completed_first_packet(candidates)
        context_ids = list(screening.expected_contexts(candidates))
        failing_ids = set(context_ids[:3])
        delayed_id = context_ids[3]
        gate_stopped = threading.Event()

        class ThreeOutagesThenInvalid:
            def __init__(self):
                self.calls = []
                self.lock = threading.Lock()
                self.barrier = threading.Barrier(4)

            def create(inner_self, **kwargs):
                prompt = kwargs["input"]
                article_source = prompt.split("ARTICLES:\n", 1)[1]
                articles, _end = json.JSONDecoder().raw_decode(article_source)
                context_id = articles[0]["contexts"][0]["context_id"]
                with inner_self.lock:
                    inner_self.calls.append(kwargs)
                inner_self.barrier.wait(timeout=5)
                if context_id in failing_ids:
                    raise ConnectionError("global gateway outage")
                if not gate_stopped.wait(timeout=5):
                    raise AssertionError("screening call gate did not stop")
                return SimpleNamespace(
                    output_text=json.dumps({"results": []}),
                    usage=SimpleNamespace(input_tokens=10, output_tokens=5),
                )

        api = ThreeOutagesThenInvalid()
        original_stop = screening._ScreeningCallGate.stop

        def stop_and_release(gate):
            original_stop(gate)
            gate_stopped.set()

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(
                    screening._ScreeningCallGate,
                    "stop",
                    new=stop_and_release,
                ),
                patch.object(screening, "_update_cost_report"),
                patch("builtins.print"),
                self.assertRaisesRegex(
                    screening.UnresolvedScreeningProblems,
                    "3 consecutive recoverable",
                ),
            ):
                screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(api),
                    batch_size=1,
                    concurrency=4,
                )
            checkpoint = json.loads(
                (output / "chatgpt_second_screen_progress.json").read_text()
            )
            ledger_before = json.loads(
                (output / "screening_problem_ledger.json").read_text()
            )
            resumed_api = PromptAwareConcurrentStageResponses(
                "second",
                barrier_parties=4,
            )
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(resumed_api),
                    batch_size=1,
                    concurrency=4,
                )
            ledger_after = json.loads(
                (output / "screening_problem_ledger.json").read_text()
            )

        self.assertEqual(len(api.calls), 4)
        self.assertFalse(any("VALIDATION FEEDBACK" in call["input"] for call in api.calls))
        self.assertEqual(checkpoint["completed_contexts"], 0)
        self.assertEqual(checkpoint["usage"]["calls"], 1)
        self.assertEqual(ledger_before["pending_count"], 3)
        self.assertEqual(len(resumed_api.calls), 4)
        self.assertTrue(
            any(delayed_id in call["input"] for call in resumed_api.calls)
        )
        self.assertEqual(packet["usage"]["calls"], 5)
        self.assertEqual(packet["exclude"], 4)
        self.assertEqual(ledger_after["pending_count"], 0)

    def test_systemic_failure_circuit_breaker_bounds_large_main_pass(self):
        units = list(range(5000))
        runtime = screening.TrackRuntime(
            "chatgpt",
            None,
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        attempts = []
        persists = []

        def process(unit):
            attempts.append(unit)
            raise screening.ScreeningGatewayError("global gateway outage")

        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening, "_write_problem_event"
        ) as ledger_write, self.assertRaisesRegex(
            screening.UnresolvedScreeningProblems,
            "3 consecutive recoverable",
        ):
            screening._run_units_with_problem_deferral(
                Path(temporary),
                runtime,
                "first",
                units,
                process,
                lambda unit: [f"{unit}|Exposure|Disease"],
                lambda unit: f"unit {unit}",
                {},
                lambda: persists.append(True),
            )
        self.assertEqual(attempts, [0, 1, 2])
        self.assertEqual(len(persists), 3)
        self.assertEqual(ledger_write.call_count, 3)

    def test_deferred_retry_circuit_stops_after_three_consecutive_failures(self):
        units = list(range(2000))
        runtime = screening.TrackRuntime(
            "chatgpt",
            None,
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        attempts = Counter()

        def process(unit):
            attempts[unit] += 1
            if unit % 2 or attempts[unit] > 1:
                raise screening.ScreeningGatewayError("intermittent outage")

        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening, "_write_problem_event"
        ), patch("builtins.print"), self.assertRaisesRegex(
            screening.UnresolvedScreeningProblems,
            "3 consecutive deferred-retry",
        ):
            screening._run_units_with_problem_deferral(
                Path(temporary),
                runtime,
                "first",
                units,
                process,
                lambda unit: [f"{unit}|Exposure|Disease"],
                lambda unit: f"unit {unit}",
                {},
                lambda: None,
            )
        self.assertEqual(sum(attempts.values()), len(units) + 3)
        self.assertEqual(
            sum(value == 2 for value in attempts.values()),
            3,
        )

    def test_r3_shards_resume_after_interruption_without_recalling_results(self):
        contexts = full_text_contexts(5)
        second_packet = second_packet_for_full_text(contexts, sealed=True)
        source_text = "BEGIN_FULL_TEXT " + "x" * 3000 + " END_FULL_TEXT"
        sources = {
            "PMC123": {"status": "full_text", "text": source_text, "error": ""}
        }
        first_ids = [item["context_id"] for item in contexts[:4]]
        interrupted_api = FakeResponses([full_text_exclusion_payload(first_ids)])
        interrupted_runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=interrupted_api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        original_writer = screening._write_screening_result_shard

        def write_then_interrupt(*args, **kwargs):
            result = original_writer(*args, **kwargs)
            raise KeyboardInterrupt("R3 shard sealed")

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(
                    screening,
                    "_write_screening_result_shard",
                    side_effect=write_then_interrupt,
                ),
                patch.object(screening, "_update_cost_report") as cost_update,
                self.assertRaisesRegex(KeyboardInterrupt, "R3 shard sealed"),
            ):
                screening.run_full_text_track(
                    output, second_packet, sources, interrupted_runtime
                )
            state = json.loads(
                (output / "chatgpt_full_text_review_progress.json").read_text()
            )
            self.assertEqual(state["checkpoint_layout"], screening.SCREENING_PROGRESS_LAYOUT)
            self.assertEqual(state["completed_contexts"], 0)
            self.assertEqual(state["usage"]["calls"], 1)
            self.assertEqual(
                len(
                    list(
                        screening._screening_progress_root(
                            output, "chatgpt", "full_text"
                        ).rglob("shard_*.json")
                    )
                ),
                1,
            )
            cost_update.assert_not_called()

            progress_path = output / "chatgpt_full_text_review_progress.json"
            durable_state_before_outage = progress_path.read_bytes()
            outage_api = FakeResponses([])
            outage_runtime = screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=outage_api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )
            with self.assertRaisesRegex(
                screening.ScreeningValidationError,
                "complete verified PMC full text",
            ):
                screening.run_full_text_track(
                    output,
                    second_packet,
                    {
                        "PMC123": {
                            "status": "fetch_failed",
                            "text": "",
                            "error": "temporary NCBI outage",
                        }
                    },
                    outage_runtime,
                )
            self.assertEqual(outage_api.calls, [])
            self.assertEqual(progress_path.read_bytes(), durable_state_before_outage)
            self.assertEqual(
                len(
                    list(
                        screening._screening_progress_root(
                            output, "chatgpt", "full_text"
                        ).rglob("source_blocked.json")
                    )
                ),
                1,
            )

            final_id = contexts[-1]["context_id"]
            resumed_api = FakeResponses([full_text_exclusion_payload([final_id])])
            resumed_runtime = screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=resumed_api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )
            with patch.object(screening, "_update_cost_report") as cost_update:
                packet = screening.run_full_text_track(
                    output, second_packet, sources, resumed_runtime
                )

            self.assertEqual(len(resumed_api.calls), 1)
            self.assertNotIn(first_ids[0], resumed_api.calls[0]["input"])
            self.assertEqual(packet["usage"]["calls"], 2)
            self.assertEqual(len(packet["results"]), 5)
            self.assertFalse(
                screening._screening_progress_root(
                    output, "chatgpt", "full_text"
                ).exists()
            )
            cost_update.assert_called_once()

    def test_r3_bounds_same_pmcid_units_and_keeps_complete_text(self):
        contexts = full_text_contexts(10)
        second_packet = second_packet_for_full_text(contexts, sealed=True)
        source_text = "BEGIN_FULL_TEXT " + "x" * 3500 + " END_FULL_TEXT"
        context_ids = [item["context_id"] for item in contexts]
        chunks = list(
            screening._chunks(context_ids, screening.FULL_TEXT_CONTEXTS_PER_CALL)
        )
        api = FakeResponses(
            [full_text_exclusion_payload(chunk) for chunk in chunks]
        )
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        sources = {
            "PMC123": {"status": "full_text", "text": source_text, "error": ""}
        }
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening, "_update_cost_report"
        ) as cost_update, patch.object(
            screening, "_cleanup_screening_progress"
        ):
            output = Path(temporary)
            packet = screening.run_full_text_track(
                output, second_packet, sources, runtime
            )
            state_path = output / "chatgpt_full_text_review_progress.json"
            state = json.loads(state_path.read_text())
            state_size = state_path.stat().st_size
            shard_paths = list(
                screening._screening_progress_root(
                    output, "chatgpt", "full_text"
                ).rglob("shard_*.json")
            )

        memberships = [
            [context_id for context_id in context_ids if context_id in call["input"]]
            for call in api.calls
        ]
        self.assertEqual(memberships, chunks)
        self.assertTrue(
            all(
                "BEGIN_FULL_TEXT" in call["input"]
                and "END_FULL_TEXT" in call["input"]
                for call in api.calls
            )
        )
        self.assertEqual(packet["usage"]["calls"], 3)
        self.assertEqual(state["results_by_context"], {})
        self.assertEqual(state["completed_contexts"], 10)
        self.assertLess(state_size, 10_000)
        self.assertEqual(len(shard_paths), 3)
        self.assertEqual(packet["packet_sha256"], screening.stable_json_digest(
            {key: value for key, value in packet.items() if key != "packet_sha256"}
        ))
        cost_update.assert_called_once()

    def test_r3_strict_failure_adaptively_splits_contexts(self):
        contexts = full_text_contexts(4)
        context_ids = [item["context_id"] for item in contexts]
        second_packet = second_packet_for_full_text(contexts)
        api = FakeResponses(
            [
                {"results": []},
                full_text_exclusion_payload(context_ids[:2]),
                full_text_exclusion_payload(context_ids[2:]),
            ]
        )
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        source_text = "Complete article. " * 200
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening, "_update_cost_report"
        ):
            packet = screening.run_full_text_track(
                Path(temporary),
                second_packet,
                {"PMC123": {"status": "full_text", "text": source_text, "error": ""}},
                runtime,
            )

        memberships = [
            [context_id for context_id in context_ids if context_id in call["input"]]
            for call in api.calls
        ]
        self.assertEqual(
            memberships,
            [context_ids, context_ids[:2], context_ids[2:]],
        )
        self.assertEqual(packet["usage"]["calls"], 3)

    def test_r3_oversized_complete_text_blocks_before_paid_call(self):
        contexts = full_text_contexts(1)
        second_packet = second_packet_for_full_text(contexts, sealed=True)
        source_text = "BEGIN_FULL_TEXT " + "x" * 2600 + " END_FULL_TEXT"
        api = FakeResponses([])
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening, "FULL_TEXT_MAX_PROMPT_CHARACTERS", 2800
        ), patch.object(screening, "_update_cost_report") as cost_update:
            output = Path(temporary)
            with self.assertRaisesRegex(
                screening.ScreeningValidationError,
                "no source was truncated",
            ):
                screening.run_full_text_track(
                    output,
                    second_packet,
                    {"PMC123": {"status": "full_text", "text": source_text, "error": ""}},
                    runtime,
                )
            state = json.loads(
                (output / "chatgpt_full_text_review_progress.json").read_text()
            )
        self.assertEqual(api.calls, [])
        self.assertEqual(state["results_by_context"], {})
        self.assertEqual(state["completed_contexts"], 0)
        cost_update.assert_not_called()

    def test_tampered_sealed_r2_packet_blocks_r3_before_paid_call(self):
        contexts = full_text_contexts(1)
        second_packet = second_packet_for_full_text(contexts, sealed=True)
        second_packet["results"][0]["reason"] = "A plausible-looking mutation."
        api = FakeResponses([])
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        with tempfile.TemporaryDirectory() as temporary, self.assertRaisesRegex(
            screening.ScreeningValidationError,
            "integrity seal",
        ):
            screening.run_full_text_track(
                Path(temporary), second_packet, {}, runtime
            )
        self.assertEqual(api.calls, [])

    def test_legacy_monolithic_r3_checkpoint_migrates_without_recall(self):
        contexts = full_text_contexts(1)
        context = contexts[0]
        second_packet = second_packet_for_full_text(contexts)
        source_text = "Complete methods and results. " * 120
        sources = {
            "PMC123": {"status": "full_text", "text": source_text, "error": ""}
        }
        source_manifest = screening.full_text_source_manifest(sources, {"PMC123"})
        result = screening.validate_full_text(
            full_text_exclusion_payload([context["context_id"]]),
            {context["context_id"]: context},
            source_text=source_text,
            source_identifier="PMC123",
        )[0]
        result.update(
            {
                "third_round_status": "COMPLETED",
                "third_round_model": screening.CHATGPT_FULL_TEXT_MODEL,
                "full_text_characters_reviewed": len(source_text),
                "pmc_source_sha256": source_manifest["PMC123"]["sha256"],
            }
        )
        usage = screening.empty_usage(screening.CHATGPT_FULL_TEXT_MODEL)
        usage["calls"] = 1
        input_digest = screening.full_text_input_digest(
            second_packet,
            screening.CHATGPT_FULL_TEXT_MODEL,
            source_manifest,
        )
        api = FakeResponses([])
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening, "_update_cost_report"
        ):
            output = Path(temporary)
            screening.save_json(
                output / "chatgpt_full_text_review_progress.json",
                {
                    "model": screening.CHATGPT_FULL_TEXT_MODEL,
                    "protocol_version": screening.SCREENING_PROTOCOL_VERSION,
                    "input_digest": input_digest,
                    "source_second_model": second_packet["model"],
                    "source_second_input_digest": second_packet["input_digest"],
                    "source_manifest": source_manifest,
                    "source_manifest_digest": screening.stable_json_digest(
                        source_manifest
                    ),
                    "usage": usage,
                    "results_by_context": {context["context_id"]: result},
                    "deferred_screening_problems": [],
                },
            )
            packet = screening.run_full_text_track(
                output, second_packet, sources, runtime
            )

        self.assertEqual(api.calls, [])
        self.assertEqual(packet["usage"]["calls"], 1)
        self.assertEqual(packet["results"], [result])

    def test_same_generation_tampered_r3_final_fails_before_recall(self):
        contexts = full_text_contexts(1)
        second_packet = second_packet_for_full_text(contexts, sealed=True)
        source_text = "Complete article. " * 200
        sources = {
            "PMC123": {"status": "full_text", "text": source_text, "error": ""}
        }
        initial_api = FakeResponses(
            [full_text_exclusion_payload([contexts[0]["context_id"]])]
        )
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=initial_api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with patch.object(screening, "_update_cost_report"):
                initial = screening.run_full_text_track(
                    output, second_packet, sources, runtime
                )
            output_path = output / "chatgpt_full_text_review.json"
            outage_replay_api = FakeResponses([])
            outage_replay_runtime = screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=outage_replay_api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )
            with patch.object(screening, "_update_cost_report"):
                reused = screening.run_full_text_track(
                    output,
                    second_packet,
                    {},
                    outage_replay_runtime,
                )
            self.assertEqual(reused, initial)
            self.assertEqual(outage_replay_api.calls, [])
            packet = json.loads(output_path.read_text())
            packet["results"][0]["reason"] = "Another plausible reason."
            screening.save_json(output_path, packet)
            before = output_path.read_bytes()
            replay_api = FakeResponses([])
            replay_runtime = screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=replay_api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )
            with self.assertRaisesRegex(
                screening.ScreeningValidationError,
                "integrity seal",
            ):
                screening.run_full_text_track(
                    output, second_packet, sources, replay_runtime
                )
            self.assertEqual(output_path.read_bytes(), before)
        self.assertEqual(replay_api.calls, [])

    def test_sharded_checkpoint_state_writes_remain_bounded_at_scale(self):
        context_count = 2000
        expected = {
            f"{100000 + index}|Exposure {index}|Disease": {
                "context_id": f"{100000 + index}|Exposure {index}|Disease",
                "pmid": str(100000 + index),
                "exposure": f"Exposure {index}",
                "cancer": "Disease",
                "outcome": "Incidence",
            }
            for index in range(context_count)
        }
        context_digests = {
            cid: hashlib.sha256(cid.encode("utf-8")).hexdigest() for cid in expected
        }
        usage = screening.empty_usage(screening.CHATGPT_FIRST_MODEL)
        manifest_sizes = []
        original_save = screening.save_json

        def recording_save(path, data):
            if path.name == "chatgpt_first_screen_progress.json":
                manifest_sizes.append(
                    len(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
                )
                self.assertEqual(data["results_by_context"], {})
            original_save(path, data)

        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening, "save_json", side_effect=recording_save
        ):
            output = Path(temporary)
            completed = 0
            for context_ids in screening._chunks(list(expected), 20):
                results = [
                    {
                        "context_id": cid,
                        "pmid": expected[cid]["pmid"],
                        "exposure": expected[cid]["exposure"],
                        "cancer": "Disease",
                        "outcome": "Incidence",
                        "decision": "PASS",
                        "reason": "The article is relevant.",
                    }
                    for cid in context_ids
                ]
                screening._write_screening_result_shard(
                    output,
                    track="chatgpt",
                    stage="first",
                    model=screening.CHATGPT_FIRST_MODEL,
                    input_digest="b" * 64,
                    results=results,
                    expected=expected,
                    context_input_digests=context_digests,
                )
                completed += len(results)
                usage["calls"] += 1
                screening._write_screening_progress_state(
                    output / "chatgpt_first_screen_progress.json",
                    track="chatgpt",
                    stage="first",
                    model=screening.CHATGPT_FIRST_MODEL,
                    input_digest="b" * 64,
                    usage=usage,
                    completed_contexts=completed,
                    deferred_by_key={},
                )

            shard_paths = list(
                screening._screening_progress_root(
                    output, "chatgpt", "first"
                ).rglob("shard_*.json")
            )

        self.assertEqual(len(manifest_sizes), context_count // 20)
        self.assertLess(max(manifest_sizes), 1000)
        self.assertLess(max(manifest_sizes) - min(manifest_sizes), 20)
        self.assertEqual(len(shard_paths), context_count // 20)

    def test_context_and_prompt_indexes_are_linear_and_preserve_order(self):
        class CountingDict(dict):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.items_calls = 0

            def items(self):
                self.items_calls += 1
                return super().items()

        contexts = CountingDict(
            {
                f"{100000 + index}|Exposure|Disease": {
                    "pmid": str(100000 + index),
                    "exposure": "Exposure",
                    "cancer": "Disease",
                }
                for index in range(1000)
            }
        )
        articles = [
            {
                "pmid": str(100000 + index),
                "title": f"Article {index}",
                "abstract": "Abstract.",
                "mesh": [],
            }
            for index in range(1000)
        ]
        by_pmid, rank = screening._context_index(contexts)
        for article_batch in screening._chunks(articles, 10):
            screening._unit_context_ids(article_batch, by_pmid, rank)
        self.assertEqual(contexts.items_calls, 1)

        prompt_contexts = CountingDict(contexts)
        screening._first_prompt(articles, prompt_contexts)
        self.assertEqual(prompt_contexts.items_calls, 1)

    def test_streaming_screening_digest_matches_legacy_bytes_and_avoids_dumps(self):
        payload = {
            "records": [
                {"index": index, "text": "évidence" * 20}
                for index in range(500)
            ]
        }
        canonical = {
            "protocol_version": screening.FIRST_SCREEN_PROTOCOL_VERSION,
            "stage": "first",
            "model": screening.CHATGPT_FIRST_MODEL,
            "system": screening.FIRST_SYSTEM,
            "instructions": screening.FIRST_INSTRUCTIONS,
            "response_schema": screening.response_schema("first"),
            "payload": payload,
        }
        legacy = hashlib.sha256(
            json.dumps(
                canonical,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode("utf-8")
        ).hexdigest()
        with patch.object(
            screening.json,
            "dumps",
            side_effect=AssertionError("screening digest must stream"),
        ):
            streamed = screening.screening_input_digest(
                "first", screening.CHATGPT_FIRST_MODEL, payload
            )
        self.assertEqual(streamed, legacy)

    def test_stable_json_digest_streams_exact_canonical_bytes(self):
        payload = {
            "records": [
                {"index": index, "text": "évidence" * 20}
                for index in range(500)
            ]
        }
        legacy = hashlib.sha256(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode("utf-8")
        ).hexdigest()
        with patch.object(
            screening.json,
            "dumps",
            side_effect=AssertionError("stable packet digest must stream"),
        ):
            streamed = screening.stable_json_digest(payload)
        self.assertEqual(streamed, legacy)

    def test_expected_contexts_share_one_abstract_string_per_article(self):
        candidates = candidate()
        article = candidates["articles"][0]
        article["candidate_contexts"] = [
            {
                "exposure": f"Exposure {index}",
                "cancer": "Prostate cancer",
                "outcome": "Incidence",
            }
            for index in range(1000)
        ]
        expected = screening.expected_contexts(candidates)
        abstract_objects = [item["_abstract_text"] for item in expected.values()]
        self.assertEqual(len(abstract_objects), 1000)
        self.assertTrue(
            all(value is abstract_objects[0] for value in abstract_objects[1:])
        )

    def test_first_and_second_prompts_include_the_complete_abstract(self):
        candidates = candidate()
        tail_marker = "TAIL_EVIDENCE_AFTER_THE_OLD_LIMIT"
        candidates["articles"][0]["abstract"] = "x" * 20000 + tail_marker
        expected = screening.expected_contexts(candidates)

        first_prompt = screening._first_prompt(candidates["articles"], expected)
        second_prompt = screening._second_prompt(candidates["articles"], expected)

        self.assertIn(tail_marker, first_prompt)
        self.assertIn(tail_marker, second_prompt)

    def test_zero_candidates_still_writes_complete_stage_packets(self):
        candidates = {
            "schema_version": 1,
            "publication_date_start": "2026-07-01",
            "publication_date_end": "2026-07-31",
            "articles": [],
        }
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "run"
            reports = Path(temporary) / "reports"
            monthly.save_json(output / "candidates.json", candidates)
            monthly.first_screen(output)
            monthly.second_screen(output)
            monthly.full_text_review(output)
            final = monthly.finalize_evidence(output, reports)
            deepseek_final_exists = (output / "deepseek_final_screening.json").exists()
            expected_files = [
                f"{track}_{stage}.json"
                for track in screening.DEFAULT_ACTIVE_TRACK_NAMES
                for stage in ("first_screen", "second_screen", "full_text_review")
            ]
            for filename in expected_files:
                packet = json.loads((output / filename).read_text())
                self.assertEqual(packet["results"], [], filename)
                self.assertIn("input_digest", packet, filename)
            validation = json.loads((output / "validation_status.json").read_text())
            discrepancies = json.loads((output / "discrepancies.json").read_text())

        self.assertEqual(final["canonical_track"], "chatgpt")
        self.assertEqual(final["validation_status"], "pending_gateway_enablement")
        self.assertEqual(final["results"], [])
        self.assertEqual(validation["active_tracks"], ["chatgpt"])
        self.assertEqual(
            validation["validation"]["status"], "pending_gateway_enablement"
        )
        self.assertEqual(discrepancies["compared_contexts"], 0)
        self.assertEqual(discrepancies["pending_contexts"], 0)
        self.assertFalse(deepseek_final_exists)

    def test_default_run_constructs_and_calls_only_chatgpt(self):
        cid = "123|Tomato|Prostate cancer"
        gpt_api = FakeResponses(
            [
                {
                    "results": [
                        {
                            "context_id": cid,
                            "decision": "PASS",
                            "reason": "The study may report relevant incidence evidence.",
                        }
                    ]
                },
                {
                    "results": [
                        {
                            "context_id": cid,
                            "eligibility": "INCLUDE",
                            "exclusion_code": None,
                            "reason": "The cohort evaluates incident prostate cancer.",
                            "extraction": extraction(),
                            "jbi": jbi_answers(yes=6),
                        }
                    ]
                },
            ]
        )
        configured_names = []

        def configure(name, _root):
            configured_names.append(name)
            if name == "deepseek":
                raise AssertionError("DeepSeek must not be configured")
            return screening.TrackRuntime(
                "chatgpt",
                SimpleNamespace(responses=gpt_api),
                screening.CHATGPT_FIRST_MODEL,
                screening.CHATGPT_SECOND_MODEL,
                screening.CHATGPT_FULL_TEXT_MODEL,
                "responses",
            )

        with tempfile.TemporaryDirectory() as temporary, patch.object(
            monthly.dual_screening, "configure_runtime", side_effect=configure
        ):
            output = Path(temporary) / "run"
            reports = Path(temporary) / "reports"
            monthly.save_json(output / "candidates.json", candidate())
            monthly.first_screen(output)
            monthly.second_screen(output)
            monthly.full_text_review(output)
            final = monthly.finalize_evidence(output, reports)
            deepseek_final_exists = (output / "deepseek_final_screening.json").exists()

        self.assertEqual(configured_names, ["chatgpt", "chatgpt"])
        self.assertEqual(len(gpt_api.calls), 2)
        self.assertEqual(
            [call["model"] for call in gpt_api.calls],
            ["gpt-5.6-luna", "gpt-5.6-sol"],
        )
        self.assertEqual(final["validation_status"], "pending_gateway_enablement")
        self.assertFalse(deepseek_final_exists)

    def test_all_first_screen_failures_still_finalize_complete_empty_later_stages(self):
        cid = "123|Tomato|Prostate cancer"
        first_failure = {
            "results": [
                {
                    "context_id": cid,
                    "decision": "FAIL",
                    "reason": "The exposure is only incidental.",
                }
            ]
        }
        configured, gpt_api, deepseek_api = runtimes(
            [first_failure], [first_failure]
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "run"
            reports = Path(temporary) / "reports"
            monthly.save_json(output / "candidates.json", candidate())
            monthly.first_screen(output, runtimes=configured)
            monthly.second_screen(output)
            monthly.full_text_review(output)
            final = monthly.finalize_evidence(output, reports)
            exclusions = json.loads((output / "exclusions.json").read_text())

            for track in screening.TRACK_NAMES:
                second = json.loads((output / f"{track}_second_screen.json").read_text())
                full_text = json.loads(
                    (output / f"{track}_full_text_review.json").read_text()
                )
                self.assertEqual(second["results"], [], track)
                self.assertEqual(full_text["results"], [], track)

        self.assertEqual(final["counts"], {"EXCLUDE": 1})
        self.assertEqual(final["results"][0]["screen_layer"], "first")
        self.assertEqual(
            exclusions["records"],
            [
                {
                    "context_id": cid,
                    "pmid": "123",
                    "pmcid": "",
                    "exposure": "Tomato",
                    "cancer": "Prostate cancer",
                    "published_date": "2026-07-15",
                    "screen_layer": "first",
                    "exclusion_code": "S1-NOT-DIRECT",
                    "reason": "The exposure is only incidental.",
                }
            ],
        )
        self.assertEqual(len(gpt_api.calls), 1)
        self.assertEqual(len(deepseek_api.calls), 1)

    def test_pmc_fetch_failure_is_recorded_without_model_call(self):
        packet = {
            "results": [
                {
                    "context_id": "123|Tomato|Prostate cancer",
                    "pmid": "123",
                    "pmcid": "PMC123",
                    "eligibility": "INCLUDE",
                    "needs_full_text": True,
                    "full_text_eligible": True,
                }
            ]
        }

        def failing_fetch(_):
            raise OSError("temporary NCBI failure")

        with tempfile.TemporaryDirectory() as temporary:
            sources, requests = screening.prepare_full_text_sources(
                Path(temporary), [packet], failing_fetch, lambda raw: raw.decode()
            )
        self.assertEqual(requests, 1)
        self.assertEqual(sources["PMC123"]["status"], "fetch_failed")
        self.assertIn("OSError", sources["PMC123"]["error"])

    def test_prevalidated_pmc_source_bypasses_network_and_binds_receipt(self):
        packet = {
            "results": [
                {
                    "context_id": "123|Tomato|Prostate cancer",
                    "pmid": "123",
                    "pmcid": "PMC123",
                    "eligibility": "INCLUDE",
                    "needs_full_text": True,
                    "full_text_eligible": True,
                }
            ]
        }
        full_text = "Complete methods, results, and tables. " * 100

        def forbidden_fetch(_):
            raise AssertionError("prevalidated source must not be refetched")

        provenance = {
            "text": full_text,
            "source_format": "pmc_html",
            "source_route": "html",
            "raw_sha256": "a" * 64,
            "validation_digest": "b" * 64,
            "receipt_ledger_sha256": "c" * 64,
        }
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            sources, requests = screening.prepare_full_text_sources(
                output,
                [packet],
                forbidden_fetch,
                lambda raw: raw.decode(),
                prevalidated_sources={"PMC123": provenance},
            )
            status = json.loads((output / "pmc_source_status.json").read_text())
        self.assertEqual(requests, 0)
        self.assertEqual(sources["PMC123"]["status"], "full_text")
        self.assertTrue(sources["PMC123"]["prevalidated"])
        manifest = status["source_manifest"]["PMC123"]
        self.assertTrue(manifest["prevalidated"])
        self.assertEqual(manifest["source_format"], "pmc_html")
        self.assertEqual(manifest["raw_sha256"], "a" * 64)
        self.assertEqual(manifest["receipt_ledger_sha256"], "c" * 64)

    def test_prevalidated_exact_pdf_route_is_accepted_atomically(self):
        packet = {
            "results": [
                {
                    "context_id": "14720329|Genistein|Prostate cancer",
                    "pmid": "14720329",
                    "pmcid": "PMC11160038",
                    "eligibility": "INCLUDE",
                    "needs_full_text": True,
                    "full_text_eligible": True,
                }
            ]
        }
        provenance = {
            "text": "Complete PDF methods, results, and discussion. " * 100,
            "source_format": "pmc_pdf",
            "source_route": "pdf",
            "raw_sha256": "a" * 64,
            "validation_digest": "b" * 64,
            "receipt_ledger_sha256": "c" * 64,
        }
        fetcher = Mock(side_effect=AssertionError("sealed PDF must not be refetched"))
        with tempfile.TemporaryDirectory() as temporary:
            sources, requests = screening.prepare_full_text_sources(
                Path(temporary),
                [packet],
                fetcher,
                lambda raw: raw.decode(),
                prevalidated_sources={"PMC11160038": provenance},
                required_prevalidated_pmcids={"PMC11160038"},
            )
        self.assertEqual(requests, 0)
        self.assertEqual(sources["PMC11160038"]["source_format"], "pmc_pdf")
        self.assertEqual(sources["PMC11160038"]["source_route"], "pdf")
        fetcher.assert_not_called()

    def test_required_prevalidated_source_cannot_fall_back_to_cache_or_fetch(self):
        context = {
            "context_id": "123|Tomato|Prostate cancer",
            "pmid": "123",
            "pmcid": "PMC123",
            "eligibility": "INCLUDE",
            "extraction": screening._normalise_extraction(extraction()),
            "jbi": screening._strict_jbi(jbi_answers(yes=5)),
        }
        packet = {"results": [context]}
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            full_text = output / "full_text"
            full_text.mkdir()
            (full_text / "PMC123.txt").write_text("cached generic text " * 200)
            fetcher = Mock(side_effect=AssertionError("generic fetch must not run"))
            with self.assertRaisesRegex(
                screening.ScreeningValidationError,
                "required before generic retrieval",
            ):
                screening.prepare_full_text_sources(
                    output,
                    [packet],
                    fetcher,
                    lambda raw: raw.decode(),
                    required_prevalidated_pmcids={"PMC123"},
                )
            fetcher.assert_not_called()

    def test_prevalidated_source_requires_official_route_format_and_hashes(self):
        context = {
            "context_id": "123|Tomato|Prostate cancer",
            "pmid": "123",
            "pmcid": "PMC123",
            "eligibility": "INCLUDE",
            "extraction": screening._normalise_extraction(extraction()),
            "jbi": screening._strict_jbi(jbi_answers(yes=5)),
        }
        packet = {"results": [context]}
        base = {
            "text": "complete source text " * 200,
            "source_format": "pmc_html",
            "source_route": "html",
            "raw_sha256": "a" * 64,
            "validation_digest": "b" * 64,
            "receipt_ledger_sha256": "c" * 64,
        }
        invalid_records = [
            {**base, "source_format": "not_official", "source_route": "invented"},
            {**base, "raw_sha256": "x", "validation_digest": "y"},
        ]
        for invalid in invalid_records:
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as temporary:
                fetcher = Mock(side_effect=AssertionError("generic fetch must not run"))
                with self.assertRaises(screening.ScreeningValidationError):
                    screening.prepare_full_text_sources(
                        Path(temporary),
                        [packet],
                        fetcher,
                        lambda raw: raw.decode(),
                        prevalidated_sources={"PMC123": invalid},
                        required_prevalidated_pmcids={"PMC123"},
                    )
                fetcher.assert_not_called()

    def test_incomplete_gated_pmc_sources_block_without_terminal_packet(self):
        context = {
            "context_id": "123|Tomato|Prostate cancer",
            "pmid": "123",
            "pmcid": "PMC123",
            "title": "Example",
            "exposure": "Tomato",
            "cancer": "Prostate cancer",
            "eligibility": "INCLUDE",
            # A stored flag cannot disable the recomputed Fair-JBI gate.
            "needs_full_text": False,
            "extraction": screening._normalise_extraction(extraction()),
            "jbi": screening._strict_jbi(jbi_answers(yes=5)),
        }
        second_packet = {
            "schema_version": 2,
            "track": "chatgpt",
            "model": screening.CHATGPT_SECOND_MODEL,
            "protocol_version": screening.SCREENING_PROTOCOL_VERSION,
            "input_digest": "a" * 64,
            "results": [context],
        }
        configured, gpt_api, _deepseek_api = runtimes([], [])
        runtime = configured["chatgpt"]
        for status, text, error in (
            ("partial_record", "front matter", ""),
            ("fetch_failed", "", "RuntimeError: fetch failed"),
        ):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as temporary:
                output = Path(temporary)
                monthly.save_json(
                    output / "chatgpt_full_text_review.json", {"stale": True}
                )
                with self.assertRaisesRegex(
                    screening.ScreeningValidationError,
                    "complete verified PMC full text",
                ):
                    screening.run_full_text_track(
                        output,
                        second_packet,
                        {
                            "PMC123": {
                                "status": status,
                                "text": text,
                                "error": error,
                            }
                        },
                        runtime,
                    )
                self.assertFalse(
                    (output / "chatgpt_full_text_review.json").exists()
                )
                progress = json.loads(
                    (
                        output / "chatgpt_full_text_review_progress.json"
                    ).read_text(encoding="utf-8")
                )
                self.assertEqual(
                    progress["status"], "blocked_incomplete_pmc_source"
                )
                self.assertEqual(progress["source_failures"][0]["status"], status)
                self.assertEqual(progress["results_by_context"], {})
        self.assertEqual(gpt_api.calls, [])

    def test_no_pmcid_context_remains_sol_finalized_outside_r3(self):
        context = {
            "context_id": "123|Tomato|Prostate cancer",
            "pmid": "123",
            "pmcid": "",
            "title": "Example",
            "exposure": "Tomato",
            "cancer": "Prostate cancer",
            "eligibility": "INCLUDE",
            "needs_full_text": True,
            "extraction": screening._normalise_extraction(extraction()),
            "jbi": screening._strict_jbi(jbi_answers(yes=5)),
        }
        self.assertFalse(screening.is_full_text_candidate(context))
        second_packet = {
            "schema_version": 2,
            "track": "chatgpt",
            "model": screening.CHATGPT_SECOND_MODEL,
            "protocol_version": screening.SCREENING_PROTOCOL_VERSION,
            "input_digest": "a" * 64,
            "results": [context],
        }
        configured, gpt_api, _deepseek_api = runtimes([], [])
        with tempfile.TemporaryDirectory() as temporary:
            packet = screening.run_full_text_track(
                Path(temporary),
                second_packet,
                {},
                configured["chatgpt"],
            )
        self.assertEqual(packet["contexts"], 0)
        self.assertEqual(packet["results"], [])
        self.assertEqual(packet["usage"]["calls"], 0)
        self.assertEqual(gpt_api.calls, [])

    def test_ordinary_apply_rejects_tampered_gated_luna_result(self):
        candidates = candidate()
        candidates["articles"][0]["pmcid"] = "PMC123"
        cid = "123|Tomato|Prostate cancer"
        first = {
            "schema_version": 2,
            "track": "chatgpt",
            "model": screening.CHATGPT_FIRST_MODEL,
            "protocol_version": screening.FIRST_SCREEN_PROTOCOL_VERSION,
            "input_digest": screening.first_input_digest(
                candidates, screening.CHATGPT_FIRST_MODEL
            ),
            "results": [
                {
                    "context_id": cid,
                    "decision": "PASS",
                    "reason": "The context is directly relevant.",
                }
            ],
        }
        expected = screening.expected_contexts(candidates)[cid]
        second_item = {
            **expected,
            "eligibility": "INCLUDE",
            "exclusion_code": None,
            "reason": "The abstract evidence is eligible.",
            "extraction": screening._normalise_extraction(extraction(cases=None)),
            "jbi": screening._strict_jbi(jbi_answers(yes=5)),
        }
        second = {
            "schema_version": 2,
            "track": "chatgpt",
            "model": screening.CHATGPT_SECOND_MODEL,
            "protocol_version": screening.SCREENING_PROTOCOL_VERSION,
            "source_first_model": first["model"],
            "source_first_input_digest": first["input_digest"],
            "input_digest": screening.second_input_digest(
                candidates, first, screening.CHATGPT_SECOND_MODEL
            ),
            "results": [second_item],
        }
        recovered = {
            field: None
            for field in screening.EXTRACTION_FIELDS
            if field
            not in {
                "exposure_subtype",
                "exposure_measurement_type",
                "needs_inversion",
                "exposure_classification_ambiguous",
                "wald_inputs_same_estimate",
            }
        }
        recovered.update(
            {
                "cases": 140,
                "exposure_subtype": "mixed_or_unclear",
                "exposure_measurement_type": "unclear",
                "exposure_classification_ambiguous": False,
                "wald_inputs_same_estimate": False,
                "needs_inversion": False,
                "evidence": {field: None for field in screening.EVIDENCE_FIELDS},
            }
        )
        recovered["evidence"]["cases"] = evidence_entry(
            "A total of 140 incident prostate cancers were documented.",
            source="full_text",
            url="https://pmc.ncbi.nlm.nih.gov/articles/PMC123/",
        )
        full_payload = {
            "results": [
                {
                    "context_id": cid,
                    "status": "INCLUDE",
                    "exclusion_code": None,
                    "reason": "Luna completed the full-text appraisal.",
                    "extraction": recovered,
                    "jbi": jbi_answers(yes=6),
                }
            ]
        }
        configured, _gpt_api, _deepseek_api = runtimes([full_payload], [])
        expected_models = {
            "first": screening.CHATGPT_FIRST_MODEL,
            "second": screening.CHATGPT_SECOND_MODEL,
            "full_text": screening.CHATGPT_FULL_TEXT_MODEL,
        }
        full_text_source = (
            "Complete PMC methods and results. " * 80
            + " A total of 140 incident prostate cancers were documented."
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            full = screening.run_full_text_track(
                output,
                second,
                {
                    "PMC123": {
                        "status": "full_text",
                        "text": full_text_source,
                        "error": "",
                    }
                },
                configured["chatgpt"],
            )
            lineage = screening.validate_track_lineage(
                candidates,
                first,
                second,
                full,
                "chatgpt",
                expected_models,
            )
            final = screening.finalize_track(
                candidates, first, second, full, "chatgpt"
            )
            final = monthly.apply_reclassification_wording_boundaries(
                candidates, final
            )
            for item in final["results"]:
                item["direct_exposure"] = item["exposure"]
                item["inherited_exposures"] = monthly.inherited_exposures(
                    item["exposure"]
                )
            final.update(lineage)
            final["canonical_track"] = "chatgpt"
            full["results"][0]["third_round_status"] = "UNRESOLVED_SOURCE"
            for name, packet in (
                ("candidates.json", candidates),
                ("chatgpt_first_screen.json", first),
                ("chatgpt_second_screen.json", second),
                ("chatgpt_full_text_review.json", full),
                ("final_screening.json", final),
            ):
                monthly.save_json(output / name, packet)
            with self.assertRaisesRegex(RuntimeError, "integrity seal"):
                monthly.apply_to_saved_results(output)
            self.assertFalse((output / "applied_changes.json").exists())

    def test_luna_full_text_can_recover_missing_cases_and_upgrade_fair_jbi(self):
        base_extraction = screening._normalise_extraction(extraction(cases=None))
        context = {
            "context_id": "123|Tomato|Prostate cancer",
            "pmid": "123",
            "pmcid": "PMC123",
            "published_date": "2026-07-15",
            "title": "Example",
            "authors": ["Example A"],
            "journal": "Journal",
            "pubmed_url": "https://pubmed.ncbi.nlm.nih.gov/123/",
            "exposure": "Tomato",
            "cancer": "Prostate cancer",
            "outcome": "Incidence",
            "eligibility": "INCLUDE",
            "exclusion_code": None,
            "reason": "The article is eligible but the case count is missing.",
            "missing_key_fields": ["cases"],
            "needs_full_text": True,
            "extraction": base_extraction,
            "jbi": screening._strict_jbi(jbi_answers(yes=5)),
        }
        recovered = {
            field: None
            for field in screening.EXTRACTION_FIELDS
            if field not in {
                "exposure_subtype", "exposure_measurement_type", "needs_inversion",
                "exposure_classification_ambiguous", "wald_inputs_same_estimate",
            }
        }
        recovered.update(
            {
                "cases": 140,
                "exposure_subtype": "mixed_or_unclear",
                "exposure_measurement_type": "unclear",
                "exposure_classification_ambiguous": False,
                "wald_inputs_same_estimate": False,
                "needs_inversion": False,
                "evidence": {field: None for field in screening.EVIDENCE_FIELDS},
            }
        )
        recovered["evidence"]["cases"] = evidence_entry(
            "A total of 140 incident prostate cancers were documented.",
            source="full_text",
            url="https://pmc.ncbi.nlm.nih.gov/articles/PMC123/",
        )
        payload = {
            "results": [
                {
                    "context_id": context["context_id"],
                    "status": "INCLUDE",
                    "exclusion_code": None,
                    "reason": "The full text supplies the missing case count and adequate methods.",
                    "extraction": recovered,
                    "jbi": jbi_answers(yes=6),
                }
            ]
        }
        fake_api = FakeResponses([OSError("Connection error"), payload])
        runtime = screening.TrackRuntime(
            "chatgpt",
            SimpleNamespace(responses=fake_api),
            screening.CHATGPT_FIRST_MODEL,
            screening.CHATGPT_SECOND_MODEL,
            screening.CHATGPT_FULL_TEXT_MODEL,
            "responses",
        )
        second_packet = {
            "schema_version": 2,
            "track": "chatgpt",
            "model": screening.CHATGPT_SECOND_MODEL,
            "protocol_version": screening.SCREENING_PROTOCOL_VERSION,
            "input_digest": "a" * 64,
            "results": [context],
        }
        full_text = (
            "x" * 180001
            + " A total of 140 incident prostate cancers were documented."
        )
        sources = {
            "PMC123": {
                "status": "full_text",
                "text": full_text,
                "error": "",
            }
        }
        with tempfile.TemporaryDirectory() as temporary, patch.object(
            screening.time, "sleep", return_value=None
        ):
            output = Path(temporary)
            result = screening.run_full_text_track(
                output, second_packet, sources, runtime
            )
            ledger = json.loads(
                (output / "screening_problem_ledger.json").read_text(encoding="utf-8")
            )

        self.assertEqual(len(fake_api.calls), 2)
        self.assertEqual(fake_api.calls[0]["model"], "gpt-5.6-luna")
        self.assertEqual(ledger["pending_count"], 0)
        self.assertEqual(
            [item["event"] for item in ledger["events"]],
            ["deferred", "resolved"],
        )
        self.assertEqual(result["results"][0]["full_text_status"], "INCLUDE_META")
        self.assertEqual(result["results"][0]["extraction"]["cases"], 140)
        self.assertEqual(result["results"][0]["jbi"]["grade"], "Moderate")
        self.assertEqual(result["results"][0]["extraction"]["exposure_subtype"], "whole_food")
        self.assertIn(
            "A total of 140 incident prostate cancers were documented.",
            fake_api.calls[0]["input"],
        )
        self.assertEqual(
            result["results"][0]["full_text_characters_reviewed"],
            len(full_text),
        )

    def test_nonforce_rerun_reuses_valid_full_text_packets_without_refetch(self):
        context = {
            "context_id": "123|Tomato|Prostate cancer",
            "pmid": "123",
            "pmcid": "PMC123",
            "published_date": "2026-07-15",
            "title": "Example",
            "authors": ["Example A"],
            "journal": "Journal",
            "pubmed_url": "https://pubmed.ncbi.nlm.nih.gov/123/",
            "exposure": "Tomato",
            "cancer": "Prostate cancer",
            "outcome": "Incidence",
            "eligibility": "INCLUDE",
            "exclusion_code": None,
            "reason": "The case count is missing from the abstract.",
            "missing_key_fields": ["cases"],
            "needs_full_text": True,
            "extraction": screening._normalise_extraction(extraction(cases=None)),
            "jbi": screening._strict_jbi(jbi_answers(yes=5)),
        }
        recovered = {
            field: None
            for field in screening.EXTRACTION_FIELDS
            if field not in {
                "exposure_subtype", "exposure_measurement_type", "needs_inversion",
                "exposure_classification_ambiguous", "wald_inputs_same_estimate",
            }
        }
        recovered.update(
            {
                "cases": 140,
                "exposure_subtype": "mixed_or_unclear",
                "exposure_measurement_type": "unclear",
                "exposure_classification_ambiguous": False,
                "wald_inputs_same_estimate": False,
                "needs_inversion": False,
                "evidence": {field: None for field in screening.EVIDENCE_FIELDS},
            }
        )
        recovered["evidence"]["cases"] = evidence_entry(
            "A total of 140 incident prostate cancers were documented.",
            source="full_text",
            url="https://pmc.ncbi.nlm.nih.gov/articles/PMC123/",
        )
        full_payload = {
            "results": [
                {
                    "context_id": context["context_id"],
                    "status": "INCLUDE",
                    "exclusion_code": None,
                    "reason": "The full text supplies the missing case count.",
                    "extraction": recovered,
                    "jbi": jbi_answers(yes=6),
                }
            ]
        }
        configured, gpt_api, deepseek_api = runtimes([full_payload], [full_payload])
        full_text = (
            "Methods and results. " * 150
            + "A total of 140 incident prostate cancers were documented."
        )
        self.assertGreaterEqual(len(full_text), 2000)
        sources = {"PMC123": {"status": "full_text", "text": full_text, "error": ""}}
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "run"
            for name in screening.TRACK_NAMES:
                second_packet = {
                    "schema_version": 2,
                    "created_at": "2026-08-01T00:00:00+00:00",
                    "track": name,
                    "model": configured[name].second_model,
                    "protocol_version": screening.SCREENING_PROTOCOL_VERSION,
                    "input_digest": ("a" if name == "chatgpt" else "b") * 64,
                    "results": [context],
                }
                monthly.save_json(output / f"{name}_second_screen.json", second_packet)
                screening.run_full_text_track(
                    output,
                    second_packet,
                    sources,
                    configured[name],
                )
            stale_record = {
                "unit_key": screening._problem_unit_key(
                    "chatgpt",
                    "full_text",
                    [context["context_id"]],
                ),
                "track": "chatgpt",
                "stage": "full_text",
                "context_ids": [context["context_id"]],
                "location": "PMCID PMC123",
            }
            screening._write_problem_event(output, stale_record, "deferred")
            self.assertFalse(
                (output / "chatgpt_full_text_review_progress.json").exists()
            )
            before = {
                name: (output / f"{name}_full_text_review.json").read_text()
                for name in screening.TRACK_NAMES
            }
            fetch_calls = []

            def outage_fetch(pmcid):
                fetch_calls.append(pmcid)
                raise OSError("simulated NCBI outage")

            resumed = monthly.full_text_review(
                output,
                runtimes=configured,
                fetcher=outage_fetch,
                parser=lambda raw: raw.decode(),
            )
            after = {
                name: (output / f"{name}_full_text_review.json").read_text()
                for name in screening.TRACK_NAMES
            }
            ledger = json.loads(
                (output / "screening_problem_ledger.json").read_text(
                    encoding="utf-8"
                )
            )

        self.assertEqual(fetch_calls, [])
        self.assertEqual(before, after)
        self.assertEqual(resumed["reused_tracks"], ["chatgpt", "deepseek"])
        self.assertEqual(resumed["ncbi_requests"], 0)
        self.assertEqual(resumed["results"][0]["extraction"]["cases"], 140)
        self.assertEqual(len(gpt_api.calls), 1)
        self.assertEqual(len(deepseek_api.calls), 1)
        self.assertEqual(ledger["pending_count"], 0)
        self.assertEqual(
            [item["event"] for item in ledger["events"]],
            ["deferred", "resolved"],
        )

    def test_wrapper_invalidates_reuse_for_added_and_changed_manual_adjudications(self):
        context_id = "123|Tomato|Prostate cancer"
        context = {
            "context_id": context_id,
            "pmid": "123",
            "pmcid": "PMC123",
            "title": "Example",
            "exposure": "Tomato",
            "cancer": "Prostate cancer",
            "eligibility": "INCLUDE",
            "needs_full_text": True,
            "missing_key_fields": [],
            "extraction": screening._normalise_extraction(extraction()),
            "jbi": screening._strict_jbi(jbi_answers(yes=5)),
        }
        preserved_context_id = "123|Calcium|Prostate cancer"
        preserved_context = {
            **context,
            "context_id": preserved_context_id,
            "exposure": "Calcium",
        }
        luna_extraction = {
            field: None
            for field in screening.EXTRACTION_FIELDS
            if field
            not in {
                "exposure_subtype",
                "exposure_measurement_type",
                "needs_inversion",
                "exposure_classification_ambiguous",
                "wald_inputs_same_estimate",
            }
        }
        luna_extraction.update(
            {
                "cases": 132,
                "exposure_subtype": "mixed_or_unclear",
                "exposure_measurement_type": "unclear",
                "exposure_classification_ambiguous": False,
                "wald_inputs_same_estimate": False,
                "needs_inversion": False,
                "evidence": {field: None for field in screening.EVIDENCE_FIELDS},
            }
        )
        luna_extraction["evidence"]["cases"] = evidence_entry(
            "During follow-up, 132 prostate cancers occurred.",
            source="full_text",
            url="https://pmc.ncbi.nlm.nih.gov/articles/PMC123/",
        )
        def luna_payload_for(*items):
            return {
                "results": [
                    {
                        "context_id": item["context_id"],
                        "status": "INCLUDE",
                        "exclusion_code": None,
                        "reason": "Luna completed the full-text appraisal.",
                        "extraction": copy.deepcopy(luna_extraction),
                        "jbi": jbi_answers(yes=5),
                    }
                    for item in items
                ]
            }
        configured, gpt_api, _deepseek_api = runtimes(
            [
                luna_payload_for(context),
                luna_payload_for(context, preserved_context),
                luna_payload_for(context),
            ],
            [],
        )
        runtime = configured["chatgpt"]
        second_packet = {
            "schema_version": 2,
            "created_at": "2026-08-01T00:00:00+00:00",
            "track": "chatgpt",
            "model": runtime.second_model,
            "protocol_version": screening.SCREENING_PROTOCOL_VERSION,
            "input_digest": "a" * 64,
            "results": [context, preserved_context],
        }
        full_text = (
            "Complete article methods and results. " * 80
            + " During follow-up, 132 prostate cancers occurred."
        )
        sources = {
            "PMC123": {"status": "full_text", "text": full_text, "error": ""}
        }
        source_manifest = screening.full_text_source_manifest(sources, {"PMC123"})
        existing_result = {
            **context,
            "final_status": "ELIGIBLE_NOT_POOLABLE",
            "full_text_status": "ELIGIBLE_NOT_POOLABLE",
            "reason": "The Fair appraisal requires further review.",
            "invalid_key_fields": screening.invalid_key_fields(
                context["extraction"]
            ),
            "pmc_source_status": "full_text",
            "full_text_characters_reviewed": len(full_text),
            "pmc_source_sha256": source_manifest["PMC123"]["sha256"],
            "third_round_status": "COMPLETED",
            "third_round_model": runtime.full_text_model,
        }
        preserved_result = {
            **existing_result,
            **preserved_context,
            "reason": "The existing non-manual result remains valid.",
        }
        existing_packet = {
            "schema_version": 2,
            "created_at": "2026-08-01T00:00:00+00:00",
            "track": "chatgpt",
            "model": runtime.full_text_model,
            "protocol_version": screening.SCREENING_PROTOCOL_VERSION,
            "input_digest": screening.full_text_input_digest(
                second_packet,
                runtime.full_text_model,
                source_manifest,
            ),
            "source_second_model": second_packet["model"],
            "source_second_input_digest": second_packet["input_digest"],
            "source_manifest": source_manifest,
            "source_manifest_digest": screening.stable_json_digest(
                source_manifest
            ),
            "contexts": 2,
            "status_counts": {"ELIGIBLE_NOT_POOLABLE": 2},
            "manual_full_text_adjudications": 0,
            "manual_full_text_adjudications_digest": None,
            "usage": {
                **screening.empty_usage(runtime.full_text_model),
                "calls": 1,
            },
            "results": [existing_result, preserved_result],
        }

        def manual_packet(recorded_at, reason):
            return {
                "schema_version": 1,
                "recorded_at": recorded_at,
                "adjudications": [
                    {
                        "context_id": context_id,
                        "full_text_status": "EXCLUDE",
                        "exclusion_code": "S2-NO-TARGET-ESTIMATE",
                        "reason": reason,
                    }
                ],
            }

        fetch_calls = []

        def fetcher(pmcid):
            fetch_calls.append(pmcid)
            return b"<article/>"

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            monthly.save_json(output / "chatgpt_second_screen.json", second_packet)
            monthly.save_json(
                output / "chatgpt_full_text_review.json", existing_packet
            )
            monthly.save_json(
                output / screening.FULL_TEXT_MANUAL_ADJUDICATIONS_FILENAME,
                manual_packet(
                    "2026-08-21T01:20:00+08:00",
                    "The full text lacks a target ratio estimate.",
                ),
            )
            first = monthly.full_text_review(
                output,
                runtimes={"chatgpt": runtime},
                fetcher=fetcher,
                parser=lambda _raw: full_text,
            )
            first_digest = first["input_digest"]
            legacy_packet = json.loads(
                (output / "chatgpt_full_text_review.json").read_text(
                    encoding="utf-8"
                )
            )
            legacy_packet.pop("manual_full_text_adjudications")
            legacy_packet.pop("manual_full_text_adjudications_digest")
            legacy_packet.pop("packet_seal_version", None)
            legacy_packet.pop("packet_sha256", None)
            legacy_packet["input_digest"] = existing_packet["input_digest"]
            monthly.save_json(
                output / "chatgpt_full_text_review.json",
                legacy_packet,
            )
            unchanged_legacy = monthly.full_text_review(
                output,
                runtimes={"chatgpt": runtime},
                fetcher=fetcher,
                parser=lambda _raw: full_text,
            )
            monthly.save_json(
                output / screening.FULL_TEXT_MANUAL_ADJUDICATIONS_FILENAME,
                manual_packet(
                    "2026-08-22T01:20:00+08:00",
                    "The adjudicated full text confirms no target ratio estimate.",
                ),
            )
            second = monthly.full_text_review(
                output,
                runtimes={"chatgpt": runtime},
                fetcher=fetcher,
                parser=lambda _raw: full_text,
            )

        self.assertEqual(first["reused_tracks"], [])
        self.assertEqual(unchanged_legacy["reused_tracks"], [])
        self.assertEqual(second["reused_tracks"], [])
        self.assertEqual(first["manual_full_text_adjudications"], 1)
        self.assertEqual(second["manual_full_text_adjudications"], 1)
        first_results = {item["context_id"]: item for item in first["results"]}
        second_results = {item["context_id"]: item for item in second["results"]}
        self.assertEqual(first_results[context_id]["final_status"], "EXCLUDE")
        self.assertEqual(
            first_results[preserved_context_id]["reason"],
            "The existing non-manual result remains valid.",
        )
        self.assertEqual(
            second_results[context_id]["reason"],
            "The adjudicated full text confirms no target ratio estimate.",
        )
        self.assertNotEqual(existing_packet["input_digest"], first_digest)
        self.assertNotEqual(first_digest, second["input_digest"])
        self.assertEqual(fetch_calls, ["PMC123", "PMC123", "PMC123"])
        self.assertEqual(len(gpt_api.calls), 3)

    def test_related_tomato_subtypes_are_retained_without_automatic_pooling(self):
        predisposed = screening.apply_whole_food_subtype_disposition(
            {
                "exposure": "Tomato",
                "final_status": "INCLUDE_META",
                "full_text_status": "INCLUDE_META",
                "reason": "The component evidence is otherwise poolable.",
                "extraction": {"exposure_subtype": "dietary_component"},
            }
        )
        self.assertEqual(predisposed["final_status"], "ELIGIBLE_SUBTYPE_REVIEW")

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            monthly.save_json(output / "candidates.json", candidate())
            monthly.save_json(
                output / "final_screening.json",
                {
                    "canonical_track": "chatgpt",
                    "results": [
                        {
                            "context_id": "123|Tomato|Prostate cancer",
                            "pmid": "123",
                            "track": "chatgpt",
                            "exposure": "Tomato",
                            "cancer": "Prostate cancer",
                            "full_text_status": "ELIGIBLE_SUBTYPE_REVIEW",
                            "final_status": "ELIGIBLE_SUBTYPE_REVIEW",
                            "extraction": {"exposure_subtype": "human_biomarker"},
                        }
                    ],
                },
            )
            with patch.object(
                monthly, "_validate_current_chatgpt_lineage", return_value={}
            ):
                changes = monthly.apply_to_saved_results(output)
            review = json.loads((output / "exposure_subtype_review.json").read_text())

        self.assertEqual(changes["changes"], [])
        self.assertEqual(review["records"][0]["pmid"], "123")
        self.assertIn("not automatically pooled", review["reason"])

    def test_pepper_component_subtype_is_quarantined_before_final_artifacts(self):
        predisposed = screening.apply_whole_food_subtype_disposition(
            {
                "exposure": "Pepper (Capsicum)",
                "final_status": "INCLUDE_META",
                "full_text_status": "INCLUDE_META",
                "reason": "The component evidence is otherwise poolable.",
                "extraction": {
                    "exposure_subtype": "human_biomarker",
                    "exposure_measurement_type": "human_biospecimen",
                },
            }
        )

        self.assertEqual(predisposed["final_status"], "ELIGIBLE_SUBTYPE_REVIEW")
        self.assertEqual(predisposed["full_text_status"], "ELIGIBLE_SUBTYPE_REVIEW")
        self.assertIn("Pepper (Capsicum)", predisposed["reason"])

    def test_tomato_whole_food_label_conflicting_with_biomarker_is_quarantined_before_final(self):
        candidates = candidate()
        expected = screening.expected_contexts(candidates)
        cid, base = next(iter(expected.items()))
        raw_extraction = extraction()
        raw_extraction["comparison_type"] = "Highest versus lowest serum lycopene"
        raw_extraction["exposure_measurement_type"] = "human_biospecimen"
        raw_extraction["evidence"]["comparison"] = evidence_entry(
            "Highest versus lowest serum lycopene concentrations."
        )
        raw_extraction["evidence"]["exposure_measurement"] = evidence_entry(
            "Serum lycopene concentrations were measured in blood samples."
        )
        normalized = screening._normalise_extraction(raw_extraction)
        second_item = {
            **{
                key: value
                for key, value in base.items()
                if key != "protocol_exclusion" and not key.startswith("_")
            },
            "eligibility": "INCLUDE",
            "exclusion_code": None,
            "reason": "The study reports complete eligible evidence.",
            "missing_key_fields": [],
            "needs_full_text": False,
            "full_text_eligible": False,
            "extraction": normalized,
            "jbi": screening._strict_jbi(jbi_answers(yes=6)),
        }
        final = screening.finalize_track(
            candidates,
            {
                "results": [
                    {
                        "context_id": cid,
                        "decision": "PASS",
                        "reason": "The study is relevant.",
                    }
                ]
            },
            {"results": [second_item]},
            {"results": []},
            "chatgpt",
        )

        result = final["results"][0]
        self.assertEqual(result["final_status"], "ELIGIBLE_SUBTYPE_REVIEW")
        self.assertEqual(result["full_text_status"], "ELIGIBLE_SUBTYPE_REVIEW")
        self.assertIn(
            "whole_food_conflicts_with_human_biospecimen_measurement",
            result["subtype_review_reasons"],
        )
        self.assertNotEqual(result["reason"], result["screening_reason_before_subtype_guard"])

    def test_inversion_and_cvd_case_estimate_are_applied_in_saved_rows(self):
        inverted = extraction(cases=132)
        inverted.update(
            {
                "effect_size": 2.0,
                "ci_lower": 1.5,
                "ci_upper": 2.5,
                "needs_inversion": True,
            }
        )
        inverted["evidence"]["effect_size"] = evidence_entry(
            "The adjusted hazard ratio was 2.0."
        )
        inverted["evidence"]["confidence_interval"] = evidence_entry(
            "The 95% confidence interval was 1.5 to 2.5."
        )
        normalized = screening._normalise_extraction(inverted)
        item = {
            "pmid": "123",
            "pmcid": "PMC123",
            "published_date": "2026-07-15",
            "title": "Example",
            "authors": ["Example A"],
            "journal": "Journal",
            "pubmed_url": "https://pubmed.ncbi.nlm.nih.gov/123/",
            "cancer": "Cardiovascular disease",
            "extraction": normalized,
            "jbi": screening._strict_jbi(jbi_answers(yes=6)),
        }
        row = monthly.study_row(item)
        self.assertAlmostEqual(row["Effect Size"], 0.5)
        self.assertAlmostEqual(row["Lower CI"], 0.4)
        self.assertAlmostEqual(row["Upper CI"], 2 / 3)
        self.assertTrue(row["effect_inverted"])
        merged = screening._merge_extractions(
            normalized,
            {
                "comparison_type": None,
                "needs_inversion": False,
                "evidence": {},
            },
        )
        self.assertTrue(merged["needs_inversion"])

        no_cases = extraction(cases=None)
        no_cases_item = {**item, "extraction": screening._normalise_extraction(no_cases)}
        # The CSV omits an overall value for total CVD, so the protocol uses
        # the 50% male / 50% female estimate: (60.3 + 55.6) / 2 = 57.95%.
        self.assertEqual(monthly.study_row(no_cases_item)["Estimated Cases"], 580)

    def test_study_row_does_not_late_impute_p_value_from_ci(self):
        raw = extraction()
        raw["p_value"] = None
        raw["evidence"]["p_value"] = None
        raw["wald_inputs_same_estimate"] = False
        normalized = screening._normalise_extraction(raw)
        self.assertIsNone(normalized["p_value"])
        item = {
            "pmid": "123",
            "pmcid": "PMC123",
            "published_date": "2026-07-15",
            "title": "Example",
            "authors": ["Example A"],
            "journal": "Journal",
            "pubmed_url": "https://pubmed.ncbi.nlm.nih.gov/123/",
            "cancer": "Prostate cancer",
            "extraction": normalized,
            "jbi": screening._strict_jbi(jbi_answers(yes=6)),
        }

        with patch.object(
            monthly.meta_analysis,
            "p_value_from_effect_ci",
            side_effect=AssertionError("late p-value imputation is forbidden"),
        ) as late_imputation:
            row = monthly.study_row(item)

        self.assertIsNone(row["P Value"])
        late_imputation.assert_not_called()

    def test_all_exposure_slugs_match_monthly_and_web_contract(self):
        exposures = json.loads(monthly.EXPOSURES_FILE.read_text(encoding="utf-8"))
        for exposure in exposures:
            self.assertEqual(
                monthly.safe_context_part(exposure),
                webapp.safe_path_component(exposure),
                exposure,
            )

    def test_production_exposure_vocabulary_is_curated(self):
        exposures = json.loads(monthly.EXPOSURES_FILE.read_text(encoding="utf-8"))
        synonyms = json.loads(monthly.SYNONYMS_FILE.read_text(encoding="utf-8"))
        self.assertIn("Tomato", exposures)
        self.assertIn("Pepper (Capsicum)", exposures)
        self.assertIn("Ketogenic diet", exposures)
        self.assertNotIn("Capsicum", exposures)
        self.assertEqual(synonyms["Tomato"]["downstream"], "")
        self.assertNotIn("lycopene", monthly.exposure_terms()["Tomato"])
        self.assertIn("Solanum lycopersicum", synonyms["Tomato"]["core"])
        self.assertIn("Capsicum annuum", synonyms["Pepper (Capsicum)"]["core"])
        self.assertNotIn("black pepper", synonyms["Pepper (Capsicum)"]["core"].casefold())
        self.assertIn("modified Atkins diet", synonyms["Ketogenic diet"]["core"])

    def test_second_screen_concurrency_configuration_is_bounded_and_validated(self):
        with patch.dict(screening.os.environ, {}, clear=True):
            self.assertEqual(
                screening._second_screen_concurrency(),
                screening.DEFAULT_SECOND_SCREEN_CONCURRENCY,
            )
        for raw, expected in (
            ("1", 1),
            ("2", 2),
            ("3", 3),
            ("4", 4),
            ("5", 5),
            ("6", 6),
            ("7", 7),
            ("8", 8),
            (" 2 ", 2),
        ):
            with self.subTest(raw=raw), patch.dict(
                screening.os.environ,
                {"SECOND_SCREEN_CONCURRENCY": raw},
                clear=False,
            ):
                self.assertEqual(screening._second_screen_concurrency(), expected)
        for raw in ("", "0", "-1", "9", "2.0", "many"):
            with self.subTest(raw=raw), patch.dict(
                screening.os.environ,
                {"SECOND_SCREEN_CONCURRENCY": raw},
                clear=False,
            ), self.assertRaisesRegex(ValueError, "between 1 and 8"):
                screening._second_screen_concurrency()
        with self.assertRaisesRegex(ValueError, "between 1 and 8"):
            screening._second_screen_concurrency(True)
        with self.assertRaisesRegex(ValueError, "between 1 and 8"):
            screening._second_screen_concurrency(6.0)

    def test_r2_w6_w8_reverse_completion_preserves_prompts_packets_usage_and_locks(self):
        for workers in (6, 8):
            with self.subTest(workers=workers):
                candidates = r2_candidates_with_context_counts(
                    [1] * (workers * screening.SECOND_SCREEN_CONTEXTS_PER_CALL),
                    first_pmid=10_000 + workers * 100,
                )
                first_packet = completed_first_packet(candidates)
                expected_ids = list(screening.expected_contexts(candidates))
                first_context_order = expected_ids[
                    :: screening.SECOND_SCREEN_CONTEXTS_PER_CALL
                ]
                serial_api = PromptAwareConcurrentStageResponses("second")
                concurrent_api = ReverseReleaseR2Responses(first_context_order)
                original_save = screening.save_json
                write_guard = threading.Lock()
                active_writes = 0
                max_active_writes = 0

                def observed_save(path, data):
                    nonlocal active_writes, max_active_writes
                    with write_guard:
                        active_writes += 1
                        max_active_writes = max(max_active_writes, active_writes)
                    try:
                        time.sleep(0.002)
                        return original_save(path, data)
                    finally:
                        with write_guard:
                            active_writes -= 1

                fixed_time = "2026-09-03T00:00:00-04:00"
                with tempfile.TemporaryDirectory() as serial_temporary, tempfile.TemporaryDirectory() as concurrent_temporary:
                    serial_output = Path(serial_temporary)
                    concurrent_output = Path(concurrent_temporary)
                    with (
                        patch.object(screening, "utc_now", return_value=fixed_time),
                        patch.object(screening, "_update_cost_report"),
                    ):
                        serial_packet = screening.run_second_track(
                            serial_output,
                            candidates,
                            first_packet,
                            chatgpt_runtime(serial_api),
                            batch_size=screening.SECOND_SCREEN_CONTEXTS_PER_CALL,
                            concurrency=1,
                        )
                    with (
                        patch.object(
                            screening,
                            "save_json",
                            side_effect=observed_save,
                        ),
                        patch.object(screening, "utc_now", return_value=fixed_time),
                        patch.object(screening, "_update_cost_report"),
                    ):
                        concurrent_packet = screening.run_second_track(
                            concurrent_output,
                            candidates,
                            first_packet,
                            chatgpt_runtime(concurrent_api),
                            batch_size=screening.SECOND_SCREEN_CONTEXTS_PER_CALL,
                            concurrency=workers,
                        )
                    temporary_files = list(concurrent_output.rglob("*.tmp"))
                    problem_ledger_exists = (
                        concurrent_output / "screening_problem_ledger.json"
                    ).exists()

                serial_prompts = {
                    tuple(context_ids): call["input"].encode("utf-8")
                    for context_ids, call in zip(
                        serial_api.contexts_by_call,
                        serial_api.calls,
                    )
                }
                concurrent_prompts = {
                    tuple(context_ids): call["input"].encode("utf-8")
                    for context_ids, call in zip(
                        concurrent_api.contexts_by_call,
                        concurrent_api.calls,
                    )
                }
                self.assertEqual(concurrent_api.max_active, workers)
                self.assertEqual(
                    [
                        context_ids[0]
                        for context_ids in concurrent_api.completed_contexts_by_call
                    ],
                    list(reversed(first_context_order)),
                )
                self.assertTrue(
                    all(
                        len(context_ids)
                        == screening.SECOND_SCREEN_CONTEXTS_PER_CALL
                        for context_ids in concurrent_api.contexts_by_call
                    )
                )
                self.assertEqual(concurrent_prompts, serial_prompts)
                self.assertEqual(concurrent_packet, serial_packet)
                self.assertEqual(
                    json.dumps(
                        concurrent_packet,
                        ensure_ascii=False,
                        indent=2,
                    ).encode("utf-8"),
                    json.dumps(
                        serial_packet,
                        ensure_ascii=False,
                        indent=2,
                    ).encode("utf-8"),
                )
                self.assertEqual(concurrent_packet["usage"]["calls"], workers)
                self.assertEqual(
                    concurrent_packet["usage"]["input_tokens"],
                    workers * 10,
                )
                self.assertEqual(
                    concurrent_packet["usage"]["output_tokens"],
                    workers * 5,
                )
                self.assertEqual(max_active_writes, 1)
                self.assertEqual(temporary_files, [])
                self.assertFalse(problem_ledger_exists)

    def test_r2_w6_interrupt_seals_subchunks_and_resumes_without_recall(self):
        workers = 6
        candidates = r2_candidates_with_context_counts(
            [16] * workers,
            first_pmid=12_000,
        )
        expected_ids = list(screening.expected_contexts(candidates))
        context_groups = [
            expected_ids[index : index + 16]
            for index in range(0, len(expected_ids), 16)
        ]
        first_contexts = {group[0] for group in context_groups}
        completed_contexts = {
            context_id
            for group in context_groups
            for context_id in group[: screening.SECOND_SCREEN_CONTEXTS_PER_CALL]
        }
        remaining_groups = {
            tuple(group[screening.SECOND_SCREEN_CONTEXTS_PER_CALL :])
            for group in context_groups
        }
        first_packet = completed_first_packet(candidates)
        gate_stopped = threading.Event()
        interrupted_api = GateControlledR2Responses(
            gate_stopped,
            barrier_parties=workers,
            wait_first_contexts=first_contexts,
        )
        original_gate_stop = screening._ScreeningCallGate.stop
        original_future_result = screening.Future.result
        interrupt_lock = threading.Lock()
        interrupted = False

        def stop_and_release(gate):
            original_gate_stop(gate)
            gate_stopped.set()

        def interrupt_first_main_result(future, timeout=None):
            nonlocal interrupted
            should_interrupt = False
            if threading.current_thread() is threading.main_thread():
                with interrupt_lock:
                    if not interrupted:
                        interrupted = True
                        should_interrupt = True
            if should_interrupt:
                if not interrupted_api.initial_calls_started.wait(timeout=5):
                    raise AssertionError("all W6 R2 workers did not start")
                raise KeyboardInterrupt("main-thread W6 R2 interrupt")
            return original_future_result(future, timeout=timeout)

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(
                    screening._ScreeningCallGate,
                    "stop",
                    new=stop_and_release,
                ),
                patch.object(
                    screening.Future,
                    "result",
                    new=interrupt_first_main_result,
                ),
                patch.object(screening, "_update_cost_report"),
                patch("builtins.print"),
                self.assertRaisesRegex(KeyboardInterrupt, "W6 R2 interrupt"),
            ):
                screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(interrupted_api),
                    batch_size=1,
                    concurrency=workers,
                )
            state = json.loads(
                (output / "chatgpt_second_screen_progress.json").read_text()
            )
            shards = list(
                screening._screening_progress_root(
                    output,
                    "chatgpt",
                    "second",
                ).rglob("shard_*.json")
            )
            ledger_exists_before_resume = (
                output / "screening_problem_ledger.json"
            ).exists()
            resumed_api = PromptAwareConcurrentStageResponses(
                "second",
                barrier_parties=workers,
            )
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(resumed_api),
                    batch_size=1,
                    concurrency=workers,
                )
            temporary_files = list(output.rglob("*.tmp"))

        self.assertEqual(interrupted_api.max_active, workers)
        self.assertEqual(len(interrupted_api.calls), workers)
        self.assertTrue(
            all(
                len(context_ids) == screening.SECOND_SCREEN_CONTEXTS_PER_CALL
                for context_ids in interrupted_api.contexts_by_call
            )
        )
        self.assertEqual(state["completed_contexts"], workers * 8)
        self.assertEqual(state["usage"]["calls"], workers)
        self.assertEqual(state["usage"]["input_tokens"], workers * 10)
        self.assertEqual(state["usage"]["output_tokens"], workers * 5)
        self.assertEqual(len(shards), workers)
        self.assertFalse(ledger_exists_before_resume)
        self.assertEqual(resumed_api.max_active, workers)
        self.assertEqual(
            {tuple(context_ids) for context_ids in resumed_api.contexts_by_call},
            remaining_groups,
        )
        self.assertTrue(
            all(
                completed_contexts.isdisjoint(context_ids)
                for context_ids in resumed_api.contexts_by_call
            )
        )
        self.assertEqual(packet["usage"]["calls"], workers * 2)
        self.assertEqual(packet["usage"]["input_tokens"], workers * 20)
        self.assertEqual(packet["usage"]["output_tokens"], workers * 10)
        self.assertEqual(len(packet["results"]), workers * 16)
        self.assertEqual(temporary_files, [])

    def test_full_text_concurrency_configuration_is_bounded_and_validated(self):
        with patch.dict(screening.os.environ, {}, clear=True):
            self.assertEqual(
                screening._full_text_concurrency(),
                screening.DEFAULT_FULL_TEXT_CONCURRENCY,
            )
        for raw, expected in (("1", 1), ("2", 2), (" 2 ", 2)):
            with self.subTest(raw=raw), patch.dict(
                screening.os.environ,
                {"FULL_TEXT_CONCURRENCY": raw},
                clear=False,
            ):
                self.assertEqual(screening._full_text_concurrency(), expected)
        for raw in ("", "0", "-1", "3", "2.0", "many"):
            with self.subTest(raw=raw), patch.dict(
                screening.os.environ,
                {"FULL_TEXT_CONCURRENCY": raw},
                clear=False,
            ), self.assertRaisesRegex(ValueError, "between 1 and 2"):
                screening._full_text_concurrency()
        with self.assertRaisesRegex(ValueError, "between 1 and 2"):
            screening._full_text_concurrency(True)

    def test_concurrent_second_screen_preserves_prompts_caps_accounting_and_single_writer(self):
        candidates = candidate_with_pmids(
            *(str(value) for value in range(1000, 1016))
        )
        first_packet = completed_first_packet(candidates)
        serial_api = PromptAwareConcurrentStageResponses("second")
        first_contexts = (
            "1000|Tomato|Prostate cancer",
            "1008|Tomato|Prostate cancer",
        )
        concurrent_api = PromptAwareConcurrentStageResponses(
            "second",
            barrier_parties=2,
            completion_delays={first_contexts[0]: 0.05},
        )
        original_save = screening.save_json
        write_guard = threading.Lock()
        active_writes = 0
        max_active_writes = 0

        def observed_save(path, data):
            nonlocal active_writes, max_active_writes
            with write_guard:
                active_writes += 1
                max_active_writes = max(max_active_writes, active_writes)
            try:
                time.sleep(0.002)
                return original_save(path, data)
            finally:
                with write_guard:
                    active_writes -= 1

        fixed_time = "2026-09-03T00:00:00-04:00"
        with tempfile.TemporaryDirectory() as serial_temporary, tempfile.TemporaryDirectory() as concurrent_temporary:
            with (
                patch.object(screening, "utc_now", return_value=fixed_time),
                patch.object(screening, "_update_cost_report"),
            ):
                serial = screening.run_second_track(
                    Path(serial_temporary),
                    candidates,
                    first_packet,
                    chatgpt_runtime(serial_api),
                    batch_size=8,
                    concurrency=1,
                )
            with (
                patch.object(screening, "save_json", side_effect=observed_save),
                patch.object(screening, "utc_now", return_value=fixed_time),
                patch.object(screening, "_update_cost_report"),
            ):
                concurrent = screening.run_second_track(
                    Path(concurrent_temporary),
                    candidates,
                    first_packet,
                    chatgpt_runtime(concurrent_api),
                    batch_size=8,
                    concurrency=2,
                )
            temporary_files = list(Path(concurrent_temporary).rglob("*.tmp"))

        serial_prompts = {
            tuple(contexts): call["input"]
            for contexts, call in zip(serial_api.contexts_by_call, serial_api.calls)
        }
        concurrent_prompts = {
            tuple(contexts): call["input"]
            for contexts, call in zip(
                concurrent_api.contexts_by_call,
                concurrent_api.calls,
            )
        }
        self.assertEqual(concurrent_api.max_active, 2)
        self.assertEqual(
            [contexts[0] for contexts in concurrent_api.completed_contexts_by_call],
            list(reversed(first_contexts)),
        )
        self.assertTrue(
            all(
                len(contexts) <= screening.SECOND_SCREEN_CONTEXTS_PER_CALL
                for contexts in concurrent_api.contexts_by_call
            )
        )
        self.assertEqual(concurrent_prompts, serial_prompts)
        self.assertEqual(concurrent, serial)
        self.assertEqual(concurrent["usage"]["calls"], 2)
        self.assertEqual(concurrent["usage"]["input_tokens"], 20)
        self.assertEqual(concurrent["usage"]["output_tokens"], 10)
        self.assertEqual(max_active_writes, 1)
        self.assertEqual(temporary_files, [])

    def test_concurrent_full_text_preserves_complete_sources_bindings_and_manual_adjudication(self):
        contexts = full_text_contexts_by_pmcid(4)
        second_packet = second_packet_for_full_text(contexts, sealed=True)
        sources = {
            context["pmcid"]: {
                "status": "full_text",
                "text": (
                    f"BEGIN_{context['pmcid']} "
                    + f"complete source for {context['pmcid']}. " * 120
                    + f"END_{context['pmcid']}"
                ),
                "error": "",
            }
            for context in contexts
        }
        serial_api = PromptAwareConcurrentStageResponses("full_text")
        concurrent_api = PromptAwareConcurrentStageResponses(
            "full_text",
            barrier_parties=2,
        )
        fixed_time = "2026-09-03T00:00:00-04:00"
        adjudication = {
            "schema_version": 1,
            "recorded_at": fixed_time,
            "adjudications": [
                {
                    "context_id": contexts[0]["context_id"],
                    "full_text_status": "ELIGIBLE_NOT_POOLABLE",
                    "exclusion_code": None,
                    "reason": "The complete article remains eligible but not poolable.",
                }
            ],
        }
        original_save = screening.save_json
        write_guard = threading.Lock()
        active_writes = 0
        max_active_writes = 0

        def observed_save(path, data):
            nonlocal active_writes, max_active_writes
            with write_guard:
                active_writes += 1
                max_active_writes = max(max_active_writes, active_writes)
            try:
                time.sleep(0.002)
                return original_save(path, data)
            finally:
                with write_guard:
                    active_writes -= 1

        with tempfile.TemporaryDirectory() as serial_temporary, tempfile.TemporaryDirectory() as concurrent_temporary:
            serial_output = Path(serial_temporary)
            concurrent_output = Path(concurrent_temporary)
            screening.save_json(
                serial_output / screening.FULL_TEXT_MANUAL_ADJUDICATIONS_FILENAME,
                adjudication,
            )
            screening.save_json(
                concurrent_output / screening.FULL_TEXT_MANUAL_ADJUDICATIONS_FILENAME,
                adjudication,
            )
            with (
                patch.object(screening, "utc_now", return_value=fixed_time),
                patch.object(screening, "_update_cost_report"),
            ):
                serial = screening.run_full_text_track(
                    serial_output,
                    second_packet,
                    sources,
                    chatgpt_runtime(serial_api),
                    concurrency=1,
                )
            with (
                patch.object(screening, "save_json", side_effect=observed_save),
                patch.object(screening, "utc_now", return_value=fixed_time),
                patch.object(screening, "_update_cost_report"),
            ):
                concurrent = screening.run_full_text_track(
                    concurrent_output,
                    second_packet,
                    sources,
                    chatgpt_runtime(concurrent_api),
                    concurrency=2,
                )
            temporary_files = list(concurrent_output.rglob("*.tmp"))

        serial_prompts = {
            tuple(context_ids): call["input"]
            for context_ids, call in zip(serial_api.contexts_by_call, serial_api.calls)
        }
        concurrent_prompts = {
            tuple(context_ids): call["input"]
            for context_ids, call in zip(
                concurrent_api.contexts_by_call,
                concurrent_api.calls,
            )
        }
        self.assertEqual(concurrent_api.max_active, 2)
        self.assertEqual(concurrent_prompts, serial_prompts)
        self.assertEqual(concurrent, serial)
        self.assertTrue(
            all(
                len(context_ids) <= screening.FULL_TEXT_CONTEXTS_PER_CALL
                for context_ids in concurrent_api.contexts_by_call
            )
        )
        for context_ids, call in zip(
            concurrent_api.contexts_by_call,
            concurrent_api.calls,
        ):
            item = next(
                context
                for context in contexts
                if context["context_id"] == context_ids[0]
            )
            pmcid = item["pmcid"]
            self.assertIn(f"BEGIN_{pmcid}", call["input"])
            self.assertIn(f"END_{pmcid}", call["input"])
            self.assertTrue(
                all(
                    f"BEGIN_{other}" not in call["input"]
                    for other in sources
                    if other != pmcid
                )
            )
            self.assertLessEqual(
                len(call["input"]) + len(screening.FULL_TEXT_SYSTEM),
                screening.FULL_TEXT_MAX_PROMPT_CHARACTERS,
            )
        by_context = {item["context_id"]: item for item in concurrent["results"]}
        for context in contexts:
            result = by_context[context["context_id"]]
            source = sources[context["pmcid"]]["text"]
            self.assertEqual(result["full_text_characters_reviewed"], len(source))
            self.assertEqual(
                result["pmc_source_sha256"],
                hashlib.sha256(source.encode("utf-8")).hexdigest(),
            )
            self.assertEqual(
                result["extraction"]["gender"],
                context["extraction"]["gender"],
            )
            self.assertEqual(
                result["extraction"]["ethnicity"],
                context["extraction"]["ethnicity"],
            )
            self.assertEqual(
                result["extraction"]["location"],
                context["extraction"]["location"],
            )
        self.assertTrue(
            by_context[contexts[0]["context_id"]]["manual_full_text_adjudication"]
        )
        self.assertEqual(concurrent["usage"]["calls"], 4)
        self.assertEqual(max_active_writes, 1)
        self.assertEqual(temporary_files, [])

    def test_r2_concurrent_interruption_keeps_started_shards_and_resumes_without_recall(self):
        candidates = candidate_with_pmids("123", "124")
        first_packet = completed_first_packet(candidates)
        interrupted_api = PromptAwareConcurrentStageResponses(
            "second",
            barrier_parties=2,
        )
        original_writer = screening._write_screening_result_shard
        writer_lock = threading.Lock()
        writer_calls = 0

        def seal_then_interrupt_once(*args, **kwargs):
            nonlocal writer_calls
            durable = original_writer(*args, **kwargs)
            with writer_lock:
                writer_calls += 1
                should_interrupt = writer_calls == 1
            if should_interrupt:
                raise KeyboardInterrupt("R2 concurrent subchunk sealed")
            return durable

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(
                    screening,
                    "_write_screening_result_shard",
                    side_effect=seal_then_interrupt_once,
                ),
                patch.object(screening, "_update_cost_report"),
                self.assertRaisesRegex(KeyboardInterrupt, "R2 concurrent subchunk"),
            ):
                screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(interrupted_api),
                    batch_size=1,
                    concurrency=2,
                )
            shards = list(
                screening._screening_progress_root(
                    output, "chatgpt", "second"
                ).rglob("shard_*.json")
            )
            resumed_api = PromptAwareConcurrentStageResponses("second")
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(resumed_api),
                    batch_size=1,
                    concurrency=2,
                )

        self.assertEqual(interrupted_api.max_active, 2)
        self.assertEqual(len(interrupted_api.calls), 2)
        self.assertEqual(len(shards), 2)
        self.assertEqual(resumed_api.calls, [])
        self.assertEqual(packet["usage"]["calls"], 2)
        self.assertEqual(len(packet["results"]), 2)

    def test_r3_concurrent_interruption_keeps_started_shards_and_resumes_without_recall(self):
        contexts = full_text_contexts_by_pmcid(2)
        second_packet = second_packet_for_full_text(contexts, sealed=True)
        sources = {
            context["pmcid"]: {
                "status": "full_text",
                "text": f"Complete source for {context['pmcid']}. " * 120,
                "error": "",
            }
            for context in contexts
        }
        interrupted_api = PromptAwareConcurrentStageResponses(
            "full_text",
            barrier_parties=2,
        )
        original_writer = screening._write_screening_result_shard
        writer_lock = threading.Lock()
        writer_calls = 0

        def seal_then_interrupt_once(*args, **kwargs):
            nonlocal writer_calls
            durable = original_writer(*args, **kwargs)
            with writer_lock:
                writer_calls += 1
                should_interrupt = writer_calls == 1
            if should_interrupt:
                raise KeyboardInterrupt("R3 concurrent subchunk sealed")
            return durable

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(
                    screening,
                    "_write_screening_result_shard",
                    side_effect=seal_then_interrupt_once,
                ),
                patch.object(screening, "_update_cost_report"),
                self.assertRaisesRegex(KeyboardInterrupt, "R3 concurrent subchunk"),
            ):
                screening.run_full_text_track(
                    output,
                    second_packet,
                    sources,
                    chatgpt_runtime(interrupted_api),
                    concurrency=2,
                )
            shards = list(
                screening._screening_progress_root(
                    output, "chatgpt", "full_text"
                ).rglob("shard_*.json")
            )
            resumed_api = PromptAwareConcurrentStageResponses("full_text")
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_full_text_track(
                    output,
                    second_packet,
                    sources,
                    chatgpt_runtime(resumed_api),
                    concurrency=2,
                )

        self.assertEqual(interrupted_api.max_active, 2)
        self.assertEqual(len(interrupted_api.calls), 2)
        self.assertEqual(len(shards), 2)
        self.assertEqual(resumed_api.calls, [])
        self.assertEqual(packet["usage"]["calls"], 2)
        self.assertEqual(len(packet["results"]), 2)

    def test_r2_adaptive_split_subchunk_is_durable_before_later_interruption(self):
        candidates = candidate()
        candidates["articles"][0]["candidate_contexts"] = [
            {
                "exposure": f"Exposure {index:02d}",
                "cancer": "Prostate cancer",
                "outcome": "Incidence",
            }
            for index in range(8)
        ]
        context_ids = list(screening.expected_contexts(candidates))
        first_packet = completed_first_packet(candidates)
        initial_api = FakeResponses(
            [
                {"results": []},
                second_exclusion_payload(context_ids[:4]),
                KeyboardInterrupt("R2 later split interrupted"),
            ]
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(screening, "_update_cost_report"),
                self.assertRaisesRegex(KeyboardInterrupt, "R2 later split"),
            ):
                screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(initial_api),
                    batch_size=8,
                    concurrency=2,
                )
            state = json.loads(
                (output / "chatgpt_second_screen_progress.json").read_text()
            )
            resumed_api = FakeResponses(
                [second_exclusion_payload(context_ids[4:])]
            )
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(resumed_api),
                    batch_size=8,
                    concurrency=2,
                )

        initial_memberships = [
            [context_id for context_id in context_ids if context_id in call["input"]]
            for call in initial_api.calls
        ]
        self.assertEqual(
            initial_memberships,
            [context_ids, context_ids[:4], context_ids[4:]],
        )
        self.assertEqual(state["completed_contexts"], 4)
        self.assertEqual(state["usage"]["calls"], 2)
        self.assertTrue(
            all(context_id not in resumed_api.calls[0]["input"] for context_id in context_ids[:4])
        )
        self.assertEqual(packet["usage"]["calls"], 3)
        self.assertEqual(len(packet["results"]), 8)

    def test_r3_adaptive_split_subchunk_is_durable_before_later_interruption(self):
        contexts = full_text_contexts(4)
        context_ids = [context["context_id"] for context in contexts]
        second_packet = second_packet_for_full_text(contexts, sealed=True)
        source_text = "Complete source. " * 200
        sources = {
            "PMC123": {"status": "full_text", "text": source_text, "error": ""}
        }
        initial_api = FakeResponses(
            [
                {"results": []},
                full_text_exclusion_payload(context_ids[:2]),
                KeyboardInterrupt("R3 later split interrupted"),
            ]
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(screening, "_update_cost_report"),
                self.assertRaisesRegex(KeyboardInterrupt, "R3 later split"),
            ):
                screening.run_full_text_track(
                    output,
                    second_packet,
                    sources,
                    chatgpt_runtime(initial_api),
                    concurrency=2,
                )
            state = json.loads(
                (output / "chatgpt_full_text_review_progress.json").read_text()
            )
            resumed_api = FakeResponses(
                [full_text_exclusion_payload(context_ids[2:])]
            )
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_full_text_track(
                    output,
                    second_packet,
                    sources,
                    chatgpt_runtime(resumed_api),
                    concurrency=2,
                )

        initial_memberships = [
            [context_id for context_id in context_ids if context_id in call["input"]]
            for call in initial_api.calls
        ]
        self.assertEqual(
            initial_memberships,
            [context_ids, context_ids[:2], context_ids[2:]],
        )
        self.assertEqual(state["completed_contexts"], 2)
        self.assertEqual(state["usage"]["calls"], 2)
        self.assertTrue(
            all(context_id not in resumed_api.calls[0]["input"] for context_id in context_ids[:2])
        )
        self.assertEqual(packet["usage"]["calls"], 3)
        self.assertEqual(len(packet["results"]), 4)

    def test_concurrent_r2_and_r3_defer_then_resolve_without_lost_ledger_events(self):
        candidates = candidate_with_pmids("123", "124", "125", "126")
        first_packet = completed_first_packet(candidates)
        r2_first_context = "123|Tomato|Prostate cancer"
        r2_api = PromptAwareConcurrentStageResponses(
            "second",
            barrier_parties=2,
            fail_first_contexts={r2_first_context},
        )
        contexts = full_text_contexts_by_pmcid(4)
        second_packet = second_packet_for_full_text(contexts, sealed=True)
        sources = {
            context["pmcid"]: {
                "status": "full_text",
                "text": f"Complete source for {context['pmcid']}. " * 120,
                "error": "",
            }
            for context in contexts
        }
        r3_first_context = contexts[0]["context_id"]
        r3_api = PromptAwareConcurrentStageResponses(
            "full_text",
            barrier_parties=2,
            fail_first_contexts={r3_first_context},
        )
        with tempfile.TemporaryDirectory() as r2_temporary, tempfile.TemporaryDirectory() as r3_temporary:
            r2_output = Path(r2_temporary)
            r3_output = Path(r3_temporary)
            with patch.object(screening, "_update_cost_report"):
                r2_packet = screening.run_second_track(
                    r2_output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(r2_api),
                    batch_size=1,
                    concurrency=2,
                )
                r3_packet = screening.run_full_text_track(
                    r3_output,
                    second_packet,
                    sources,
                    chatgpt_runtime(r3_api),
                    concurrency=2,
                )
            ledgers = [
                json.loads(
                    (output / "screening_problem_ledger.json").read_text()
                )
                for output in (r2_output, r3_output)
            ]

        for api, first_context, packet, ledger in (
            (r2_api, r2_first_context, r2_packet, ledgers[0]),
            (r3_api, r3_first_context, r3_packet, ledgers[1]),
        ):
            self.assertEqual(api.max_active, 2)
            self.assertEqual(api.attempts_by_first_context[first_context], 2)
            self.assertEqual(packet["usage"]["calls"], 4)
            self.assertEqual(len(packet["results"]), 4)
            self.assertEqual(ledger["pending_count"], 0)
            self.assertEqual(
                [event["event"] for event in ledger["events"]],
                ["deferred", "resolved"],
            )

    def test_r2_and_r3_concurrent_circuit_bounds_started_work(self):
        runtime = chatgpt_runtime(None)
        for stage, workers, expected_started in (
            ("second", 4, 6),
            ("full_text", 2, 4),
        ):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as temporary:
                output = Path(temporary)
                attempts = []
                attempt_lock = threading.Lock()
                deferred = {}

                def process(unit):
                    with attempt_lock:
                        attempts.append(unit)
                    raise screening.ScreeningGatewayError("global gateway outage")

                with patch("builtins.print"), self.assertRaisesRegex(
                    screening.UnresolvedScreeningProblems,
                    "3 consecutive recoverable",
                ):
                    screening._run_units_with_problem_deferral(
                        output,
                        runtime,
                        stage,
                        list(range(5000)),
                        process,
                        lambda unit: [f"{unit}|Exposure|Disease"],
                        lambda unit: f"unit {unit}",
                        deferred,
                        lambda: None,
                        max_workers=workers,
                        state_lock=threading.RLock(),
                    )
                ledger = json.loads(
                    (output / "screening_problem_ledger.json").read_text()
                )
                self.assertEqual(len(attempts), expected_started)
                self.assertEqual(ledger["pending_count"], expected_started)

    def test_r2_w6_w8_global_outage_bounds_outer_units_and_serializes_ledger(self):
        runtime = chatgpt_runtime(None)
        for workers in (6, 8):
            with self.subTest(workers=workers), tempfile.TemporaryDirectory() as temporary:
                output = Path(temporary)
                attempts = []
                attempt_lock = threading.Lock()
                deferred = {}
                original_save = screening.save_json
                write_lock = threading.Lock()
                active_writes = 0
                max_active_writes = 0

                def process(unit):
                    with attempt_lock:
                        attempts.append(unit)
                    raise screening.ScreeningGatewayError(
                        "global gateway outage"
                    )

                def observed_save(path, data):
                    nonlocal active_writes, max_active_writes
                    with write_lock:
                        active_writes += 1
                        max_active_writes = max(
                            max_active_writes,
                            active_writes,
                        )
                    try:
                        time.sleep(0.002)
                        return original_save(path, data)
                    finally:
                        with write_lock:
                            active_writes -= 1

                with (
                    patch.object(
                        screening,
                        "save_json",
                        side_effect=observed_save,
                    ),
                    patch("builtins.print"),
                    self.assertRaisesRegex(
                        screening.UnresolvedScreeningProblems,
                        "3 consecutive recoverable",
                    ),
                ):
                    screening._run_units_with_problem_deferral(
                        output,
                        runtime,
                        "second",
                        list(range(5000)),
                        process,
                        lambda unit: [f"{unit}|Exposure|Disease"],
                        lambda unit: f"unit {unit}",
                        deferred,
                        lambda: None,
                        max_workers=workers,
                        state_lock=threading.RLock(),
                        call_gate=screening._ScreeningCallGate(),
                    )
                ledger = json.loads(
                    (output / "screening_problem_ledger.json").read_text()
                )
                temporary_files = list(output.rglob("*.tmp"))

                expected_started = (
                    screening.MAX_CONSECUTIVE_RECOVERABLE_UNIT_FAILURES
                    + workers
                    - 1
                )
                self.assertEqual(expected_started, workers + 2)
                self.assertEqual(set(attempts), set(range(expected_started)))
                self.assertEqual(len(attempts), expected_started)
                self.assertFalse(
                    set(attempts) & set(range(expected_started, 5000))
                )
                self.assertEqual(len(deferred), expected_started)
                self.assertEqual(ledger["pending_count"], expected_started)
                self.assertEqual(
                    [event["location"] for event in ledger["events"]],
                    [f"unit {unit}" for unit in range(expected_started)],
                )
                self.assertEqual(max_active_writes, 1)
                self.assertEqual(temporary_files, [])

    def test_r2_w8_breaker_gate_stops_all_later_normal_and_adaptive_calls(self):
        workers = 8
        context_counts = [1, 1, 1, 16, 16, 16, 8, 8]
        candidates = r2_candidates_with_context_counts(
            context_counts,
            first_pmid=13_000,
        )
        expected_ids = list(screening.expected_contexts(candidates))
        context_groups = []
        offset = 0
        for count in context_counts:
            context_groups.append(expected_ids[offset : offset + count])
            offset += count
        failure_groups = context_groups[:3]
        normal_groups = context_groups[3:6]
        adaptive_groups = context_groups[6:]
        failed_first_contexts = {group[0] for group in failure_groups}
        waiting_first_contexts = {
            group[0] for group in normal_groups + adaptive_groups
        }
        invalid_context_sets = {
            tuple(group) for group in adaptive_groups
        }
        completed_contexts = {
            context_id
            for group in normal_groups
            for context_id in group[: screening.SECOND_SCREEN_CONTEXTS_PER_CALL]
        }
        first_packet = completed_first_packet(candidates)
        gate_stopped = threading.Event()
        outage_api = GateControlledR2Responses(
            gate_stopped,
            barrier_parties=workers,
            fail_first_contexts=failed_first_contexts,
            invalid_context_sets=invalid_context_sets,
            wait_first_contexts=waiting_first_contexts,
        )
        original_gate_stop = screening._ScreeningCallGate.stop
        original_gate_admit = screening._ScreeningCallGate.admit
        rejected_lock = threading.Lock()
        rejected_after_stop = 0

        def stop_and_release(gate):
            original_gate_stop(gate)
            gate_stopped.set()

        def observed_admit(gate):
            nonlocal rejected_after_stop
            try:
                original_gate_admit(gate)
            except screening._ScreeningCallCancelled:
                with rejected_lock:
                    rejected_after_stop += 1
                raise

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(
                    screening._ScreeningCallGate,
                    "stop",
                    new=stop_and_release,
                ),
                patch.object(
                    screening._ScreeningCallGate,
                    "admit",
                    new=observed_admit,
                ),
                patch.object(screening, "_update_cost_report"),
                patch("builtins.print"),
                self.assertRaisesRegex(
                    screening.UnresolvedScreeningProblems,
                    "3 consecutive recoverable",
                ),
            ):
                screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(outage_api),
                    batch_size=1,
                    concurrency=workers,
                )
            state = json.loads(
                (output / "chatgpt_second_screen_progress.json").read_text()
            )
            ledger_before_resume = json.loads(
                (output / "screening_problem_ledger.json").read_text()
            )
            shards = list(
                screening._screening_progress_root(
                    output,
                    "chatgpt",
                    "second",
                ).rglob("shard_*.json")
            )
            temporary_files_before_resume = list(output.rglob("*.tmp"))
            resumed_api = PromptAwareConcurrentStageResponses(
                "second",
                barrier_parties=workers,
            )
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(resumed_api),
                    batch_size=1,
                    concurrency=workers,
                )
            ledger_after_resume = json.loads(
                (output / "screening_problem_ledger.json").read_text()
            )
            temporary_files_after_resume = list(output.rglob("*.tmp"))

        self.assertEqual(outage_api.max_active, workers)
        self.assertEqual(len(outage_api.calls), workers)
        self.assertTrue(
            all(
                len(context_ids) <= screening.SECOND_SCREEN_CONTEXTS_PER_CALL
                for context_ids in outage_api.contexts_by_call
            )
        )
        self.assertEqual(rejected_after_stop, 5)
        self.assertEqual(state["completed_contexts"], len(completed_contexts))
        self.assertEqual(state["usage"]["calls"], 5)
        self.assertEqual(state["usage"]["input_tokens"], 50)
        self.assertEqual(state["usage"]["output_tokens"], 25)
        self.assertEqual(len(shards), 3)
        self.assertEqual(ledger_before_resume["pending_count"], 3)
        self.assertEqual(
            [event["event"] for event in ledger_before_resume["events"]],
            ["deferred", "deferred", "deferred"],
        )
        self.assertEqual(temporary_files_before_resume, [])
        self.assertEqual(resumed_api.max_active, workers)
        self.assertEqual(len(resumed_api.calls), workers)
        self.assertTrue(
            all(
                completed_contexts.isdisjoint(context_ids)
                for context_ids in resumed_api.contexts_by_call
            )
        )
        self.assertEqual(packet["usage"]["calls"], 13)
        self.assertEqual(packet["usage"]["input_tokens"], 130)
        self.assertEqual(packet["usage"]["output_tokens"], 65)
        self.assertEqual(len(packet["results"]), sum(context_counts))
        self.assertEqual(ledger_after_resume["pending_count"], 0)
        self.assertEqual(
            Counter(
                event["event"] for event in ledger_after_resume["events"]
            ),
            Counter({"deferred": 3, "resolved": 3}),
        )
        self.assertEqual(temporary_files_after_resume, [])

    def test_r2_w8_fatal_gate_stops_interleaved_normal_and_adaptive_calls(self):
        workers = 8
        context_counts = [16, 16, 16, 16, 8, 8, 8, 8]
        candidates = r2_candidates_with_context_counts(
            context_counts,
            first_pmid=14_000,
        )
        expected_ids = list(screening.expected_contexts(candidates))
        context_groups = []
        offset = 0
        for count in context_counts:
            context_groups.append(expected_ids[offset : offset + count])
            offset += count
        normal_groups = context_groups[:4]
        adaptive_groups = context_groups[4:]
        initial_context_sets = {
            tuple(group[: screening.SECOND_SCREEN_CONTEXTS_PER_CALL])
            for group in context_groups
        }
        invalid_context_sets = {
            tuple(group) for group in adaptive_groups
        }
        completed_contexts = {
            context_id
            for group in normal_groups
            for context_id in group[: screening.SECOND_SCREEN_CONTEXTS_PER_CALL]
        }
        first_packet = completed_first_packet(candidates)
        gate_stopped = threading.Event()
        interrupted_api = GateControlledR2Responses(
            gate_stopped,
            barrier_parties=workers,
            invalid_context_sets=invalid_context_sets,
            wait_first_contexts={group[0] for group in context_groups},
        )
        original_gate_stop = screening._ScreeningCallGate.stop
        original_gate_admit = screening._ScreeningCallGate.admit
        original_future_result = screening.Future.result
        interrupt_lock = threading.Lock()
        rejection_lock = threading.Lock()
        interrupted = False
        rejected_after_stop = 0

        def stop_and_release(gate):
            original_gate_stop(gate)
            gate_stopped.set()

        def observed_admit(gate):
            nonlocal rejected_after_stop
            try:
                original_gate_admit(gate)
            except screening._ScreeningCallCancelled:
                with rejection_lock:
                    rejected_after_stop += 1
                raise

        def interrupt_first_main_result(future, timeout=None):
            nonlocal interrupted
            should_interrupt = False
            if threading.current_thread() is threading.main_thread():
                with interrupt_lock:
                    if not interrupted:
                        interrupted = True
                        should_interrupt = True
            if should_interrupt:
                if not interrupted_api.initial_calls_started.wait(timeout=5):
                    raise AssertionError("all W8 R2 workers did not start")
                raise KeyboardInterrupt("main-thread W8 mixed R2 interrupt")
            return original_future_result(future, timeout=timeout)

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(
                    screening._ScreeningCallGate,
                    "stop",
                    new=stop_and_release,
                ),
                patch.object(
                    screening._ScreeningCallGate,
                    "admit",
                    new=observed_admit,
                ),
                patch.object(
                    screening.Future,
                    "result",
                    new=interrupt_first_main_result,
                ),
                patch.object(screening, "_update_cost_report"),
                patch("builtins.print"),
                self.assertRaisesRegex(
                    KeyboardInterrupt,
                    "W8 mixed R2 interrupt",
                ),
            ):
                screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(interrupted_api),
                    batch_size=1,
                    concurrency=workers,
                )
            state = json.loads(
                (output / "chatgpt_second_screen_progress.json").read_text()
            )
            shards = list(
                screening._screening_progress_root(
                    output,
                    "chatgpt",
                    "second",
                ).rglob("shard_*.json")
            )
            ledger_exists_before_resume = (
                output / "screening_problem_ledger.json"
            ).exists()
            temporary_files_before_resume = list(output.rglob("*.tmp"))
            resumed_api = PromptAwareConcurrentStageResponses(
                "second",
                barrier_parties=workers,
            )
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(resumed_api),
                    batch_size=1,
                    concurrency=workers,
                )
            temporary_files_after_resume = list(output.rglob("*.tmp"))

        self.assertEqual(interrupted_api.max_active, workers)
        self.assertEqual(len(interrupted_api.calls), workers)
        self.assertEqual(
            {tuple(context_ids) for context_ids in interrupted_api.contexts_by_call},
            initial_context_sets,
        )
        self.assertEqual(rejected_after_stop, workers)
        self.assertEqual(state["completed_contexts"], len(completed_contexts))
        self.assertEqual(state["usage"]["calls"], workers)
        self.assertEqual(state["usage"]["input_tokens"], workers * 10)
        self.assertEqual(state["usage"]["output_tokens"], workers * 5)
        self.assertEqual(len(shards), len(normal_groups))
        self.assertFalse(ledger_exists_before_resume)
        self.assertEqual(temporary_files_before_resume, [])
        self.assertEqual(resumed_api.max_active, workers)
        self.assertEqual(len(resumed_api.calls), workers)
        self.assertTrue(
            all(
                completed_contexts.isdisjoint(context_ids)
                for context_ids in resumed_api.contexts_by_call
            )
        )
        self.assertEqual(packet["usage"]["calls"], workers * 2)
        self.assertEqual(packet["usage"]["input_tokens"], workers * 20)
        self.assertEqual(packet["usage"]["output_tokens"], workers * 10)
        self.assertEqual(len(packet["results"]), sum(context_counts))
        self.assertEqual(temporary_files_after_resume, [])

    def test_r2_main_thread_interrupt_stops_started_multicall_worker_and_resumes(self):
        candidates = candidate_with_pmids("100", "101")
        candidates["articles"][1]["candidate_contexts"] = [
            {
                "exposure": f"Tail exposure {index:02d}",
                "cancer": "Prostate cancer",
                "outcome": "Incidence",
            }
            for index in range(24)
        ]
        expected_ids = list(screening.expected_contexts(candidates))
        single_id = expected_ids[0]
        tail_ids = expected_ids[1:]
        first_packet = completed_first_packet(candidates)
        gate_stopped = threading.Event()
        interrupted_api = GateControlledR2Responses(
            gate_stopped,
            barrier_parties=2,
            wait_first_contexts={single_id, tail_ids[0]},
        )
        original_gate_stop = screening._ScreeningCallGate.stop
        original_future_result = screening.Future.result
        interrupt_lock = threading.Lock()
        interrupted = False

        def stop_and_release(gate):
            original_gate_stop(gate)
            gate_stopped.set()

        def interrupt_first_main_result(future, timeout=None):
            nonlocal interrupted
            should_interrupt = False
            if threading.current_thread() is threading.main_thread():
                with interrupt_lock:
                    if not interrupted:
                        interrupted = True
                        should_interrupt = True
            if should_interrupt:
                if not interrupted_api.initial_calls_started.wait(timeout=5):
                    raise AssertionError("R2 workers did not both start")
                raise KeyboardInterrupt("main-thread R2 interrupt")
            return original_future_result(future, timeout=timeout)

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(
                    screening._ScreeningCallGate,
                    "stop",
                    new=stop_and_release,
                ),
                patch.object(
                    screening.Future,
                    "result",
                    new=interrupt_first_main_result,
                ),
                patch.object(screening, "_update_cost_report"),
                patch("builtins.print"),
                self.assertRaisesRegex(KeyboardInterrupt, "main-thread R2"),
            ):
                screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(interrupted_api),
                    batch_size=1,
                    concurrency=2,
                )
            state = json.loads(
                (output / "chatgpt_second_screen_progress.json").read_text()
            )
            resumed_api = PromptAwareConcurrentStageResponses("second")
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(resumed_api),
                    batch_size=1,
                    concurrency=2,
                )

        self.assertEqual(len(interrupted_api.calls), 2)
        self.assertEqual(interrupted_api.max_active, 2)
        self.assertEqual(state["completed_contexts"], 9)
        self.assertEqual(state["usage"]["calls"], 2)
        initially_completed = {single_id, *tail_ids[:8]}
        self.assertTrue(
            all(
                initially_completed.isdisjoint(context_ids)
                for context_ids in resumed_api.contexts_by_call
            )
        )
        self.assertEqual(len(resumed_api.calls), 2)
        self.assertEqual(packet["usage"]["calls"], 4)
        self.assertEqual(len(packet["results"]), 25)

    def test_r2_global_outage_stops_started_multicall_worker_and_resumes(self):
        candidates = candidate_with_pmids("100", "101", "102", "103")
        candidates["articles"][3]["candidate_contexts"] = [
            {
                "exposure": f"Tail exposure {index:02d}",
                "cancer": "Prostate cancer",
                "outcome": "Incidence",
            }
            for index in range(24)
        ]
        expected_ids = list(screening.expected_contexts(candidates))
        outage_ids = set(expected_ids[:3])
        tail_ids = expected_ids[3:]
        first_packet = completed_first_packet(candidates)
        gate_stopped = threading.Event()
        outage_api = GateControlledR2Responses(
            gate_stopped,
            barrier_parties=4,
            fail_first_contexts=outage_ids,
            wait_first_contexts={tail_ids[0]},
        )
        original_gate_stop = screening._ScreeningCallGate.stop

        def stop_and_release(gate):
            original_gate_stop(gate)
            gate_stopped.set()

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(
                    screening._ScreeningCallGate,
                    "stop",
                    new=stop_and_release,
                ),
                patch.object(screening, "_update_cost_report"),
                patch("builtins.print"),
                self.assertRaisesRegex(
                    screening.UnresolvedScreeningProblems,
                    "3 consecutive recoverable",
                ),
            ):
                screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(outage_api),
                    batch_size=1,
                    concurrency=4,
                )
            state = json.loads(
                (output / "chatgpt_second_screen_progress.json").read_text()
            )
            ledger_before_resume = json.loads(
                (output / "screening_problem_ledger.json").read_text()
            )
            resumed_api = PromptAwareConcurrentStageResponses("second")
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(resumed_api),
                    batch_size=1,
                    concurrency=4,
                )
            ledger_after_resume = json.loads(
                (output / "screening_problem_ledger.json").read_text()
            )

        self.assertEqual(len(outage_api.calls), 4)
        self.assertEqual(outage_api.max_active, 4)
        self.assertEqual(state["completed_contexts"], 8)
        self.assertEqual(state["usage"]["calls"], 1)
        self.assertEqual(ledger_before_resume["pending_count"], 3)
        self.assertEqual(
            [event["event"] for event in ledger_before_resume["events"]],
            ["deferred", "deferred", "deferred"],
        )
        self.assertTrue(
            all(
                set(tail_ids[:8]).isdisjoint(context_ids)
                for context_ids in resumed_api.contexts_by_call
            )
        )
        self.assertEqual(len(resumed_api.calls), 5)
        self.assertEqual(packet["usage"]["calls"], 6)
        self.assertEqual(len(packet["results"]), 27)
        self.assertEqual(ledger_after_resume["pending_count"], 0)

    def test_r3_global_outage_stops_started_adaptive_split_and_resumes(self):
        leading_contexts = full_text_contexts_by_pmcid(3)
        tail_contexts = full_text_contexts(4, pmcid="PMC999")
        for index, context in enumerate(tail_contexts):
            context["pmid"] = "999"
            context["exposure"] = f"Tail exposure {index:02d}"
            context["context_id"] = (
                f"999|{context['exposure']}|{context['cancer']}"
            )
            context["pubmed_url"] = "https://pubmed.ncbi.nlm.nih.gov/999/"
        contexts = leading_contexts + tail_contexts
        leading_ids = [context["context_id"] for context in leading_contexts]
        tail_ids = [context["context_id"] for context in tail_contexts]
        second_packet = second_packet_for_full_text(contexts, sealed=True)
        sources = {
            context["pmcid"]: {
                "status": "full_text",
                "text": f"Complete source for {context['pmcid']}. " * 120,
                "error": "",
            }
            for context in contexts
        }
        gate_stopped = threading.Event()
        tail_started = threading.Event()

        class AdaptiveOutageResponses(PromptAwareConcurrentStageResponses):
            def __init__(self):
                super().__init__("full_text")

            def create(inner_self, **kwargs):
                context_ids = inner_self._context_ids(kwargs["input"])
                first_context = context_ids[0]
                with inner_self.lock:
                    inner_self.calls.append(kwargs)
                    inner_self.contexts_by_call.append(context_ids)
                    inner_self.active += 1
                    inner_self.max_active = max(
                        inner_self.max_active,
                        inner_self.active,
                    )
                try:
                    if first_context == leading_ids[2]:
                        if not tail_started.wait(timeout=5):
                            raise AssertionError("adaptive R3 worker did not start")
                        raise ConnectionError("global gateway outage")
                    if first_context in leading_ids[:2]:
                        raise ConnectionError("global gateway outage")
                    if first_context == tail_ids[0]:
                        tail_started.set()
                        if not gate_stopped.wait(timeout=5):
                            raise AssertionError("screening call gate did not stop")
                        payload = {"results": []}
                    else:
                        raise AssertionError(
                            "R3 adaptive subcall launched after the call gate stopped"
                        )
                    return SimpleNamespace(
                        output_text=json.dumps(payload),
                        usage=SimpleNamespace(input_tokens=10, output_tokens=5),
                    )
                finally:
                    with inner_self.lock:
                        inner_self.completed_contexts_by_call.append(context_ids)
                        inner_self.active -= 1

        outage_api = AdaptiveOutageResponses()
        original_gate_stop = screening._ScreeningCallGate.stop

        def stop_and_release(gate):
            original_gate_stop(gate)
            gate_stopped.set()

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(
                    screening._ScreeningCallGate,
                    "stop",
                    new=stop_and_release,
                ),
                patch.object(screening, "_update_cost_report"),
                patch("builtins.print"),
                self.assertRaisesRegex(
                    screening.UnresolvedScreeningProblems,
                    "3 consecutive recoverable",
                ),
            ):
                screening.run_full_text_track(
                    output,
                    second_packet,
                    sources,
                    chatgpt_runtime(outage_api),
                    concurrency=2,
                )
            state = json.loads(
                (output / "chatgpt_full_text_review_progress.json").read_text()
            )
            resumed_api = PromptAwareConcurrentStageResponses("full_text")
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_full_text_track(
                    output,
                    second_packet,
                    sources,
                    chatgpt_runtime(resumed_api),
                    concurrency=2,
                )

        self.assertEqual(len(outage_api.calls), 4)
        self.assertEqual(outage_api.contexts_by_call[-1], tail_ids)
        self.assertEqual(state["completed_contexts"], 0)
        self.assertEqual(state["usage"]["calls"], 1)
        self.assertEqual(len(resumed_api.calls), 4)
        self.assertEqual(packet["usage"]["calls"], 5)
        self.assertEqual(len(packet["results"]), 7)

    def test_serial_r2_checkpoint_resumes_remaining_work_concurrently(self):
        candidates = candidate_with_pmids("123", "124", "125")
        first_packet = completed_first_packet(candidates)
        serial_api = FakeResponses(
            [
                second_exclude_payload("123"),
                KeyboardInterrupt("serial R2 interrupted"),
            ]
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with (
                patch.object(screening, "_update_cost_report"),
                self.assertRaisesRegex(KeyboardInterrupt, "serial R2 interrupted"),
            ):
                screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(serial_api),
                    batch_size=1,
                    concurrency=1,
                )
            resumed_api = PromptAwareConcurrentStageResponses(
                "second",
                barrier_parties=2,
            )
            with patch.object(screening, "_update_cost_report"):
                packet = screening.run_second_track(
                    output,
                    candidates,
                    first_packet,
                    chatgpt_runtime(resumed_api),
                    batch_size=1,
                    concurrency=2,
                )

        self.assertEqual(resumed_api.max_active, 2)
        self.assertEqual(
            {tuple(contexts) for contexts in resumed_api.contexts_by_call},
            {
                ("124|Tomato|Prostate cancer",),
                ("125|Tomato|Prostate cancer",),
            },
        )
        self.assertEqual(packet["usage"]["calls"], 3)
        self.assertEqual(len(packet["results"]), 3)

    def test_second_and_full_text_stage_locks_prevent_duplicate_paid_calls(self):
        candidates = candidate()
        first_packet = completed_first_packet(candidates)
        contexts = full_text_contexts(1)
        second_packet = second_packet_for_full_text(contexts, sealed=True)
        sources = {
            "PMC123": {
                "status": "full_text",
                "text": "Complete source. " * 200,
                "error": "",
            }
        }
        for stage in ("second", "full_text"):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as temporary:
                output = Path(temporary)
                api = FakeResponses([])
                with screening._exclusive_screening_stage_lock(
                    output,
                    "chatgpt",
                    stage,
                ), self.assertRaisesRegex(RuntimeError, "already running"):
                    if stage == "second":
                        screening.run_second_track(
                            output,
                            candidates,
                            first_packet,
                            chatgpt_runtime(api),
                            concurrency=2,
                        )
                    else:
                        screening.run_full_text_track(
                            output,
                            second_packet,
                            sources,
                            chatgpt_runtime(api),
                            concurrency=2,
                        )
                self.assertEqual(api.calls, [])

    def test_strict_validation_rejects_duplicate_contexts(self):
        expected = screening.expected_contexts(candidate())
        cid = next(iter(expected))
        with self.assertRaises(screening.ScreeningValidationError):
            screening.validate_first(
                {
                    "results": [
                        {"context_id": cid, "decision": "PASS", "reason": "Relevant."},
                        {"context_id": cid, "decision": "PASS", "reason": "Relevant."},
                    ]
                },
                expected,
            )


if __name__ == "__main__":
    unittest.main()
