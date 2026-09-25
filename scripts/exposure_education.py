"""Curated educational links for exposure labels in the dot-table UI.

The registry is intentionally separate from evidence caches: these links explain
an exposure and are not evidence for an effect estimate.  Every URL is reviewed
before it is enabled.  A newly catalogued exposure therefore resolves to no link
until its stable identifier is added to the registry and its source is reviewed.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

from scripts.exposure_taxonomy import key


ROOT = Path(__file__).resolve().parents[1]
REGISTRY_PATH = ROOT / "data" / "exposure_education_links.json"
SUPPORTED_LOCALES = ("en", "zh-CN", "zh-TW", "ko", "nl")
LINKED_POLICIES = frozenset({"official_source", "regional_wikipedia"})
POLICIES = frozenset({"no_link", "needs_review", *LINKED_POLICIES})


class ExposureEducationRegistryError(ValueError):
    """Raised when the checked-in educational-link registry is malformed."""


def _validate_link(exposure_id: str, locale: str, link: object, policy: str) -> None:
    if locale not in SUPPORTED_LOCALES:
        raise ExposureEducationRegistryError(
            f"Unsupported locale {locale!r} for exposure {exposure_id!r}."
        )
    if not isinstance(link, dict) or set(link) != {"url", "source"}:
        raise ExposureEducationRegistryError(
            f"Link {exposure_id!r}/{locale!r} must contain only url and source."
        )
    parsed = urlparse(str(link.get("url") or ""))
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise ExposureEducationRegistryError(
            f"Link {exposure_id!r}/{locale!r} must be an absolute HTTPS URL."
        )
    source = str(link.get("source") or "").strip()
    if not source:
        raise ExposureEducationRegistryError(
            f"Link {exposure_id!r}/{locale!r} must name its source."
        )
    hostname = (parsed.hostname or "").casefold()
    official_source_matches_host = {
        "NIH": hostname == "search.nih.gov",
        "NIH Office of Dietary Supplements": hostname == "ods.od.nih.gov",
        "MedlinePlus": hostname == "medlineplus.gov",
    }
    if policy == "official_source" and not official_source_matches_host.get(source, False):
        raise ExposureEducationRegistryError(
            f"Official link {exposure_id!r}/{locale!r} has a source/domain mismatch."
        )
    if policy == "regional_wikipedia" and not (
        source == "Wikipedia" and hostname.endswith(".wikipedia.org")
    ):
        raise ExposureEducationRegistryError(
            f"Regional link {exposure_id!r}/{locale!r} must use Wikipedia."
        )


@lru_cache(maxsize=4)
def _load_registry(path_string: str, mtime_ns: int, size: int) -> dict:
    del mtime_ns, size  # Included in the cache key so edits invalidate the load.
    path = Path(path_string)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ExposureEducationRegistryError(
            "The exposure educational-link registry could not be loaded."
        ) from exc

    if payload.get("schema_version") != 1:
        raise ExposureEducationRegistryError("Unsupported educational-link registry schema.")
    if payload.get("supported_locales") != list(SUPPORTED_LOCALES):
        raise ExposureEducationRegistryError("Educational-link locales do not match the app.")
    default = payload.get("default_policy")
    if not isinstance(default, dict) or default.get("policy") != "needs_review":
        raise ExposureEducationRegistryError("New exposures must default to needs_review.")
    entries = payload.get("entries")
    if not isinstance(entries, dict):
        raise ExposureEducationRegistryError("Educational-link entries must be an object.")

    for exposure_id, entry in entries.items():
        if key(exposure_id) != exposure_id:
            raise ExposureEducationRegistryError(
                f"Exposure registry key {exposure_id!r} is not a stable normalized identifier."
            )
        if not isinstance(entry, dict) or entry.get("policy") not in POLICIES:
            raise ExposureEducationRegistryError(
                f"Exposure registry entry {exposure_id!r} has an unsupported policy."
            )
        if key(entry.get("label")) != exposure_id:
            raise ExposureEducationRegistryError(
                f"Exposure registry entry {exposure_id!r} has a mismatched label."
            )
        if not str(entry.get("reason") or "").strip():
            raise ExposureEducationRegistryError(
                f"Exposure registry entry {exposure_id!r} must record a policy reason."
            )
        links = entry.get("links")
        if not isinstance(links, dict):
            raise ExposureEducationRegistryError(
                f"Exposure registry entry {exposure_id!r} must contain a links object."
            )
        if entry["policy"] not in LINKED_POLICIES and links:
            raise ExposureEducationRegistryError(
                f"Unlinked exposure {exposure_id!r} cannot contain URLs."
            )
        if entry["policy"] in LINKED_POLICIES and "en" not in links:
            raise ExposureEducationRegistryError(
                f"Linked exposure {exposure_id!r} must contain an English fallback."
            )
        for locale, link in links.items():
            _validate_link(exposure_id, locale, link, entry["policy"])
    return payload


def load_registry(path: Path = REGISTRY_PATH) -> dict:
    """Load and validate the registry, invalidating the cache after file edits."""
    stat = path.stat()
    return _load_registry(str(path.resolve()), stat.st_mtime_ns, stat.st_size)


def normalize_locale(locale: object) -> str:
    value = str(locale or "en").strip()
    if value not in SUPPORTED_LOCALES:
        raise ExposureEducationRegistryError("Unsupported education-link language.")
    return value


def policy_for(exposure_id: object, registry: dict | None = None) -> dict:
    """Return an explicit entry or the safe needs-review default for a new ID."""
    payload = registry or load_registry()
    entry = payload["entries"].get(key(exposure_id))
    if entry is not None:
        return entry
    return {
        "label": str(exposure_id),
        "policy": payload["default_policy"]["policy"],
        "reason": payload["default_policy"]["reason"],
        "links": {},
    }


def resolve_exposure_education_link(
    exposure_id: object,
    locale: object = "en",
    registry: dict | None = None,
) -> dict | None:
    """Resolve one reviewed URL, falling back to English when necessary."""
    requested_locale = normalize_locale(locale)
    entry = policy_for(exposure_id, registry)
    if entry["policy"] not in LINKED_POLICIES:
        return None
    links = entry.get("links") or {}
    selected_locale = requested_locale if requested_locale in links else "en"
    selected = links.get(selected_locale)
    if not selected:
        return None
    return {
        "url": selected["url"],
        "source": selected["source"],
        "locale": requested_locale,
        "fallback_locale": None if selected_locale == requested_locale else selected_locale,
    }


def decorate_exposure_education_links(payload: dict, locale: object = "en") -> dict:
    """Return a shallow payload copy with a link (or null) on every exposure."""
    requested_locale = normalize_locale(locale)
    registry = load_registry()
    return {
        **payload,
        "exposures": [
            {
                **exposure,
                "education_link": resolve_exposure_education_link(
                    exposure.get("id"), requested_locale, registry
                ),
            }
            for exposure in payload.get("exposures", [])
        ],
    }
