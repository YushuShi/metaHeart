"""The native web renderer changes labels while preserving its plot inputs."""
import copy
import inspect
import io
import math
from types import SimpleNamespace

import pandas as pd
import pytest
from flask import Flask
import matplotlib.pyplot as plt

from scripts.interactive_plot_layout import render_forest
from main_plot_presentation import install_app


def _frame():
    return pd.DataFrame([{'group': 'Example study', 'label': 'Example study',
        'converted_ES': 1.234567, 'converted_Lower_CI': .9123456, 'converted_Upper_CI': 2.345678,
        'est': math.log(1.234567), 'lb': math.log(.9123456), 'ub': math.log(2.345678),
        'Effect (95% CI)': '1.23 (0.91, 2.35)'}])


def _render(module, frame, measure='RR'):
    return module.render_forest(frame, xlabel=f'Log {measure} (95% CI)', title='Forest Plot: Example',
        numeric_column='Effect (95% CI)', numeric_header=f'{measure} (95% CI)', height=3.5)


@pytest.mark.parametrize('measure', ['RR', 'OR'])
def test_native_web_forest_has_three_decimal_annotations_and_unmodified_coordinates(measure):
    app = Flask(__name__)
    module = SimpleNamespace(render_forest=render_forest, plt=plt)
    before = inspect.signature(module.render_forest)
    install_app(app, {'meta_analysis': module})
    installed = module.render_forest
    install_app(app, {'meta_analysis': module})
    assert module.render_forest is installed
    assert inspect.signature(module.render_forest) == before
    frame = _frame()
    untouched = frame.copy(deep=True)
    with app.test_request_context('/analyze', method='POST'):
        axis = _render(module, frame, measure)
        texts = [text.get_text() for column in axis.figure.axes for text in column.texts]
        assert '1.235 (0.912, 2.346)' in texts
        assert '0.211 (-0.092, 0.853)' in texts
        assert list(axis.lines[0].get_xdata()) == pytest.approx([frame.iloc[0]['lb'], frame.iloc[0]['ub']])
        axis.figure.savefig(io.BytesIO(), format='png')
        plt.close(axis.figure)
    pd.testing.assert_frame_equal(frame, untouched)
    with app.test_request_context('/summary', method='GET'):
        axis = _render(module, frame, measure)
        assert '1.23 (0.91, 2.35)' in [text.get_text() for column in axis.figure.axes for text in column.texts]
        plt.close(axis.figure)


@pytest.mark.parametrize('measure', ['RR', 'OR'])
def test_native_funnel_export_names_the_actual_log_measure_without_changing_points(measure):
    app = Flask(__name__)
    module = SimpleNamespace(render_forest=render_forest, plt=plt)
    install_app(app, {'meta_analysis': module})
    with app.test_request_context('/reanalyze', method='POST'):
        forest = _render(module, _frame(), measure)
        plt.close(forest.figure)
        figure, axis = plt.subplots()
        points = axis.scatter([-.2, .3], [.1, .2])
        untouched = points.get_offsets().copy()
        axis.set(xlabel='Log Effect Size', ylabel='Standard Error', title='Funnel Plot: Example')
        plt.savefig(io.BytesIO(), format='png')
        assert axis.get_xlabel() == f'ln({measure})'
        assert axis.get_ylabel() == f'Standard error of ln({measure})'
        assert (points.get_offsets() == untouched).all()
        plt.close(figure)


def test_continuous_funnel_labels_remain_on_the_native_effect_scale():
    app = Flask(__name__)
    module = SimpleNamespace(render_forest=render_forest, plt=plt)
    install_app(app, {'meta_analysis': module})
    with app.test_request_context('/analyze', method='POST'):
        figure, axis = plt.subplots()
        axis.set(xlabel='Mean difference effect size', title='Funnel Plot: Example')
        plt.savefig(io.BytesIO(), format='png')
        assert axis.get_xlabel() == 'Mean difference effect size'
        plt.close(figure)
