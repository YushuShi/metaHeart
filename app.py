from flask import Flask, render_template, request, jsonify, send_from_directory, has_request_context, url_for
from contextlib import contextmanager
import meta_analysis
import os
import pandas as pd
import numpy as np
import json
import yaml
import hashlib
import re
import secrets
import smtplib
import tempfile
from pathlib import Path
import threading
import time
from effect_measure import (
    DEFAULT_CARDIOVASCULAR_DISEASE,
    baseline_risk_details,
    disease_ancestors,
    load_disease_registry,
    resolve_disease,
)
from email.message import EmailMessage
from functools import partial
from datetime import datetime, timezone
from incidence_settings import (
    SOURCE_PATH as INCIDENCE_SOURCE_PATH,
    ADDITIONAL_SOURCE_PATH as ADDITIONAL_INCIDENCE_SOURCE_PATH,
    incidence_catalog, normalize_settings, resolve_incidence,
)
from case_counts import minimum_cases, project_cases
from itsdangerous import BadSignature, URLSafeSerializer
from urllib.parse import urlsplit

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows development fallback
    fcntl = None

print = partial(print, flush=True)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
from preprint_ui import (compose_preprint_view,request_bool,install_status_endpoint,
    PreprintViewError,preprint_variant_root,preprint_manifest_stamp,preprint_status,
    applicable_preprint_contexts,verify_preprint_summary_asset)
LOG_FILE = os.path.join(BASE_DIR, 'metaheart_runtime.log')

def log_event(message):
    """Write progress to stdout and the project refresh log."""
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {message}"

    # Hide verbose cache lookup prints from console unless DEBUG=true
    debug_enabled = os.environ.get('DEBUG', 'false').lower() == 'true'
    is_verbose = "Checking cache candidate:" in message or "Cache hit found:" in message
    if not is_verbose or debug_enabled:
        print(line)

    # Test clients should never mutate the tracked runtime audit log.
    flask_app = globals().get('app')
    if flask_app is not None and flask_app.testing:
        return

    try:
        with open(LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(line + "\n")
    except Exception:
        pass

# Define absolute paths for templates and static files based on current directory
try:
    TEMPLATE_DIR = os.path.join(BASE_DIR, 'templates')
    STATIC_DIR = os.path.join(BASE_DIR, 'static')
    os.makedirs(TEMPLATE_DIR, exist_ok=True)
    os.makedirs(STATIC_DIR, exist_ok=True)

    app = Flask(__name__, template_folder=TEMPLATE_DIR, static_folder=STATIC_DIR)
except Exception as e:
    # Fallback if abspath fails (rare)
    app = Flask(__name__)

install_status_endpoint(app,BASE_DIR)
@app.errorhandler(PreprintViewError)
def invalid_preprint_view(error):return jsonify(error=str(error)),409

from scripts.local_screening_view import load_view, public_coverage
LOCAL_SCREENING_VIEW = load_view(BASE_DIR)
CACHE_DIR = LOCAL_SCREENING_VIEW.get('cache_root', os.path.join(BASE_DIR, 'Cached_results'))
DATA_DIR = os.path.join(BASE_DIR, 'data')
EXPOSURE_REVISION_FILE = os.path.join(DATA_DIR, 'exposure_revision_manifest.json')
PLOT_DIR = LOCAL_SCREENING_VIEW.get('plot_root', os.path.join(BASE_DIR, 'Plot'))
SUMMARY_MANIFEST_FILE = os.path.join(PLOT_DIR, 'summary_manifest.json')
BUNDLED_VERIFICATIONS_FILE = os.path.join(DATA_DIR, 'verifications.json')
# Production deployments should point this at durable storage (for example a
# mounted Render disk). The bundled JSON remains the local-development default
# and the seed for an empty external store.
VERIFICATIONS_FILE = os.environ.get('VERIFICATIONS_FILE', BUNDLED_VERIFICATIONS_FILE)

REPORTER_COOKIE_NAME = "metaheart_reporter"
REPORTER_COOKIE_MAX_AGE = 60 * 60 * 24 * 365 * 2
REPORTER_ID_SECRET = os.environ.get("REPORTER_ID_SECRET") or secrets.token_hex(32)
REPORTER_ID_SECRET_IS_EPHEMERAL = not bool(os.environ.get("REPORTER_ID_SECRET"))
_REPORTER_SERIALIZER = URLSafeSerializer(
    REPORTER_ID_SECRET, salt="metaheart-anonymous-reviewer-v1"
)
NOTIFICATION_RETRY_SECONDS = max(
    1, int(os.environ.get("NOTIFICATION_RETRY_SECONDS", "300"))
)
_VERIFICATIONS_THREAD_LOCK = threading.RLock()

os.makedirs(CACHE_DIR, exist_ok=True)

DEFAULT_DISEASE = DEFAULT_CARDIOVASCULAR_DISEASE

SUMMARY_PLOT_NAMES = {
    'forest-protective',
    'forest-harmful',
    'forest-protective-dietary',
    'forest-harmful-dietary',
    'effect-heterogeneity',
    'egger-heterogeneity',
}
SUMMARY_PLOT_LANGUAGES = frozenset({'zh-CN', 'zh-TW', 'nl', 'ko'})


def _localized_summary_plot_path(filename, language):
    """Resolve a generated locale variant without accepting path input."""
    if language not in SUMMARY_PLOT_LANGUAGES:
        return filename
    return os.path.join('locales', language, os.path.basename(filename))

def get_scope_config():
    """Return the 16 selectable cardiovascular scopes in CSV order."""
    scopes = {}
    registry = load_disease_registry()
    children_by_parent = {}
    for record in registry:
        parent = record.get('parent_disease')
        if parent:
            children_by_parent.setdefault(str(parent), []).append(
                str(record['canonical_name'])
            )
    for record in registry:
        disease = str(record['canonical_name'])
        key = re.sub(r'[^a-zA-Z0-9]+', '_', disease.lower()).strip('_')
        scopes[key] = {
            'key': key,
            'site_id': key,
            'label': disease,
            'disease': disease,
            'endpoint_type': record.get('endpoint_type'),
            'aliases': list(record.get('aliases') or ()),
            'hierarchy_id': record.get('hierarchy_id'),
            'hierarchy_level': record.get('hierarchy_level'),
            'parent_disease': record.get('parent_disease'),
            'hierarchy_path': record.get('hierarchy_path'),
            'ancestors': list(disease_ancestors(disease)),
            'children': children_by_parent.get(disease, []),
            'baseline_risk': float(record['baseline_risk']),
            'baseline_risk_percent': float(record['baseline_risk_percent']),
            # Retain the old field name for callers copied with the framework.
            'lifetime_risk_percent': float(record['baseline_risk_percent']),
            'baseline_risk_basis': record.get('baseline_risk_basis'),
            'baseline_risk_by_gender': {
                gender: baseline_risk_details(disease, gender)
                for gender in ('male', 'female', 'mixed', 'NA')
            },
            'reported_overall_risk': record.get('reported_overall_risk'),
            'reported_male_risk': record.get('reported_male_risk'),
            'reported_female_risk': record.get('reported_female_risk'),
            'supplemental_risk_source': record.get('supplemental_risk_source'),
            'source': record.get('source'),
            'source_urls': list(record.get('source_urls') or ()),
            'reported_range_or_subgroup': record.get('reported_range_or_subgroup'),
            'index_age_years': record.get('index_age_years'),
            'risk_horizon': record.get('risk_horizon'),
            'estimate_type': record.get('estimate_type'),
            'population_context': record.get('population_context'),
            'definition_notes': record.get('definition_notes'),
            'alternative_lifetime_risk_context': record.get(
                'alternative_lifetime_risk_context'
            ),
            'subcategories': [],
        }
    return scopes


def get_major_scope_key(disease, scopes=None):
    scopes = scopes or get_scope_config()
    try:
        canonical = str(resolve_disease(disease)['canonical_name'])
    except ValueError:
        return None
    for key, scope in scopes.items():
        if canonical == scope['disease']:
            return key
    return None


def current_subexposure_mode():
    from scripts.subexposure_policy import include_mode
    if not has_request_context():
        return True
    data = request.get_json(silent=True) or {}
    value = request.args.get('include_subexposures', data.get('include_subexposures', request.cookies.get('include_subexposures')))
    return include_mode(value)


def interactive_plot_namespace(data):
    payload = json.dumps(data, sort_keys=True, default=str).encode('utf-8')
    signature = hashlib.sha256(payload).hexdigest()[:20]
    return 'subexposure_plots/' + ('yes' if current_subexposure_mode() else 'no') + '/interactive/' + signature


@app.before_request
def validate_latest_cohort_mode():
    try:
        latest_cohort_mode()
    except ValueError as exc:
        return jsonify(error=str(exc)), 400


def latest_cohort_mode():
    if not has_request_context():
        return True
    value = str(request.args.get('latest_cohort', request.args.get('keep_latest_cohort', 'yes'))).strip().lower()
    if value not in {'yes', 'true', '1', 'no', 'false', '0'}:
        raise ValueError('latest_cohort must be yes or no.')
    return True


def current_summary_root():
    mode = 'yes' if current_subexposure_mode() else 'no'
    root = os.path.join(PLOT_DIR, 'subexposures_' + mode)
    root = root if os.path.isfile(os.path.join(root, 'summary_manifest.json')) else PLOT_DIR
    root=os.path.join(root,'cohort_latest') if latest_cohort_mode() else root
    if include_preprint_mode():
        status=preprint_status(BASE_DIR)
        if not status['available']:raise PreprintViewError('Reviewed-preprint summary release is unavailable.')
        # Active views render from native rows. Archived optional PDFs and
        # their manifests belong to the earlier analysis protocol.
        if live_summary_enabled():
            return root
        if applicable_preprint_contexts(BASE_DIR,{'source_repo':'metaHeart','include_subexposures':mode}):
            from scripts.preprint_summary_paths import summary_base
            optional=summary_base(BASE_DIR,mode)
            if latest_cohort_mode():optional=optional/'cohort_latest'
            return str(preprint_variant_root(optional,True))
    return root


def current_summary_manifest_file():
    if SUMMARY_MANIFEST_FILE != os.path.join(PLOT_DIR, 'summary_manifest.json'):
        return SUMMARY_MANIFEST_FILE
    return os.path.join(current_summary_root(), 'summary_manifest.json')


from scripts.fair_quality_selection import adapt_trusted_source_rows, annotate_rows, is_fair_opt_in, prepare_quality_opt_in_rows


@app.after_request
def annotate_quality_selection(response):
    """Expose trusted Fair-only permissions without changing saved analyses."""
    if request.path in {'/analyze', '/reanalyze'} and response.is_json and response.status_code == 200:
        payload = response.get_json(silent=True)
        if isinstance(payload, dict) and isinstance(payload.get('studies'), list):
            data = request.get_json(silent=True) or {}
            trusted_rows = adapt_trusted_source_rows(payload['studies'], BASE_DIR, data.get('exposure'))
            payload['studies'] = annotate_rows(trusted_rows, data.get('exposure'))
            payload['quality_filter'] = data.get('quality_filter', 'Moderate+')
            payload['allow_fair_quality'] = is_fair_opt_in(data)
            response.set_data(app.json.dumps(payload))
    return response


def quality_request_rows(studies, data, exposure):
    """Apply the user's inclusion threshold only to trusted request copies."""
    quality = data.get('quality_filter', 'Moderate+')
    from pooling_inputs import prepare_rows
    trusted_rows = prepare_rows(adapt_trusted_source_rows(studies, BASE_DIR, exposure))
    rows = prepare_quality_opt_in_rows(
        trusted_rows, quality, allow_fair_quality=is_fair_opt_in(data), target_exposure=exposure)
    return [row for row in rows if
            (str(row.get('Quality Score') or '').strip().lower() == 'good')
            or (quality != 'Good' and str(row.get('Quality Score') or '').strip().lower() == 'moderate')
            or (is_fair_opt_in(data) and row.get('fair_quality_opted_in') is True)]


def include_preprint_mode(data=None):
    if data is not None:return request_bool((data.get('analysis_settings') or {}).get('include_preprints'))
    return request_bool(request.args.get('include_preprints')) if has_request_context() else False


def compose_heart_preprints(rows,data,disease,exposure,allow_additions=False,cache_path=None):
    enabled=include_preprint_mode(data)
    if not enabled and any(row.get('preprint_derived') is True for row in rows):
        raise PreprintViewError('Reload saved evidence with preprint recoveries turned off.')
    selector={'source_repo':'metaHeart','disease':disease,'exposure':meta_analysis.get_canonical_name(exposure),'outcome':'Incidence',
        'include_subexposures':'yes' if current_subexposure_mode() else 'no','source_variant':'combined'}
    if cache_path:selector['_cache_path']=str(Path(cache_path).resolve().relative_to(Path(BASE_DIR).resolve()))
    return compose_preprint_view(rows,BASE_DIR,enabled=enabled,selector=selector,allow_additions=allow_additions)


def requested_incidence(data, disease):
    """Every interactive request uses the selected or default finite interval."""
    settings = normalize_settings(data.get('analysis_settings', {}))
    return settings, resolve_incidence(disease, settings)


def attach_incidence(result, settings, baseline, min_cases=0):
    if settings is not None:
        from cohort_pooling import annotate_selection
        from cohort_identity import enrich_cohort_records
        if isinstance(result.get('studies'), list):
            result['studies'] = annotate_selection(enrich_cohort_records(result['studies'], repo_root=BASE_DIR), result.get('cohort_selection', {}))
            result['all_studies'] = list(result['studies'])
        result.update(analysis_settings=settings, baseline=baseline, min_cases=min_cases,
                      baseline_risk=baseline['p0'], baseline_risk_percent=baseline['risk_percent'],
                      baseline_risk_basis='selected_interval_cumulative_incidence')
        if isinstance(result.get('studies'), list):
            result['studies'] = [project_cases(row, baseline) for row in result['studies']]
    return result


_INTERACTIVE_PLOT_LOCK = threading.RLock()


def interactive_meta_analysis(*args, **kwargs):
    # Pyplot uses process-wide figures. Concurrent setting changes must not mix
    # one request's plots with another reference population's results.
    with _INTERACTIVE_PLOT_LOCK:
        return meta_analysis.perform_meta_analysis(*args, **kwargs)


@app.route('/api/incidence-catalog')
def get_incidence_catalog():
    return jsonify(incidence_catalog())


@app.route('/api/incidence', methods=['POST'])
def get_incidence():
    data = request.get_json(silent=True) or {}
    try:
        settings = normalize_settings(data.get('analysis_settings', {}))
        baseline = resolve_incidence(data.get('disease', DEFAULT_DISEASE), settings)
    except (TypeError, ValueError, KeyError) as exc:
        return jsonify(error=str(exc)), 400
    return jsonify(analysis_settings=settings, baseline=baseline)


@app.route('/api/incidence-source')
def get_incidence_source():
    sources = {'primary': INCIDENCE_SOURCE_PATH, 'additional': ADDITIONAL_INCIDENCE_SOURCE_PATH}
    path = sources.get(request.args.get('source', 'primary'))
    if path is None:
        return jsonify(error='Unknown incidence source.'), 400
    return send_from_directory(path.parent, path.name,
                               mimetype='text/csv', as_attachment=True)


@app.context_processor
def subexposure_template_context():
    mode = current_subexposure_mode()
    def mode_url(endpoint, **values):
        if endpoint in {'index', 'summary', 'summary_plot', 'summary_workbook', 'about',
                        'summary_across_cvds', 'cvd_summary_data', 'cvd_summary_download', 'cvd_summary_plot'}:
            values.setdefault('include_subexposures', 'yes' if mode else 'no')
            if latest_cohort_mode():
                values.setdefault('keep_latest_cohort', 'true')
            if include_preprint_mode():values.setdefault('include_preprints','true')
            if endpoint in {'summary_plot', 'summary_workbook'}:
                for field in SUMMARY_REFERENCE_FIELDS:
                    if field in request.args:
                        values.setdefault(field, request.args[field])
        return url_for(endpoint, **values)
    return {'include_subexposures': mode, 'subexposure_mode': 'yes' if mode else 'no', 'latest_cohort': latest_cohort_mode(), 'include_preprints':include_preprint_mode(), 'url_for': mode_url}


def load_summary_manifest():
    """Load generated cross-exposure plot metadata without trusting paths from requests."""
    manifest = load_json(current_summary_manifest_file(), {})
    if include_preprint_mode() and 'preprints_included' in Path(current_summary_root()).parts and not verify_preprint_summary_asset(current_summary_manifest_file(),BASE_DIR):
        return {'scopes':{}}
    if bool(manifest.get('keep_latest_cohort', False)) != latest_cohort_mode():
        return {'scopes': {}}
    if latest_cohort_mode():
        registry = os.path.join(BASE_DIR, 'data', 'cohort_registry.json')
        current_hash = None
        if os.path.isfile(registry):
            with open(registry, 'rb') as handle:
                current_hash = hashlib.sha256(handle.read()).hexdigest()
        if manifest.get('cohort_registry_sha256') != current_hash:
            return {'scopes': {}}
        metadata = os.path.join(BASE_DIR, 'data', 'cohort_record_metadata.json')
        metadata_hash = None
        if os.path.isfile(metadata):
            with open(metadata, 'rb') as handle:
                metadata_hash = hashlib.sha256(handle.read()).hexdigest()
        if manifest.get('cohort_record_metadata_sha256') != metadata_hash:
            return {'scopes': {}}
    return manifest if isinstance(manifest.get('scopes'), dict) else {'scopes': {}}


def summary_scope_for_label(label, manifest=None):
    manifest = manifest or load_summary_manifest()
    key = safe_path_component(label)
    scope = manifest.get('scopes', {}).get(key)
    return key, scope if isinstance(scope, dict) else None


DEVELOPER_NOTIFICATION_EMAILS = (
    "yus4011@med.cornell.edu",
    "shiyushu2006@gmail.com",
    "margauxdelporte@gmail.com",
)

CONSENSUS_FIELDS = (
    "Effect Size",
    "Lower CI",
    "Upper CI",
    "Cases",
    "Sample Size",
    "exposure_measurement_type",
)

# Model calls are isolated to the audited monthly workflow. The public web app
# is intentionally cache-only, so it cannot bypass dual screening or expose a
# non-canonical provider result.
READ_ONLY_MODE = True

def _safe_email_value(value, fallback="Not available"):
    """Return a one-line value that is safe to place in an email body."""
    text = re.sub(r"[\r\n]+", " ", str(value or "")).strip()
    return text or fallback

def first_author_last_name(study_data):
    """Extract the first author's last name from a saved study record."""
    study_data = study_data or {}
    authors = _safe_email_value(study_data.get("Authors"), fallback="")
    if authors:
        first_author = authors.split(",", 1)[0].strip()
        last_name = re.sub(r"(?:\s+[A-Z][A-Z.'-]*)+$", "", first_author).strip()
        if last_name:
            return last_name

    study_label = _safe_email_value(study_data.get("Study"), fallback="")
    if study_label:
        author_part = re.split(r"\s+et\s+al\.?|\s+\(\d{4}\)", study_label, maxsplit=1, flags=re.IGNORECASE)[0]
        last_name = re.sub(r"(?:\s+[A-Z][A-Z.'-]*)+$", "", author_part).strip()
        if last_name:
            return last_name
    return "Not available"

def _normalise_consensus_value(value):
    if value is None:
        return "none"
    text = str(value).strip().lower()
    return "none" if text in {"", "null", "none", "nan"} else text

def matching_submission_signature(submissions):
    """Return a stable signature when two distinct reporters submit a match."""
    seen = {}
    for submission in submissions or []:
        values = tuple(
            _normalise_consensus_value((submission.get("data") or {}).get(field))
            for field in CONSENSUS_FIELDS
        )
        reporter_hash = submission.get("reporter_hash")
        if not reporter_hash:
            continue
        if values in seen and seen[values] != reporter_hash:
            payload = json.dumps(dict(zip(CONSENSUS_FIELDS, values)), sort_keys=True)
            return hashlib.sha256(payload.encode("utf-8")).hexdigest()
        seen[values] = reporter_hash
    return None


def build_context_key(disease, exposure, outcome):
    """Build the one canonical key used by reads and crowdsourced writes."""
    canonical_exp = (
        meta_analysis.get_canonical_name(exposure)
        if exposure else "unknown_exposure"
    )
    parts = [disease or DEFAULT_DISEASE, canonical_exp, outcome or "incidence"]
    return "_".join(
        re.sub(r"[^a-z0-9]+", "_", str(part).casefold()).strip("_")
        for part in parts
    )


def _decode_reporter_cookie():
    """Return the server-signed anonymous browser ID, or ``None``."""
    signed_value = str(request.cookies.get(REPORTER_COOKIE_NAME) or "").strip()
    if not signed_value:
        return None
    try:
        payload = _REPORTER_SERIALIZER.loads(signed_value)
    except BadSignature:
        return None
    raw_id = payload.get("id") if isinstance(payload, dict) else None
    if not isinstance(raw_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{20,128}", raw_id):
        return None
    return raw_id


def _new_reporter_cookie():
    raw_id = secrets.token_urlsafe(24)
    return raw_id, _REPORTER_SERIALIZER.dumps({"id": raw_id})


def _reporter_identity():
    """Return a stable signed-browser identity, rejecting missing cookies."""
    raw_id = _decode_reporter_cookie()
    if raw_id is None:
        return None
    return hashlib.sha256(raw_id.encode("utf-8")).hexdigest()


def _set_reporter_cookie(response, signed_value):
    force_secure = os.environ.get("REPORTER_COOKIE_SECURE", "false").lower() == "true"
    response.set_cookie(
        REPORTER_COOKIE_NAME,
        signed_value,
        max_age=REPORTER_COOKIE_MAX_AGE,
        httponly=True,
        secure=force_secure or request.is_secure,
        samesite="Lax",
    )
    return response


def _json_response(payload, status=200):
    response = jsonify(payload)
    response.status_code = status
    return response


def _review_request_context(data):
    """Resolve untrusted review input to the same canonical scope as analyze."""
    scopes = get_scope_config()
    major_key = get_major_scope_key(data.get("disease", DEFAULT_DISEASE), scopes)
    if not major_key:
        raise ValueError("Unknown disease scope")
    disease = scopes[major_key]["disease"]

    if str(data.get("subcategory") or "").strip():
        raise ValueError("Disease subcategories are not supported in MetaHeart")

    exposure = str(data.get("exposure") or "").strip()
    if not exposure or len(exposure) > 160:
        raise ValueError("Invalid exposure")
    outcome = str(data.get("outcome") or "incidence").strip().lower()
    if outcome != "incidence":
        raise ValueError("MetaHeart supports cardiovascular disease incidence only")
    return disease, exposure, "Incidence"


def _review_origin_allowed():
    """Reject browser review mutations initiated by another web origin."""
    fetch_site = str(request.headers.get("Sec-Fetch-Site") or "").lower()
    if fetch_site == "cross-site":
        return False
    origin = str(request.headers.get("Origin") or "").strip()
    if not origin:
        return True
    try:
        return urlsplit(origin).netloc.casefold() == request.host.casefold()
    except ValueError:
        return False

def find_saved_study(pmid, exposure=None):
    """Find local author metadata when the browser did not send a study record."""
    safe_exposure = safe_path_component(meta_analysis.get_canonical_name(exposure)) if exposure else None
    search_root = os.path.join(CACHE_DIR, safe_exposure) if safe_exposure else CACHE_DIR
    if not os.path.isdir(search_root):
        return {}
    for root, _, files in os.walk(search_root):
        for filename in files:
            if not filename.endswith(".json"):
                continue
            cached = load_json(os.path.join(root, filename), {})
            for study in cached.get("studies", []) if isinstance(cached, dict) else []:
                if str(study.get("PMID")) == str(pmid):
                    return study
    return {}


def find_review_study(pmid, disease, exposure, outcome):
    """Resolve a review target from the exact saved UI context."""
    candidates = (
        get_cache_path(disease, exposure, outcome, True, False),
        get_cache_path(disease, exposure, outcome, True, True),
    )
    for cache_path in candidates:
        payload = load_json(cache_path, {})
        for study in payload.get("studies", []) if isinstance(payload, dict) else []:
            if str(study.get("PMID")) == str(pmid):
                return study
    return {}

def send_developer_notification(event_type, exposure, disease, outcome, pmid, study_data=None):
    """Email developers about a crowdsourced review trigger without changing results."""
    smtp_host = os.environ.get("SMTP_HOST")
    smtp_username = os.environ.get("SMTP_USERNAME")
    smtp_password = os.environ.get("SMTP_PASSWORD")
    smtp_from = os.environ.get("SMTP_FROM") or smtp_username
    use_ssl = os.environ.get("SMTP_USE_SSL", "false").lower() == "true"
    use_tls = os.environ.get("SMTP_USE_TLS", "true").lower() == "true"
    safe_pmid = _safe_email_value(pmid)

    if not smtp_host or not smtp_from:
        message = "SMTP_HOST and SMTP_FROM (or SMTP_USERNAME) must be configured"
        log_event(f"[MetaHeart] Developer notification not sent for PMID {safe_pmid}: {message}")
        return False, message
    try:
        smtp_port = int(os.environ.get("SMTP_PORT", "587"))
    except ValueError:
        message = "SMTP_PORT must be an integer"
        log_event(f"[MetaHeart] Developer notification not sent for PMID {safe_pmid}: {message}")
        return False, message

    event_label = {
        "matching_submissions": "Two matching crowdsourced submissions",
        "exclusion_flags": "Two or more crowdsourced exclusion flags",
    }.get(event_type, "Crowdsourced review trigger")
    author_last_name = first_author_last_name(study_data)

    email = EmailMessage()
    email["Subject"] = f"MetaHeart review requested: PMID {safe_pmid}"
    email["From"] = smtp_from
    email["To"] = ", ".join(DEVELOPER_NOTIFICATION_EMAILS)
    email.set_content(
        "A crowdsourced report requires developer review. Results were not changed.\n\n"
        f"Trigger: {event_label}\n"
        f"Exposure: {_safe_email_value(exposure)}\n"
        f"Disease: {_safe_email_value(disease)}\n"
        f"Outcome: {_safe_email_value(outcome)}\n"
        f"PMID: {safe_pmid}\n"
        f"First author last name: {_safe_email_value(author_last_name)}\n"
        f"PubMed: https://pubmed.ncbi.nlm.nih.gov/{safe_pmid}/\n"
    )

    try:
        smtp_class = smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
        with smtp_class(smtp_host, smtp_port, timeout=15) as server:
            if use_tls and not use_ssl:
                server.starttls()
            if smtp_username and smtp_password:
                server.login(smtp_username, smtp_password)
            refused = server.send_message(email)
            if refused:
                raise RuntimeError(f"SMTP rejected {len(refused)} review recipient(s)")
        log_event(f"[MetaHeart] Developer notification sent for PMID {safe_pmid}: {event_type}")
        return True, None
    except Exception as exc:
        log_event(f"[MetaHeart] Developer notification failed for PMID {safe_pmid}: {exc}")
        return False, str(exc)

def safe_path_component(value):
    """Return a stable filesystem-safe path component for cache names."""
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]", "_", str(value).lower())).strip("_")

def get_cache_path(disease, exposure, outcome, exclude_meta, use_downstream=False):
    """Construct a file path for the specific analysis cache and resolve synonyms."""
    # Resolve canonical name first to avoid DHEA vs dehydroepiandrosterone duplicate caches
    canonical_exposure = meta_analysis.get_canonical_name(exposure)
    safe_exposure = safe_path_component(canonical_exposure)

    downstream_tag = "all" if use_downstream else "core"
    safe_analysis = safe_path_component(
        f"{disease}_{outcome}_{exclude_meta}_{downstream_tag}"
    )

    if has_request_context() and bool(exclude_meta):
        from scripts.subexposure_views import cache_path, ensure_cache
        # Reviewed views are sealed, including both precomputed exposure modes.
        # A checkout changes mtimes and paths: never rebuild these on a request.
        if LOCAL_SCREENING_VIEW and os.path.abspath(CACHE_DIR) == LOCAL_SCREENING_VIEW['cache_root']:
            return str(cache_path(CACHE_DIR, disease, canonical_exposure,
                                  current_subexposure_mode(), use_downstream=use_downstream))
        return str(ensure_cache(CACHE_DIR, disease, canonical_exposure,
                               current_subexposure_mode(), use_downstream=use_downstream))
    exposure_dir = os.path.join(CACHE_DIR, safe_exposure)
    return os.path.join(exposure_dir, f"{safe_analysis}.json")

def load_json(filepath, default_val):
    if os.path.exists(filepath):
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            print(f"Error loading {filepath}: {e}")
            return default_val
    return default_val


def removed_exposure_keys():
    """Return case-folded canonical exposure labels retired by the protocol."""
    manifest = load_json(EXPOSURE_REVISION_FILE, {})
    return {
        str(value).strip().casefold()
        for value in manifest.get('removed_exposures', [])
        if str(value).strip()
    } if isinstance(manifest, dict) else set()


def is_removed_exposure(exposure):
    """Reject both a retired label and an alias resolving to that label."""
    raw = str(exposure or '').strip().casefold()
    canonical = str(meta_analysis.get_canonical_name(exposure) or '').strip().casefold()
    removed = removed_exposure_keys()
    return raw in removed or canonical in removed

def save_json(filepath, data):
    try:
        os.makedirs(os.path.dirname(filepath), exist_ok=True)
        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(sanitize_data(data), f, indent=4)
    except Exception as e:
        print(f"Error saving {filepath}: {e}")


def _load_verifications_for_update():
    """Load the writable review store, seeding it from bundled history."""
    source = VERIFICATIONS_FILE
    if not os.path.isfile(source) and source != BUNDLED_VERIFICATIONS_FILE:
        source = BUNDLED_VERIFICATIONS_FILE
    if not os.path.isfile(source):
        return {}
    with open(source, 'r', encoding='utf-8') as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError("The verification store must contain a JSON object")
    return payload


def load_verifications():
    try:
        return _load_verifications_for_update()
    except Exception as exc:
        log_event(f"[MetaHeart] Could not read verification store: {exc}")
        return {}


def _atomic_save_verifications(data):
    """Durably replace the review JSON or raise instead of claiming success."""
    directory = os.path.dirname(VERIFICATIONS_FILE) or BASE_DIR
    os.makedirs(directory, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w', encoding='utf-8', dir=directory,
            prefix='.verifications-', suffix='.tmp', delete=False,
        ) as handle:
            temporary_path = handle.name
            json.dump(sanitize_data(data), handle, indent=4)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, VERIFICATIONS_FILE)
        temporary_path = None
        if hasattr(os, 'O_DIRECTORY'):
            directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if temporary_path and os.path.exists(temporary_path):
            try:
                os.unlink(temporary_path)
            except OSError:
                pass


@contextmanager
def locked_verifications():
    """Serialize cross-thread/process review updates and commit atomically."""
    directory = os.path.dirname(VERIFICATIONS_FILE) or BASE_DIR
    os.makedirs(directory, exist_ok=True)
    lock_path = f"{VERIFICATIONS_FILE}.lock"
    with _VERIFICATIONS_THREAD_LOCK:
        with open(lock_path, 'a+', encoding='utf-8') as lock_handle:
            if fcntl is not None:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            try:
                payload = _load_verifications_for_update()
                yield payload
                _atomic_save_verifications(payload)
            finally:
                if fcntl is not None:
                    fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


def _verification_entry(verifications, pmid):
    current = verifications.get(pmid)
    if not isinstance(current, dict):
        current = {
            "context_exclusions": {},
            "contexts": {},
        }
        verifications[pmid] = current
    current.setdefault("context_exclusions", {})
    current.setdefault("contexts", {})
    return current


def _verification_context(entry, context_key):
    context = entry["contexts"].setdefault(context_key, {
        "submissions": [],
        "consensus_data": None,
        "notifications": {},
    })
    context.setdefault("submissions", [])
    context.setdefault("notifications", {})
    context["consensus_data"] = None
    return context


def _claim_notification(state, event_id):
    """Persist a delivery claim before SMTP is contacted.

    A fresh pending claim prevents parallel requests from sending the same
    message.  An abandoned claim can be retried after the bounded lease.
    """
    now = time.time()
    if state.get("sent_at"):
        return False
    pending_at = state.get("pending_at_epoch")
    try:
        pending_is_fresh = pending_at is not None and (
            now - float(pending_at) < NOTIFICATION_RETRY_SECONDS
        )
    except (TypeError, ValueError):
        pending_is_fresh = False
    if state.get("pending_event_id") and pending_is_fresh:
        return False
    try:
        if now < float(state.get("next_retry_at_epoch") or 0):
            return False
    except (TypeError, ValueError):
        pass
    state["event_id"] = event_id
    state["pending_event_id"] = event_id
    state["pending_at_epoch"] = now
    state["attempts"] = int(state.get("attempts", 0)) + 1
    return True


def _finish_notification(state, event_id, sent, error=None):
    """Record an SMTP result without persisting sensitive transport errors."""
    if state.get("pending_event_id") != event_id:
        return
    state.pop("pending_event_id", None)
    state.pop("pending_at_epoch", None)
    state["last_attempt_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if sent:
        state["sent_at"] = state["last_attempt_at"]
        state["last_error_code"] = None
        state.pop("next_retry_at_epoch", None)
    else:
        state["last_error_code"] = "delivery_failed"
        state["next_retry_at_epoch"] = time.time() + NOTIFICATION_RETRY_SECONDS
        if error:
            log_event(f"[MetaHeart] Notification delivery detail: {error}")

def sanitize_data(data):
    """Recursively replace NaN/Inf values and convert numpy types for JSON compatibility."""
    if isinstance(data, dict):
        return {k: sanitize_data(v) for k, v in data.items()}

    elif isinstance(data, list):
        return [sanitize_data(x) for x in data]
    elif isinstance(data, (np.bool_,)):
        return bool(data)
    elif isinstance(data, (np.integer,)):
        return int(data)
    elif isinstance(data, (np.floating,)):
        val = float(data)
        if np.isnan(val) or np.isinf(val):
            return None
        return val
    elif isinstance(data, float):
        if np.isnan(data) or np.isinf(data):
            return None
    return data


def normalize_gender(value):
    """Return the requested male/female/mixed/NA study-level category."""
    raw = str(value or '').strip()
    normalized = raw.casefold()
    if normalized in {'', '-', 'na', 'n/a', 'none', 'null', 'not available', 'unknown', 'unclear'}:
        return 'NA'
    if normalized in {'mixed', 'both', 'all', 'male and female', 'female and male'}:
        return 'mixed'
    has_male = bool(re.search(r'\b(?:male|males|man|men|boy|boys)\b', normalized))
    has_female = bool(re.search(r'\b(?:female|females|woman|women|girl|girls)\b', normalized))
    if has_male and has_female:
        return 'mixed'
    if has_female:
        return 'female'
    if has_male:
        return 'male'
    return 'NA'


def normalize_ethnicity(value):
    """Preserve reported ethnicity text and use NA only when it is missing."""
    raw = str(value or '').strip()
    if raw.casefold() in {'', '-', 'na', 'n/a', 'none', 'null', 'not available', 'unknown', 'unclear'}:
        return 'NA'
    return raw

@app.context_processor
def local_screening_coverage_context():
    return {'screening_coverage': public_coverage(LOCAL_SCREENING_VIEW)}


@app.context_processor
def published_update_context():
    if request.endpoint not in {'index', 'chatgpt_index'}:
        return {}
    timestamp = get_last_updated_time()
    label = datetime.utcfromtimestamp(timestamp).strftime('%Y-%m-%d %H:%M UTC') if timestamp else 'Unavailable'
    return {'published_updated_at': label}


@app.route('/')
def index():
    scopes = get_scope_config()
    response = app.make_response(
        render_template(
            'index.html',
            scope_config=scopes,
            default_disease=DEFAULT_DISEASE,
            default_scope=scopes[get_major_scope_key(DEFAULT_DISEASE, scopes)],
        )
    )
    if _decode_reporter_cookie() is None:
        _, signed_value = _new_reporter_cookie()
        _set_reporter_cookie(response, signed_value)
    return response


@app.route('/study-selection')
def study_selection():
    from study_selection import build_selection_flow
    try:
        flow = build_selection_flow(
            disease=request.args.get('disease') or DEFAULT_DISEASE, exposure=request.args.get('exposure'),
            outcome=request.args.get('outcome'), scopes=get_scope_config())
    except (OSError, ValueError, KeyError) as exc:
        return render_template('study_selection.html', flow={'available': False, 'catalog': {},
            'notes': [str(exc)]}, site_name='MetaHeart'), 400
    return render_template('study_selection.html', flow=flow, site_name='MetaHeart')


@app.route('/api/review-readiness')
def review_readiness():
    """Expose non-secret deployment checks for the review workflow."""
    smtp_from = os.environ.get("SMTP_FROM") or os.environ.get("SMTP_USERNAME")
    return jsonify({
        "durable_store_configured": os.path.abspath(VERIFICATIONS_FILE) != os.path.abspath(BUNDLED_VERIFICATIONS_FILE),
        "reporter_secret_configured": not REPORTER_ID_SECRET_IS_EPHEMERAL,
        "smtp_configured": bool(os.environ.get("SMTP_HOST") and smtp_from),
        "review_recipient_count": len(DEVELOPER_NOTIFICATION_EMAILS),
    })


def _monthly_utc(value):
    """Parse a released timestamp only when it identifies a time zone."""
    if not isinstance(value, str):
        return None
    try:
        timestamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    return timestamp.astimezone(timezone.utc) if timestamp.tzinfo else None


def monthly_update_metadata():
    """Read the deployed Actions schedule and the published monthly release receipt."""
    root = Path(BASE_DIR)
    workflow_path = root / '.github/workflows/monthly-evidence-update.yml'
    workflow = yaml.load(workflow_path.read_text(), Loader=yaml.BaseLoader)
    triggers = workflow['on']
    schedules = triggers.get('schedule', []) if isinstance(triggers, dict) else []
    receipt_path = root / 'data/monthly_automation/state.json'
    try:
        receipt = json.loads(receipt_path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        receipt = {}
    completed = None
    if isinstance(receipt, dict) and receipt.get('repository') == 'metaHeart' and receipt.get('status') == 'completed':
        completed = _monthly_utc(receipt.get('completed_at'))
    return {
        'repository': 'metaHeart', 'crons': [entry['cron'] for entry in schedules],
        'on_hold': False, 'completed_at': completed.isoformat().replace('+00:00', 'Z') if completed else None,
    }


@app.get('/api/monthly-update-status')
def monthly_update_status():
    return jsonify(monthly_update_metadata())


@app.route('/about')
def about():
    status = monthly_update_metadata()
    starts = []
    for cron in status['crons']:
        monthly = re.fullmatch(r'(\d+)\s+(\d+)\s+(\d+)\s+\*\s+\*', cron)
        if monthly:
            minute, hour, day = map(int, monthly.groups())
            starts.append(f'Day {day} of each month at {hour:02}:{minute:02} UTC')
        else:
            starts.append(cron + ' (UTC)')
    completed = _monthly_utc(status['completed_at'])
    return render_template('about.html', scope_config=get_scope_config(), starts=starts, completed=completed)


SUMMARY_REFERENCE_FIELDS = ('baseline_source', 'age', 'years', 'sex', 'manual_risk_percent')


def live_summary_enabled():
    """Only the installed evidence view supports request-time projections.

    Standalone manifest readers can still serve their own prebuilt assets.
    """
    return (CACHE_DIR == LOCAL_SCREENING_VIEW.get('cache_root')
            and PLOT_DIR == LOCAL_SCREENING_VIEW.get('plot_root')
            and SUMMARY_MANIFEST_FILE == os.path.join(PLOT_DIR, 'summary_manifest.json'))


def live_summary_scope(scope_key):
    from summary_projection import scope_for
    if scope_key not in {safe_path_component(s['disease']) for s in get_scope_config().values()}:
        return None, (jsonify(error='Unknown disease.'), 404)
    try:
        settings = requested_cvd_summary_settings()
    except (TypeError, KeyError, ValueError) as exc:
        return None, (jsonify(error=str(exc)), 400)
    try:
        return scope_for(current_cvd_summary(settings), scope_key), None
    except PreprintViewError:
        raise
    except (ValueError, OSError):
        app.logger.exception('Disease summary source unavailable')
        return None, (jsonify(error='The saved evidence could not be loaded.'), 503)


def live_summary_asset(scope_key, name, *, workbook=False):
    from summary_projection import render
    scope, error = live_summary_scope(scope_key)
    if error:
        return error
    entry = (scope or {}).get('workbooks' if workbook else 'plots', {}).get(name, {})
    if not entry.get('available'):
        return jsonify(error='This selection has no eligible results.'), 404
    language = request.args.get('lang', 'en')
    if language not in SUMMARY_PLOT_LANGUAGES:
        language = 'en'
    with _INTERACTIVE_PLOT_LOCK:
        body = render(scope, name, language, workbook=workbook)
    mime = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' if workbook else 'application/pdf'
    response = app.response_class(body, mimetype=mime)
    mode = 'yes' if current_subexposure_mode() else 'no'
    filename = f"include_subexposures_{mode}_{cvd_summary_settings_slug(scope)}_{os.path.basename(entry['filename'])}"
    response.headers.set('Content-Disposition', 'attachment' if workbook else 'inline', filename=filename)
    response.headers['Cache-Control'] = 'no-store, no-cache, max-age=0, must-revalidate'
    return response


@app.route('/summary')
def summary():
    """Show the cross-exposure summary for one supported cardiovascular scope."""
    scopes = get_scope_config()
    requested_disease = request.args.get('disease', DEFAULT_DISEASE)
    major_key = get_major_scope_key(requested_disease, scopes)
    if not major_key:
        return jsonify({"error": "Unsupported cardiovascular disease scope."}), 400
    selected_disease = scopes[major_key]['disease']
    if live_summary_enabled():
        scope_key = safe_path_component(selected_disease)
        summary_scope, error = live_summary_scope(scope_key)
        if error:
            return error
        manifest = {}
        plot_version = (summary_scope or {}).get('snapshot_id')
    else:
        manifest = load_summary_manifest()
        scope_key, summary_scope = summary_scope_for_label(selected_disease, manifest)
        plot_version = None
        if os.path.isfile(current_summary_manifest_file()):
            plot_version = int(os.path.getmtime(current_summary_manifest_file()))
    return render_template(
        'summary.html',
        selected_scope_key=scope_key,
        selected_scope_label=selected_disease,
        selected_major_key=major_key,
        scope_config=scopes,
        summary_scope=summary_scope,
        summary_settings=requested_cvd_summary_settings() if live_summary_enabled() else None,
        reference_fields=SUMMARY_REFERENCE_FIELDS,
        eligibility_note=manifest.get('eligibility_note'),
        generated_at=manifest.get('generated_at'),
        plot_version=plot_version,
    )


@app.route('/summary/plots/<scope_key>/<plot_name>')
def summary_plot(scope_key, plot_name):
    """Render the selected population or serve a standalone manifest asset."""
    if plot_name not in SUMMARY_PLOT_NAMES:
        return jsonify({"error": "Summary plot not found."}), 404
    if live_summary_enabled():
        return live_summary_asset(scope_key, plot_name)
    scope = load_summary_manifest().get('scopes', {}).get(scope_key, {})
    plot = (scope.get('plots') or {}).get(plot_name, {})
    english_filename = os.path.basename(str(plot.get('filename') or ''))
    if not plot.get('available') or not english_filename:
        return jsonify({"error": "Summary plot is not available yet."}), 404
    language = request.args.get('lang', '').strip()
    localized_filename = _localized_summary_plot_path(english_filename, language)
    declared_locales = plot.get('locales') or {}
    localized_is_declared = (
        language in SUMMARY_PLOT_LANGUAGES
        and declared_locales.get(language) == localized_filename
    )
    filename = (
        localized_filename
        if localized_is_declared and os.path.isfile(os.path.join(current_summary_root(), localized_filename))
        else english_filename
    )
    if include_preprint_mode() and 'preprints_included' in Path(current_summary_root()).parts and not verify_preprint_summary_asset(Path(current_summary_root())/filename,BASE_DIR):
        return jsonify(error='Reviewed-preprint summary asset is unavailable or stale.'),503
    if not os.path.isfile(os.path.join(current_summary_root(), filename)):
        return jsonify({"error": "Summary plot is not available yet."}), 404
    response = send_from_directory(current_summary_root(), filename, mimetype='application/pdf')
    response.headers['Cache-Control'] = 'no-store, no-cache, max-age=0, must-revalidate'
    response.headers['Pragma'] = 'no-cache'
    return response


@app.get('/summary-across-cvds')
def summary_across_cvds():
    return render_template('summary_across_cvds.html')


def current_cvd_summary(settings=None):
    from cvd_summary import load_snapshot
    if settings is None:
        settings = requested_cvd_summary_settings()
    payload = load_snapshot(current_summary_root(), current_summary_manifest_file(),
                            CACHE_DIR, current_subexposure_mode(), settings)
    if live_summary_enabled() and LOCAL_SCREENING_VIEW.get('coverage', {}).get('r3_release'):
        return {**payload, 'generated_at': LOCAL_SCREENING_VIEW['coverage']['updated_at']}
    return payload


def requested_cvd_summary_settings():
    """Normalize the finite-interval settings carried by Summary GET requests."""
    fields = (*SUMMARY_REFERENCE_FIELDS, 'keep_latest_cohort','include_preprints')
    values = {field: request.args[field] for field in fields if field in request.args}
    if 'latest_cohort' in request.args and 'keep_latest_cohort' not in values:
        values['keep_latest_cohort'] = latest_cohort_mode()
    return normalize_settings(values)


def cvd_summary_response():
    try:
        from cvd_summary import SummaryDataError
        from scripts.exposure_education import (
            ExposureEducationRegistryError,
            decorate_exposure_education_links,
            normalize_locale,
        )
    except (ImportError, OSError, ValueError):
        app.logger.exception('Across-CVD summary dependencies are unavailable')
        return None, (jsonify(error='The summary service is temporarily unavailable. Please reload the page after the application restarts.'), 503)
    try:
        settings = requested_cvd_summary_settings()
    except (TypeError, ValueError, KeyError) as exc:
        return None, (jsonify(error=str(exc)), 400)
    try:
        education_locale = normalize_locale(request.args.get('lang', 'en'))
    except ExposureEducationRegistryError as exc:
        return None, (jsonify(error=str(exc)), 400)
    try:
        payload = current_cvd_summary(settings)
        return decorate_exposure_education_links(payload, education_locale), None
    except (SummaryDataError, OSError, ValueError) as exc:
        app.logger.warning('Across-CVD summary unavailable: %s', exc)
        return None, (jsonify(error='The saved summary data could not be loaded. Please retry after the summary tables are rebuilt.'), 503)
    except Exception:
        app.logger.exception('Unexpected across-CVD summary failure')
        return None, (jsonify(error='The summary service encountered an unexpected error. Please reload the page and try again.'), 500)


def cvd_summary_settings_slug(payload):
    settings = payload['analysis_settings']
    suffix = '_cohorts_latest' if settings.get('keep_latest_cohort') else ''
    if settings['baseline_source'] == 'manual':
        risk = str(settings['manual_risk_percent']).replace('.', 'p')
        return f"manual_{risk}pct_age{settings['age']}_{settings['years']}y_{settings['sex']}{suffix}"
    return f"{settings['sex']}_age{settings['age']}_{settings['years']}y{suffix}"


@app.get('/api/summary-across-cvds')
def cvd_summary_data():
    payload, error = cvd_summary_response()
    if error:
        return error
    response = jsonify(payload)
    response.headers['Cache-Control'] = 'no-store, no-cache, max-age=0, must-revalidate'
    return response


@app.get('/summary-across-cvds/downloads/<format>')
def cvd_summary_download(format):
    if format not in {'csv', 'json'}:
        return jsonify(error='Summary download not found.'), 404
    payload, error = cvd_summary_response()
    if error:
        return error
    if format == 'json':
        response = jsonify(payload)
    else:
        from cvd_summary import as_csv
        response = app.response_class(as_csv(payload), mimetype='text/csv')
    mode = payload['include_subexposures']
    settings_slug = cvd_summary_settings_slug(payload)
    response.headers['Content-Disposition'] = f'attachment; filename="metaheart_across_cvds_{settings_slug}_subexposures_{mode}.{format}"'
    response.headers['Cache-Control'] = 'no-store, no-cache, max-age=0, must-revalidate'
    return response


@app.get('/summary-across-cvds/plots/<dataset>.<format>')
def cvd_summary_plot(dataset, format):
    if dataset not in {'combined', 'dietary'} or format not in {'svg', 'pdf'}:
        return jsonify(error='Summary plot not found.'), 404
    language = request.args.get('lang', 'en')
    if language not in {'en', *SUMMARY_PLOT_LANGUAGES}:
        return jsonify(error='Unsupported plot language.'), 400
    payload, error = cvd_summary_response()
    if error:
        return error
    if not payload['matrix']['exposure_ids']:
        return jsonify(error='No eligible exposure estimates are available for this matrix.'), 404
    from scripts.plot_cvd_summary import render_plot
    # Use the existing plot lock: matplotlib has process-wide font/figure state.
    with _INTERACTIVE_PLOT_LOCK:
        content = render_plot(payload, dataset, format, language)
    response = app.response_class(content, mimetype='image/svg+xml' if format == 'svg' else 'application/pdf')
    mode = payload['include_subexposures']
    settings_slug = cvd_summary_settings_slug(payload)
    response.headers['Content-Disposition'] = f'attachment; filename="metaheart_across_cvds_{dataset}_{settings_slug}_subexposures_{mode}_{language}.{format}"'
    response.headers['Cache-Control'] = 'no-store, no-cache, max-age=0, must-revalidate'
    response.headers['Content-Language'] = language
    return response


@app.route('/summary/workbooks/<scope_key>/<dataset>')
def summary_workbook(scope_key, dataset):
    """Download a generated combined or dietary cross-exposure workbook."""
    if dataset not in {'combined', 'dietary'}:
        return jsonify({"error": "Summary workbook not found."}), 404
    if live_summary_enabled():
        return live_summary_asset(scope_key, dataset, workbook=True)
    scope = load_summary_manifest().get('scopes', {}).get(scope_key, {})
    workbook = (scope.get('workbooks') or {}).get(dataset, {})
    filename = os.path.basename(str(workbook.get('filename') or ''))
    if not workbook.get('available') or not filename or not os.path.isfile(os.path.join(current_summary_root(), filename)):
        return jsonify({"error": "Summary workbook is not available yet."}), 404
    if include_preprint_mode() and 'preprints_included' in Path(current_summary_root()).parts and not verify_preprint_summary_asset(Path(current_summary_root())/filename,BASE_DIR):
        return jsonify(error='Reviewed-preprint summary workbook is unavailable or stale.'),503
    return send_from_directory(
        current_summary_root(),
        filename,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=('include_subexposures_yes_' if current_subexposure_mode() else 'include_subexposures_no_') + filename,
    )

@app.route('/analyze', methods=['POST'])
def analyze():
    data = request.json or {}
    disease = data.get('disease', DEFAULT_DISEASE)
    exposure = data.get('exposure', 'Coffee')
    outcome = data.get('outcome', 'Incidence')
    exclude_meta = data.get('exclude_meta', False)
    # The UI toggle is removed, so we default to False for downstream terms
    use_downstream = data.get('use_downstream', False)
    force_refresh = data.get('force_refresh', False)
    scopes = get_scope_config()
    if is_removed_exposure(exposure):
        return jsonify({"error": "This exposure has been removed from MetaHeart."}), 400
    major_key = get_major_scope_key(disease, scopes)
    if not major_key:
        return jsonify({"error": "MetaHeart supports the configured cardiovascular diseases only."}), 400
    if str(data.get('subcategory') or '').strip():
        return jsonify({"error": "Disease subcategories are not supported in MetaHeart."}), 400
    if str(outcome).strip().casefold() != "incidence":
        return jsonify({"error": "MetaHeart supports cardiovascular disease incidence only."}), 400
    outcome = "Incidence"
    selected_scope = scopes[major_key]
    disease = selected_scope['disease']
    try:
        incidence_settings, reference_baseline = requested_incidence(data, disease)
        min_cases = minimum_cases(data.get('min_cases', 0))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400

    started_at = time.time()
    log_event(
        f"[MetaHeart] Analyze request: disease={disease}, exposure={exposure}, "
        f"outcome={outcome}, exclude_meta={exclude_meta}, "
        f"force_refresh={force_refresh}, canonical_scope=audited"
    )

    best_cache_path = None
    if not force_refresh:
        # Try requested downstream setting first, then fallback to opposite
        for ds_flag in [use_downstream, not use_downstream]:
            p_path = get_cache_path(disease, exposure, outcome, exclude_meta, ds_flag)
            log_event(f"[MetaHeart] Checking cache candidate: {p_path}")
            if os.path.exists(p_path):
                best_cache_path = p_path
                log_event(f"[MetaHeart] Cache hit found: {best_cache_path}")
            if best_cache_path:
                break
    else:
        log_event("[MetaHeart] Force refresh requested but refresh is workflow-only.")
        return jsonify({"error": "Refreshing evidence is available only through the audited monthly workflow."}), 400

    recovered_empty,preprint_audit=compose_heart_preprints([],data,disease,exposure,True,cache_path=best_cache_path) if include_preprint_mode(data) else ([],{})
    if not best_cache_path and recovered_empty:
        result={'studies':recovered_empty,'preprint_recovery':preprint_audit}
    if not best_cache_path and not recovered_empty:
        log_event("[MetaHeart] No cached result found for request in read-only mode.")
        return jsonify({
            "error": (
                "No saved evidence is available for this exposure yet. "
                "MetaHeart displays only results from the audited monthly workflow."
            )
        }), 400

    if best_cache_path:
        log_event(f"[MetaHeart] Returning audited canonical cached results from {best_cache_path}")
        result = load_json(best_cache_path, {})
        from scripts.reconciled_screening_apply import valid_combined_cache
        if result.get("canonical_track") != "chatgpt" and not valid_combined_cache(result):
            log_event(f"[MetaHeart] Rejected unverified canonical cache: {best_cache_path}")
            return jsonify({"error": "The saved result lacks verified canonical screening lineage."}), 409
        screening_stats = result.get("screening_stats")
        if not screening_stats and "studies" in result:
            screening_stats = {
                "total_fetched": "N/A",
                "after_prefilter": "N/A",
                "prefilter_skip": {},
                "llm_screened_in": len(result["studies"]),
                "llm_screened_out": 0,
                "consensus_bypassed": 0,
                "extracted": len(result["studies"])
            }
        if screening_stats:
            log_event("\n" + "="*60)
            log_event("[MetaHeart] SCREENING & PIPELINE STATISTICS SUMMARY (LOADED FROM CACHE):")
            log_event(f"  - Total Articles Fetched from PubMed: {screening_stats.get('total_fetched', 0)}")
            log_event(f"  - Articles Remaining After Pre-filter: {screening_stats.get('after_prefilter', 0)}")
            skips = screening_stats.get('prefilter_skip', {})
            if skips:
                skips_str = ", ".join([f"{k}={v}" for k, v in skips.items() if v > 0])
                if skips_str:
                    log_event(f"    (Pre-filter skips: {skips_str})")
            log_event(f"  - LLM Screening:")
            log_event(f"    * Screened IN / Accepted:   {screening_stats.get('llm_screened_in', 0)}")
            log_event(f"    * Screened OUT / Rejected:  {screening_stats.get('llm_screened_out', 0)}")
            log_event(f"    * Consensus Bypassed:       {screening_stats.get('consensus_bypassed', 0)}")
            log_event(f"  - Final Extracted Studies: {screening_stats.get('extracted', 0)}")
            log_event("="*60 + "\n")

    if include_preprint_mode(data):
        result['studies'],result['preprint_recovery']=compose_heart_preprints(result.get('studies') or [],data,disease,exposure,True,cache_path=best_cache_path)
    # Inject advisory crowdsourcing counts. Reports never alter study data or results.
    review_store_available = True
    try:
        verifications = _load_verifications_for_update()
    except Exception as exc:
        review_store_available = False
        verifications = {}
        log_event(f"[MetaHeart] Review status unavailable during analyze: {exc}")
    result['review_store_available'] = review_store_available
    result['disease'] = disease
    result['outcome'] = outcome
    result['baseline_risk'] = selected_scope['baseline_risk']
    result['baseline_risk_percent'] = selected_scope['baseline_risk_percent']
    result['baseline_risk_basis'] = selected_scope['baseline_risk_basis']
    if isinstance(result.get('headline'), dict):
        result['headline']['baseline_risk'] = selected_scope['baseline_risk']
        result['headline']['baseline_risk_percent'] = selected_scope['baseline_risk_percent']
    context_key = build_context_key(disease, exposure, outcome)

    if "studies" in result:
        from pooling_inputs import prepare_rows
        from population_selection import sex_of
        from scripts.dietary_only_policy import apply_row
        saved_quality_by_pmid = {}
        result['studies'] = prepare_rows([apply_row(row, exposure) for row in result['studies']])
        for study in result['studies']:
            study['Gender'] = sex_of(study)
            study['Ethnicity'] = normalize_ethnicity(
                study.get('Ethnicity') or study.get('ethnicity')
            )
            study.update(meta_analysis.add_estimated_cases_to_row(study, disease, reference_baseline))
            meta_analysis.normalize_study_imputation_fields(study)
            if 'exposure_measurement_type' not in study or study['exposure_measurement_type'] in [None, '', '-']:
                study['exposure_measurement_type'] = 'NA'
            if 'exposure_measurement_supporting_text' not in study or study['exposure_measurement_supporting_text'] is None:
                study['exposure_measurement_supporting_text'] = ''
            if 'extraction_supporting_text' not in study or not isinstance(study.get('extraction_supporting_text'), dict):
                study['extraction_supporting_text'] = {
                    "sample_size": "",
                    "effect_size": "",
                    "effect_direction": "",
                    "p_value": "",
                    "confidence_interval": "",
                    "outcome_definition": "",
                    "exposure_definition": ""
                }
            else:
                est = study['extraction_supporting_text']
                for k in ["sample_size", "effect_size", "effect_direction", "p_value", "confidence_interval", "outcome_definition", "exposure_definition"]:
                    if k not in est or est[k] is None:
                        est[k] = ""
            pmid = str(study.get('PMID'))
            if not study.get('r3_review') and (
                not isinstance(study.get('JBI'), dict)
                or not study.get('JBI')
                or not study.get('Quality Score')
            ):
                if pmid not in saved_quality_by_pmid:
                    saved_quality_by_pmid[pmid] = find_saved_study(pmid, exposure)
                saved_study = saved_quality_by_pmid[pmid]
                for field in ('JBI', 'Quality Score', 'Quality %'):
                    if (not study.get(field)) and saved_study.get(field) not in (None, ''):
                        study[field] = saved_study[field]
            v_info = verifications.get(pmid, {})

            study['exclusions'] = 0
            study['exclusion_flags'] = 0

            if not isinstance(v_info, dict):
                v_info = {}
            context_excl = v_info.get('context_exclusions', {})
            study['exclusion_flags'] = context_excl.get(context_key, 0)

            contexts = v_info.get('contexts', {})
            current_context_data = contexts.get(context_key, {})

            if current_context_data:
                submissions = current_context_data.get('submissions', [])
            else:
                submissions = []

            study['verifications'] = len(submissions)
            if matching_submission_signature(submissions) or study['exclusion_flags'] >= 2:
                study['verification_status'] = 'review_requested'
            elif study['verifications'] > 0:
                study['verification_status'] = 'partial'
            else:
                study['verification_status'] = 'unverified'

        # Rebuild the narrative at read time so every legacy cache uses the
        # current guidance without modifying the saved analysis artifact.
        if result.get("headline"):
            result["headline"]["funnel_interpretation"] = (
                meta_analysis.get_funnel_interpretation(
                    disease,
                    exposure,
                    len(result["studies"]),
                    result["headline"].get("eggers_p"),
                    None,
                )
            )

    log_event(
        f"[MetaHeart] Analyze complete in {time.time() - started_at:.1f}s: "
        f"studies={len(result.get('studies', []))}, error={result.get('error')}"
    )
    if incidence_settings is not None:
        # Recompute from the saved original ratios. Never reuse pooled lifetime
        # results or modify authoritative evidence under a visitor's settings.
        studies = result.get('studies', [])
        selected = quality_request_rows(studies, data, exposure)
        projection = interactive_meta_analysis(
            pd.DataFrame(selected), disease, exposure, outcome=outcome,
            exclude_meta=exclude_meta, df_all=pd.DataFrame(studies),
            screening_stats=result.get('screening_stats'),
            plot_namespace=interactive_plot_namespace(data),
            reference_baseline=reference_baseline, min_cases=min_cases,
            keep_latest_cohort=incidence_settings.get("keep_latest_cohort", False),
        )
        if projection.get('error'):
            if not projection['error'].startswith('No studies with eligible'):
                return jsonify(sanitize_data(projection)), 422
            projection = {'headline': None, 'plot_url': None, 'funnel_plot_url': None,
                          'baujat_plot_url': None, 'summary_html': '<p>No studies meet the selected pooling criteria.</p>'}
        # Keep the full saved study metadata, including review and source fields.
        result.update({k: v for k, v in projection.items() if k != 'studies'})
        attach_incidence(result, incidence_settings, reference_baseline, min_cases)
    if isinstance(result, dict):
        result['include_subexposures'] = 'yes' if current_subexposure_mode() else 'no'
    return jsonify(sanitize_data(result))

@app.route('/verify', methods=['POST'])
def verify():
    if not _review_origin_allowed():
        return _json_response({"error": "Cross-site review requests are not allowed"}, status=403)
    data = request.get_json(silent=True) or {}
    pmid = str(data.get('pmid') or '').strip()
    if not re.fullmatch(r"\d{1,12}", pmid):
        return _json_response({"error": "A valid PMID is required"}, status=400)
    reporter_hash = _reporter_identity()
    if reporter_hash is None:
        return _json_response({
            "error": "Your review session is missing or invalid. Refresh the page and try again."
        }, status=428)
    try:
        disease, exposure, outcome = _review_request_context(data)
    except ValueError as exc:
        return _json_response({"error": str(exc)}, status=400)
    context_key = build_context_key(disease, exposure, outcome)
    study_data = find_review_study(
        pmid, disease, exposure, outcome
    )
    if not study_data:
        return _json_response({"error": "The article is not in this saved evidence set"}, status=404)

    should_notify = False
    notification_event_id = None
    notification_already_sent = False
    notification_pending = False

    try:
        with locked_verifications() as verifications:
            entry = _verification_entry(verifications, pmid)
            context = _verification_context(entry, context_key)

            if study_data:
                metrics = {
                    "Effect Size": study_data.get("Effect Size"),
                    "Lower CI": study_data.get("Lower CI"),
                    "Upper CI": study_data.get("Upper CI"),
                    "Cases": study_data.get("Cases"),
                    "Sample Size": study_data.get("Sample Size"),
                    "Design": study_data.get("Design"),
                    "Timing": study_data.get("Timing"),
                    "Comparison Type": study_data.get("comparison_type"),
                    "exposure_measurement_type": study_data.get("exposure_measurement_type"),
                }
                submission = next((
                    item for item in context["submissions"]
                    if item.get("reporter_hash") == reporter_hash
                ), None)
                if submission is None:
                    context["submissions"].append({
                        "reporter_hash": reporter_hash,
                        "data": metrics,
                        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    })
                else:
                    submission["data"] = metrics
                    submission["timestamp"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            matching_signature = matching_submission_signature(context["submissions"])
            notifications = context["notifications"]
            notified_signatures = notifications.setdefault(
                "matching_submission_signatures", []
            )
            matching_state = notifications.setdefault("matching_submissions", {})
            signature_events = matching_state.setdefault("events", {})
            notification_already_sent = bool(
                matching_signature and matching_signature in notified_signatures
            )
            if matching_signature and not notification_already_sent:
                event_state = signature_events.setdefault(matching_signature, {})
                notification_event_id = hashlib.sha256(
                    f"matching|{pmid}|{context_key}|{matching_signature}".encode("utf-8")
                ).hexdigest()
                should_notify = _claim_notification(
                    event_state, notification_event_id
                )
                notification_pending = not should_notify

            total_count = len(context["submissions"])
            review_requested = matching_signature is not None
    except Exception as exc:
        log_event(f"[MetaHeart] Verification write failed for PMID {pmid}: {exc}")
        return _json_response({
            "success": False,
            "error": "The verification could not be saved. Please try again.",
        }, status=500)

    notification_sent = False
    notification_error_code = None
    if should_notify and notification_event_id:
        notification_sent, transport_error = send_developer_notification(
            "matching_submissions", exposure, disease, outcome, pmid, study_data
        )
        notification_error_code = None if notification_sent else "email_unavailable"
        try:
            with locked_verifications() as verifications:
                entry = _verification_entry(verifications, pmid)
                context = _verification_context(entry, context_key)
                notifications = context["notifications"]
                notified_signatures = notifications.setdefault(
                    "matching_submission_signatures", []
                )
                matching_state = notifications.setdefault("matching_submissions", {})
                event_state = matching_state.setdefault("events", {}).setdefault(
                    matching_signature, {}
                )
                _finish_notification(
                    event_state, notification_event_id, notification_sent, transport_error
                )
                if notification_sent and matching_signature not in notified_signatures:
                    notified_signatures.append(matching_signature)
        except Exception as exc:
            # The report and pending delivery claim were already committed.
            # Keep the claim so an immediate retry cannot duplicate the email.
            log_event(
                f"[MetaHeart] Could not persist verification email result for PMID {pmid}: {exc}"
            )
            notification_pending = True

    status = "review_requested" if review_requested else "partial"
    return _json_response({
        "success": True,
        "count": total_count,
        "status": status,
        "consensus_reached": False,
        "review_requested": review_requested,
        "notification_sent": notification_sent,
        "notification_already_sent": notification_already_sent,
        "notification_pending": notification_pending,
        "notification_error_code": notification_error_code,
        "results_changed": False,
    })

@app.route('/exclude', methods=['POST'])
def exclude():
    if not _review_origin_allowed():
        return _json_response({"error": "Cross-site review requests are not allowed"}, status=403)
    data = request.get_json(silent=True) or {}
    pmid = str(data.get('pmid') or '').strip()
    if not re.fullmatch(r"\d{1,12}", pmid):
        return _json_response({"error": "A valid PMID is required"}, status=400)
    reporter_hash = _reporter_identity()
    if reporter_hash is None:
        return _json_response({
            "error": "Your review session is missing or invalid. Refresh the page and try again."
        }, status=428)
    try:
        disease, exposure, outcome = _review_request_context(data)
    except ValueError as exc:
        return _json_response({"error": str(exc)}, status=400)
    context_key = build_context_key(disease, exposure, outcome)
    study_data = find_review_study(
        pmid, disease, exposure, outcome
    )
    if not study_data:
        return _json_response({"error": "The article is not in this saved evidence set"}, status=404)

    should_notify = False
    notification_event_id = None
    notification_pending = False

    try:
        with locked_verifications() as verifications:
            entry = _verification_entry(verifications, pmid)
            context = _verification_context(entry, context_key)
            reports = context.setdefault("exclusion_reports", [])
            if not isinstance(reports, list):
                reports = []
                context["exclusion_reports"] = reports

            already_flagged = any(
                report.get("reporter_hash") == reporter_hash for report in reports
            )
            if not already_flagged:
                reports.append({
                    "reporter_hash": reporter_hash,
                    "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                })

            exclusion_count = len(reports)
            entry["context_exclusions"][context_key] = exclusion_count

            notifications = context["notifications"]
            notification_state = notifications.setdefault("exclusion_flags", {})
            if not isinstance(notification_state, dict):
                notification_state = {}
                notifications["exclusion_flags"] = notification_state
            notification_already_sent = bool(notification_state.get("sent_at"))
            if len(reports) >= 2 and not notification_already_sent:
                notification_event_id = hashlib.sha256(
                    f"exclude|{pmid}|{context_key}".encode("utf-8")
                ).hexdigest()
                should_notify = _claim_notification(
                    notification_state, notification_event_id
                )
                notification_pending = not should_notify
    except Exception as exc:
        log_event(f"[MetaHeart] Exclusion flag write failed for PMID {pmid}: {exc}")
        return _json_response({
            "success": False,
            "error": "The flag could not be saved. Please try again.",
        }, status=500)

    notification_sent = False
    notification_error_code = None
    if should_notify and notification_event_id:
        notification_sent, transport_error = send_developer_notification(
            "exclusion_flags", exposure, disease, outcome, pmid, study_data
        )
        notification_error_code = None if notification_sent else "email_unavailable"
        try:
            with locked_verifications() as verifications:
                entry = _verification_entry(verifications, pmid)
                context = _verification_context(entry, context_key)
                notifications = context["notifications"]
                notification_state = notifications.setdefault("exclusion_flags", {})
                _finish_notification(
                    notification_state, notification_event_id,
                    notification_sent, transport_error,
                )
                if notification_sent:
                    # Retain the historical marker for readers during a rolling
                    # deployment while the nested state becomes canonical.
                    notifications["exclusion_flags_sent_at"] = notification_state["sent_at"]
        except Exception as exc:
            log_event(
                f"[MetaHeart] Could not persist exclusion email result for PMID {pmid}: {exc}"
            )
            notification_pending = True

    return _json_response({
        "success": True,
        "pmid": pmid,
        "context_key": context_key,
        "exclusions": exclusion_count,
        "already_flagged": already_flagged,
        "review_requested": exclusion_count >= 2,
        "notification_sent": notification_sent,
        "notification_already_sent": notification_already_sent,
        "notification_pending": notification_pending,
        "notification_error_code": notification_error_code,
        "results_changed": False,
    })

@app.route('/reanalyze', methods=['POST'])
def reanalyze():
    data = request.json or {}
    studies = data.get('studies', [])
    scopes = get_scope_config()
    major_key = get_major_scope_key(data.get('disease', DEFAULT_DISEASE), scopes)
    if not major_key:
        return jsonify({"error": "MetaHeart supports the configured cardiovascular diseases only."}), 400
    if str(data.get('subcategory') or '').strip():
        return jsonify({"error": "Disease subcategories are not supported in MetaHeart."}), 400
    if str(data.get('outcome', 'Incidence')).strip().casefold() != "incidence":
        return jsonify({"error": "MetaHeart supports cardiovascular disease incidence only."}), 400
    disease = scopes[major_key]['disease']
    exposure = data.get('exposure', 'Custom Exposure')
    try:
        incidence_settings, reference_baseline = requested_incidence(data, disease)
        min_cases = minimum_cases(data.get('min_cases', 0))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    if is_removed_exposure(exposure):
        return jsonify({"error": "This exposure has been removed from MetaHeart."}), 400
    recovered_submissions=[row for row in studies if row.get('preprint_derived') is True]
    if recovered_submissions and not include_preprint_mode(data):
        return jsonify(error='Reload saved evidence with preprint recoveries turned off.'),400
    # A hierarchy-mode selection must resolve to this mode's saved source rows.
    if is_fair_opt_in(data) or any(isinstance(row, dict) and row.get('subexposure_projection_id') for row in studies):
        path = get_cache_path(disease, exposure, 'Incidence', True)
        packet = load_json(path, {})
        packet['studies'] = adapt_trusted_source_rows(packet.get('studies', []), BASE_DIR, exposure)
        allowed = {row.get('subexposure_projection_id'): row for row in packet.get('studies', [])}
        validated = []
        seen = set()
        for requested in studies:
            if requested.get('preprint_derived') is True:continue
            identity = requested.get('subexposure_projection_id')
            if not identity or identity not in allowed or identity in seen:
                return jsonify({'error': 'Choose saved studies from the current hierarchy view.'}), 400
            seen.add(identity)
            row = dict(allowed[identity])
            for field in ('Effect Type','Effect Size','Lower CI','Upper CI','SE','Cases','Sample Size','Participants'):
                if field in requested:row[field]=requested[field]
            validated.append(row)
        studies = validated+recovered_submissions
    source_path=get_cache_path(disease,exposure,'Incidence',True,data.get('use_downstream',False)) if include_preprint_mode(data) else None
    studies,preprint_audit=compose_heart_preprints(studies,data,disease,exposure,cache_path=source_path)
    from scripts.dietary_only_policy import apply_row
    studies = [apply_row(study, exposure) for study in studies]
    studies = quality_request_rows(studies, data, exposure)
    quality_filter = data.get('quality_filter', 'Moderate+')

    if quality_filter == 'Moderate+':
        studies = [
            study for study in studies
            if str(study.get('Quality Score') or '').strip().lower() in {'good', 'moderate'}
        ]

    studies = [
        study for study in studies
        if meta_analysis.is_eligible_effect_type(study.get('Effect Type'))
    ]

    if not studies:
        return jsonify({"error": "No studies meet the selected analysis criteria."}), 400

    # Convert list of dicts to DataFrame
    df = pd.DataFrame(studies)

    # Ensure numeric columns are floats
    numeric_cols = ['Effect Size', 'Lower CI', 'Upper CI', 'SE']
    for col in numeric_cols:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce')

    result = interactive_meta_analysis(
        df, disease, exposure, outcome="Incidence",
        exclude_meta=data.get('exclude_meta', False),
        plot_namespace=interactive_plot_namespace(data),
        reference_baseline=reference_baseline, min_cases=min_cases,
        keep_latest_cohort=incidence_settings.get("keep_latest_cohort", False),
    )
    if isinstance(result, dict):
        result['include_subexposures'] = 'yes' if current_subexposure_mode() else 'no'
        if include_preprint_mode(data):result['preprint_recovery']=preprint_audit
        attach_incidence(result, incidence_settings, reference_baseline, min_cases)
    return jsonify(sanitize_data(result))

def get_last_updated_time():
    """Find the latest modification time of any file in CACHE_DIR as a Unix timestamp."""
    if LOCAL_SCREENING_VIEW and os.path.abspath(CACHE_DIR) == LOCAL_SCREENING_VIEW['cache_root']:
        updated_at = LOCAL_SCREENING_VIEW['coverage'].get('updated_at')
        if updated_at:
            return datetime.fromisoformat(updated_at.replace('Z', '+00:00')).timestamp()
    latest_time = 0.0
    if os.path.exists(CACHE_DIR):
        for root, dirs, files in os.walk(CACHE_DIR):
            for file in files:
                if file.endswith('.json'):
                    fp = os.path.join(root, file)
                    try:
                        mtime = os.path.getmtime(fp)
                        if mtime > latest_time:
                            latest_time = mtime
                    except Exception:
                        pass
    return latest_time if latest_time > 0 else None

@app.route('/api/config')
def get_config():
    """Return read-only status plus the supported diseases and cached exposures."""
    exposures = []
    if os.path.exists(CACHE_DIR):
        for d in os.listdir(CACHE_DIR):
            d_path = os.path.join(CACHE_DIR, d)
            if os.path.isdir(d_path):
                try:
                    if any(f.endswith('.json') for f in os.listdir(d_path)):
                        exposures.append(d)
                except Exception:
                    pass
    disease_scopes = list(get_scope_config().values())
    return jsonify({
        "read_only": READ_ONLY_MODE,
        "cached_exposures": sorted(exposures),
        "screening_coverage": public_coverage(LOCAL_SCREENING_VIEW),
        "last_updated": get_last_updated_time(),
        "default_disease": DEFAULT_DISEASE,
        "outcomes": ["Incidence"],
        "diseases": disease_scopes,
    })


@app.route('/api/diseases')
def get_diseases():
    """Expose the ordered registry values used by the disease selector."""
    return jsonify({
        "default_disease": DEFAULT_DISEASE,
        "outcomes": ["Incidence"],
        "diseases": list(get_scope_config().values()),
    })

@app.route('/api/synonyms')
def get_synonyms():
    """Return current and both additional vocabularies for UI synonym hints."""
    removed = removed_exposure_keys()
    raw_synonyms = load_json(os.path.join(DATA_DIR, 'synonyms_cache.json'), {})
    synonyms = {}
    if isinstance(raw_synonyms, dict):
        for name, raw in raw_synonyms.items():
            if str(name).strip().casefold() in removed:
                continue
            entry = raw if isinstance(raw, dict) else {'core': raw}
            normalized = dict(entry)
            for field in ('core', 'downstream', 'excluded'):
                value = normalized.get(field)
                if isinstance(value, list):
                    normalized[field] = ', '.join(map(str, value))
            synonyms[str(name)] = normalized
    for filename in ('additionalExposure.json', 'additionalExposureV2.json'):
        additional = load_json(os.path.join(DATA_DIR, filename), {})
        if not isinstance(additional, dict):
            continue
        for name, raw in additional.items():
            if str(name).strip().casefold() in removed:
                continue
            entry = raw if isinstance(raw, dict) else {'core': raw}
            normalized = {}
            for source, target in (
                ('core', 'core'),
                ('guarded', 'downstream'),
                ('downstream', 'downstream'),
            ):
                value = entry.get(source)
                if value and target not in normalized:
                    normalized[target] = (
                        ', '.join(map(str, value)) if isinstance(value, list) else str(value)
                    )
            normalized.setdefault('core', str(name))
            normalized.setdefault('downstream', '')
            synonyms.setdefault(str(name), normalized)
    return jsonify(synonyms)


@app.route('/api/exposures')
def get_exposures():
    """Return the collision-deduped three-catalog union used by the UI."""
    removed = removed_exposure_keys()
    current = load_json(os.path.join(STATIC_DIR, 'exposures.json'), [])
    values = [
        str(value) for value in current
        if str(value).strip().casefold() not in removed
    ] if isinstance(current, list) else []
    seen = {value.casefold() for value in values}
    for filename in ('additionalExposure.json', 'additionalExposureV2.json'):
        additional = load_json(os.path.join(DATA_DIR, filename), {})
        if not isinstance(additional, dict):
            continue
        for name in additional:
            canonical = str(name)
            if canonical.casefold() not in seen and canonical.casefold() not in removed:
                values.append(canonical)
                seen.add(canonical.casefold())
    return jsonify(values)

@app.route('/static/<path:filename>')
def serve_static(filename):
    return send_from_directory(STATIC_DIR, filename)

from sample_size_summary import install_app as install_sample_size_summary
install_sample_size_summary(app, globals())

if __name__ == '__main__':
    # Keep local apps on separate ports; preserve PORT for hosted deployments.
    port = int(os.environ.get('PORT', 5005))
    host = '0.0.0.0' if 'PORT' in os.environ else '127.0.0.1'
    print(f'Starting MetaHeart. Open http://127.0.0.1:{port}', flush=True)
    # Disable the reloader so that mid-analysis .pyc file generation in stdlib (like xml.sax) doesn't restart the server
    app.run(host=host, port=port, debug=False, use_reloader=False)
