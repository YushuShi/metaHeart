"""Optional reviewed-source summaries live outside the sealed interim view."""
from pathlib import Path


def summary_base(repo_root, mode):
    if mode not in {'yes', 'no'}:
        raise ValueError('include_subexposures must be yes or no')
    return Path(repo_root) / 'Plot' / 'preprint_recovery' / ('subexposures_' + mode)


def output_root(repo_root, cache_root, requested_root):
    """Keep explicit staging outputs; redirect a sealed native view only."""
    root = Path(repo_root).resolve()
    requested = Path(requested_root)
    sealed = root / 'data' / 'local_screening_views'
    if requested.resolve().is_relative_to(sealed):
        mode = next((part for part in reversed(Path(cache_root).parts) if part in {'yes', 'no'}), 'yes')
        target = summary_base(root, mode)
        return target / 'cohort_latest' if requested.name == 'cohort_latest' else target
    return requested
