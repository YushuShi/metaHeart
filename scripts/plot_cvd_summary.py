"""Vector exports of the same classified cells shown on Summary across CVDs."""
from __future__ import annotations

import io
import json
import unicodedata

import matplotlib
matplotlib.use('Agg')
from matplotlib import pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.lines import Line2D

from cvd_summary import COLORS, LABELS, ROOT, radius_px
from scripts.plot_localization import font_family


def _wrap(text, width):
    """Wrap long labels, including CJK, without losing any characters."""
    words = text.split(' ') if ' ' in text else list(text)
    separator = ' ' if ' ' in text else ''
    lines, line = [], ''
    for word in words:
        candidate = line + (separator if line else '') + word
        length = sum(2 if unicodedata.east_asian_width(c) in {'W', 'F'} else 1 for c in candidate)
        if line and length > width:
            lines.append(line)
            line = word
        else:
            line = candidate
    return '\n'.join([*lines, line])


def build_figure(payload, dataset, rows, language='en', page=None):
    translations = json.loads((ROOT / 'static/i18n-translations.json').read_text())
    def t(source, **values):
        text = translations.get(source, {}).get(language, source) if language != 'en' else source
        return text.format(**values)

    ids = set(payload['matrix']['disease_ids'])
    diseases = [d for d in payload['diseases'] if d['id'] in ids]
    pairs = {(r['exposure_id'], r['disease_id']): r for r in payload['results']}
    top_to_bottom_labels = language in {'zh-CN', 'zh-TW', 'ko'}
    label_rotation = -55 if top_to_bottom_labels else 55
    label_alignment = 'right' if top_to_bottom_labels else 'left'
    width = max(11.7, 4.3 + len(diseases) * .7)
    height = 8.3 if page else max(7, 3.7 + len(rows) * .32)
    left, right, top, bottom = 3.05, 1.1, 2.95, .7
    fig = plt.figure(figsize=(width, height), facecolor='white')
    ax = fig.add_axes([left/width, bottom/height, (width-left-right)/width, (height-top-bottom)/height])
    ax.set_xlim(-.5, len(diseases)-.5)
    ax.set_ylim(len(rows)-.5, -.5)
    ax.set_axisbelow(True)
    previous = None
    for y, row in enumerate(rows):
        if y % 2 == 0:
            ax.axhspan(y-.5, y+.5, color='#F9F6F4', zorder=0)
        if y and previous != row['category']:
            ax.axhline(y-.5, color='#C9BBB6', linewidth=.7)
        previous = row['category']
    for x in range(len(diseases)):
        ax.axvline(x, color='#E7DFDC', linewidth=.5)
    for y, row in enumerate(rows):
        for x, disease in enumerate(diseases):
            estimate = pairs.get((row['id'], disease['id']), {}).get(dataset)
            if not estimate or not estimate['direction']:
                continue
            diameter_points = 2 * estimate['radius_px'] * 72 / 96
            artist = ax.scatter(x, y, s=diameter_points**2, color='#000080' if estimate.get('preprint_sources') else estimate['color'], edgecolors=estimate['color'] if estimate.get('preprint_sources') else 'none', zorder=3)
            artist.set_gid(f'cell-{row["id"]}-{disease["id"]}')
    ax.set_yticks(range(len(rows)), [_wrap(t(e['label']), 43) for e in rows], fontsize=8.5)
    for label, row in zip(ax.get_yticklabels(), rows):
        label.set_color(row['color'])
    ax.set_xticks(range(len(diseases)), [_wrap(t(d['label']), 34) for d in diseases],
                  fontsize=8, rotation=label_rotation, ha=label_alignment,
                  rotation_mode='anchor')
    ax.xaxis.tick_top()
    ax.tick_params(axis='both', length=0, pad=7)
    for spine in ax.spines.values():
        spine.set_visible(False)
    fig.text(.04, 1-.27/height, 'MetaHeart · ' + t('Summary across CVDs'), fontsize=15, va='top', color='#382C29')
    subtitle = t('All exposure measurements' if dataset == 'combined' else 'Dietary intake or supplement')
    subtitle += ' · ' + t('Include subexposures: {mode}', mode=t('Yes' if payload['include_subexposures'] == 'yes' else 'No'))
    if page:
        subtitle += ' · ' + t('Page {page} of {pages}', page=page[0], pages=page[1])
    fig.text(.04, 1-.59/height, subtitle, fontsize=9, va='top', color='#685C58')
    for i, direction in enumerate(('lower', 'lower_significant', 'higher', 'higher_significant')):
        x, y = .05 + (i % 2) * .47, 1-(.99 + (i // 2) * .24)/height
        fig.add_artist(Line2D([x], [y], marker='o', markersize=7, color=COLORS[direction],
                              linestyle='None', transform=fig.transFigure))
        fig.text(x+.015, y, t(LABELS[direction]), fontsize=7.5, va='center', color='#685C58')
    fig.text(.05, 1-1.56/height, t('Studies'), fontsize=8, va='center', color='#685C58')
    for i, count in enumerate((3, 10, 30, 100)):
        x, y = .145 + i*.075, 1-1.56/height
        fig.add_artist(Line2D([x], [y], marker='o', markersize=2*radius_px(count)*72/96,
                              markeredgewidth=0, color='#8C8B91', linestyle='None', transform=fig.transFigure))
        fig.text(x+.017, y, '1–3' if count == 3 else '100+' if count == 100 else str(count), fontsize=7.5, va='center')
    settings = payload['analysis_settings']
    source = (f"manual {settings['manual_risk_percent']}%" if settings['baseline_source'] == 'manual'
              else 'disease-specific incidence tables')
    settings_note = (f"Request-time RR pooling · {settings['sex']} · starting age {settings['age']} · "
                     f"{settings['years']} years · {source} · include subexposures: {payload['include_subexposures']}")
    if payload.get('analysis_settings',{}).get('include_preprints'):settings_note+=' · Navy: preprint-derived evidence (not peer reviewed)'
    fig.text(.04, .34/height, settings_note, fontsize=7, color='#685C58')
    fig.text(.04, .13/height, t('At least 2 exact saved evidence estimates per dot. Parent CVDs and subtypes may share studies.'), fontsize=7, color='#685C58')
    return fig


def render_plot(payload, dataset, format, language='en'):
    if dataset not in {'combined', 'dietary'} or format not in {'svg', 'pdf'}:
        raise ValueError('Unsupported matrix export.')
    ids = set(payload['matrix']['exposure_ids'])
    rows = [e for e in payload['exposures'] if e['id'] in ids]
    output = io.BytesIO()
    with plt.rc_context({'font.family': font_family(language), 'axes.unicode_minus': False,
                         'pdf.fonttype': 42, 'svg.fonttype': 'path' if language in {'zh-CN', 'zh-TW', 'ko'} else 'none'}):
        if format == 'svg':
            fig = build_figure(payload, dataset, rows, language)
            try:
                fig.savefig(output, format='svg', metadata={'Date': None})
            finally:
                plt.close(fig)
        else:
            pages = [rows[i:i+16] for i in range(0, len(rows), 16)]
            with PdfPages(output, metadata={'Title': 'MetaHeart — Summary across CVDs', 'CreationDate': None}) as pdf:
                for i, page_rows in enumerate(pages, 1):
                    fig = build_figure(payload, dataset, page_rows, language, (i, len(pages)))
                    try:
                        pdf.savefig(fig)
                    finally:
                        plt.close(fig)
    return output.getvalue()
