"""Display-only forest layout and bibliographic labels for the interactive UI."""
import math
import re
import textwrap

PLOT_LAYOUT_VERSION = 'forest-wide-baujat-inline-2026-09-07'


def study_label(study, fallback='Study'):
    original = str(study.get('Study') or study.get('group') or fallback)
    author = study.get('Authors') or study.get('Author') or ''
    if isinstance(author, (list, tuple)):
        author = author[0] if author else ''
    author = str(author).split(',')[0].strip()
    if not author or author.casefold() in {'nan', 'none', 'na'}:
        author = re.split(r'\bet\s+al\.?|\(|\[|—', original, maxsplit=1, flags=re.I)[0].strip()
    surname = re.sub(r'(?:\s+[A-Z](?:\.?[A-Z])*\.?)+$', '', author).strip() or author
    year_match = re.search(r'\b(?:18|19|20)\d{2}\b', str(study.get('Year') or original))
    pmid = str(study.get('PMID') or '').removesuffix('.0').strip()
    if not pmid.isdigit():
        match = re.search(r'PMID\s*:?\s*(\d+)', original, re.I)
        pmid = match.group(1) if match else ''
    return (surname or original) + (f' ({year_match.group(0)})' if year_match else '') + (f' [PMID: {pmid}]' if pmid else '') + (' [preprint]' if study.get('preprint_derived') is True else '')


def render_forest(frame, *, xlabel, title, numeric_column, numeric_header, height):
    """Preserve saved numerical values while giving the graph a larger column."""
    from matplotlib.figure import Figure
    show_log = xlabel.lower().startswith('log ')
    figure = Figure(figsize=(13.5 if show_log else 12, height), layout='constrained')
    grid = figure.add_gridspec(1, 4 if show_log else 3, width_ratios=[4.2, 5.1, 1.8] + ([1.8] if show_log else []))
    names = figure.add_subplot(grid[0, 0])
    axis = figure.add_subplot(grid[0, 1], sharey=names)
    numbers = figure.add_subplot(grid[0, 2], sharey=names)
    names.set(ylim=(len(frame) - .4, -1.1), xlim=(0, 1))
    names.axis('off')
    numbers.axis('off')
    numbers.set_xlim(0, 1)
    logs = figure.add_subplot(grid[0, 3], sharey=names) if show_log else None
    if logs is not None:
        logs.axis('off')
        logs.set_xlim(0, 1)
        logs.text(.02, -.8, 'Log effect (95% CI)', weight='bold', fontsize=9)
    names.text(0, -.8, 'Study', weight='bold', fontsize=9)
    numbers.text(.02, -.8, numeric_header, weight='bold', fontsize=9)
    for y, (_, row) in enumerate(frame.iterrows()):
        label = str(row.get('label') or row.get('group') or study_label(row))
        if row.get('preprint_derived') is True and '[preprint]' not in label:label+=' [preprint]'
        source_color='#000080' if row.get('preprint_derived') is True else '#377d97'
        names.text(0,y,textwrap.fill(label,54,break_long_words=False),va='center',fontsize=8,**({'color':'#000080'} if row.get('preprint_derived') is True else {}))
        point, low, high = (float(row[key]) for key in ('est', 'lb', 'ub'))
        if all(math.isfinite(value) for value in (point, low, high)):
            axis.plot([low, high], [y, y], color=source_color)
            axis.plot([point], [y], marker='o', color=source_color)
        numbers.text(.02, y, str(row[numeric_column]), va='center', fontsize=8)
        if logs is not None:
            logs.text(.02, y, f'{point:.2f} ({low:.2f}, {high:.2f})', va='center', fontsize=8)
    axis.tick_params(axis='y', left=False, labelleft=False)
    axis.axvline(0, color='#777777', linestyle='--', linewidth=1)
    axis.set_xlabel(xlabel)
    axis.grid(axis='x', color='#e2e8f0', linestyle=':', linewidth=.7)
    figure.suptitle(title, fontsize=12)
    return axis
