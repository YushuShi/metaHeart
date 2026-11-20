"""Request-only plot typography; audited statistical producers remain unchanged.

Installation is explicit and idempotent. Importing this module does not patch
plotting, recalculate estimates, or rewrite published evidence.
"""
from functools import wraps
import math
import re


def _request_state():
    from flask import current_app, g, has_request_context, request
    if (not has_request_context()
            or not current_app.extensions.get('main_plot_presentation')
            or request.method != 'POST' or request.path not in {'/analyze', '/reanalyze'}):
        return None
    if not hasattr(g, '_main_plot_presentation'):
        g._main_plot_presentation = {'measure': 'RR'}
    return g._main_plot_presentation


def _ci(values):
    try:
        values = [float(value) for value in values]
    except (TypeError, ValueError):
        return 'N/A'
    if not all(math.isfinite(value) for value in values):
        return 'N/A'
    return f'{values[0]:.3f} ({values[1]:.3f}, {values[2]:.3f})'


def install_app(app, namespace):
    """Adapt existing web renderers without changing their numerical inputs."""
    if app.extensions.get('main_plot_presentation'):
        return
    module = namespace.get('meta_analysis')
    if not callable(getattr(module, 'render_forest', None)) or not hasattr(module, 'plt'):
        return
    original = module.render_forest
    if not getattr(original, '_main_plot_presentation', False):
        @wraps(original)
        def forest(frame, *args, **kwargs):
            state = _request_state()
            if state is None:
                return original(frame, *args, **kwargs)
            # The native renderer receives exact converted estimates alongside
            # its legacy preformatted strings. Format a copy for this request.
            display = frame.copy(deep=True)
            numeric_column = kwargs['numeric_column']
            fields = ('converted_ES', 'converted_Lower_CI', 'converted_Upper_CI')
            if all(field in display for field in fields):
                display[numeric_column] = display.apply(lambda row: _ci(row[field] for field in fields), axis=1)
            header = str(kwargs.get('numeric_header') or '')
            match = re.search(r'\b(RR|OR|HR|IRR)\b', header, re.I)
            state['measure'] = match.group(1).upper() if match else 'RR'
            axis = original(display, *args, **kwargs)
            # The native logarithmic annotation column is built from est/lb/ub.
            # Keep those coordinates intact and replace only its text.
            for column in axis.figure.axes:
                if any(text.get_text() == 'Log effect (95% CI)' for text in column.texts):
                    for text in column.texts:
                        y = text.get_position()[1]
                        if isinstance(y, (int, float)) and y == int(y) and 0 <= y < len(display):
                            row = display.iloc[int(y)]
                            text.set_text(_ci(row[field] for field in ('est', 'lb', 'ub')))
            from matplotlib.ticker import FuncFormatter
            axis.xaxis.set_major_formatter(FuncFormatter(lambda value, position: f'{value:.3f}'))
            return axis
        forest._main_plot_presentation = True
        module.render_forest = forest

    # Funnel plots use pyplot's save operation rather than the forest helper.
    # The existing request locks protect pyplot; this hook only changes the
    # labels on that request's funnel immediately before its native export.
    pyplot = module.plt
    original_save = pyplot.savefig
    if not getattr(original_save, '_main_plot_presentation', False):
        @wraps(original_save)
        def savefig(*args, **kwargs):
            state = _request_state()
            if state is not None:
                for axis in pyplot.gcf().axes:
                    if axis.get_title().startswith('Funnel Plot:') and axis.get_xlabel() == 'Log Effect Size':
                        measure = state['measure']
                        axis.set_xlabel(f'ln({measure})')
                        axis.set_ylabel(f'Standard error of ln({measure})')
            return original_save(*args, **kwargs)
        savefig._main_plot_presentation = True
        pyplot.savefig = savefig
    app.extensions['main_plot_presentation'] = True
