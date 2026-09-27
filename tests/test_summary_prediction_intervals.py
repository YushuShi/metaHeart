"""Prediction intervals remain visible without changing scientific inputs."""
import copy
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scripts import build_summary_plots as plots
from scripts.plot_localization import supported_languages, text


class SummaryPredictionIntervalTests(unittest.TestCase):
    def test_saved_bounds_are_not_derived_or_mutated(self):
        for low, high in [(None, 2), (0.5, None), (float("nan"), 2),
                          (0.5, float("inf")), (-1, 2), (0, 2), (2, 1), ("n/a", 2)]:
            with self.subTest(low=low, high=high):
                row = {"lower PI RR": low, "upper PI RR": high}
                self.assertIsNone(plots.prediction_interval_bounds(row))
                axis = Mock()
                self.assertFalse(plots._draw_prediction_interval(axis, row, 2, .05, 20, color="black"))
                axis.plot.assert_not_called()
                axis.scatter.assert_not_called()
        row = {"lower PI RR": "0.5", "upper PI RR": "2.0"}
        before = dict(row)
        self.assertEqual(plots.prediction_interval_bounds(row), (.5, 2))
        self.assertEqual(row, before)

    def test_equal_ci_and_pi_have_a_distinct_visible_pi_line_and_caps(self):
        axis = Mock()
        row = {"lower PI RR": .8, "upper PI RR": 1.2}
        self.assertFalse(plots._draw_prediction_interval(axis, row, 2, .5, 2, color="black"))
        calls = axis.plot.call_args_list
        self.assertEqual(calls[0].args, ([.8, 1.2], [2.2, 2.2]))
        self.assertEqual(calls[0].kwargs["linestyle"], "--")
        self.assertGreaterEqual(calls[0].kwargs["linewidth"], 1)
        self.assertEqual(len(calls), 3)
        self.assertEqual([call.args[0] for call in calls[1:]], [[.8, .8], [1.2, 1.2]])

    def test_extreme_pi_is_marked_with_arrows_instead_of_false_endcaps(self):
        axis = Mock()
        row = {"lower PI RR": .001, "upper PI RR": 100}
        self.assertTrue(plots._draw_prediction_interval(axis, row, 1, .05, 20, color="black"))
        self.assertEqual(axis.plot.call_args.args[0], [.05, 20])
        self.assertEqual(axis.plot.call_count, 1)
        self.assertEqual({call.kwargs["marker"] for call in axis.scatter.call_args_list}, {"<", ">"})

    def test_zero_width_saved_interval_is_not_discarded(self):
        self.assertEqual(plots.prediction_interval_bounds({"lower PI RR": 1, "upper PI RR": 1}), (1, 1))

    def test_real_forest_includes_pi_in_axis_and_preserves_rows(self):
        count_column = "number estimates" if "number estimates" in plots.COLUMNS else "number studies"
        row = {"Exposure": "alcohol", count_column: 3, "Pooled RR": .8,
               "lower CI RR": .7, "upper CI RR": .9, "lower PI RR": .2,
               "upper PI RR": 8, "total N": 1000, "total Cases": 50, "category": "Other"}
        rows, saved, figures = [row], copy.deepcopy([row]), []
        def capture(fig, *args, **kwargs):
            figures.append(fig)
        with tempfile.TemporaryDirectory() as temporary, \
             patch("matplotlib.figure.Figure.savefig", capture), \
             patch.object(plots.plt, "close"), \
             patch.object(plots, "disease_label", return_value="Disease"), \
             patch.object(plots, "exposure_label", return_value="Exposure"):
            self.assertEqual(plots.forest_plot(Path(temporary) / "forest.pdf", rows, "Disease", "protective", False), 1)
        figure = figures[0]
        try:
            axis = figure.axes[1]
            self.assertLessEqual(axis.get_xlim()[0], .2)
            self.assertGreaterEqual(axis.get_xlim()[1], 8)
            pi_lines = [line for line in axis.lines if line.get_linestyle() == "--"
                        and len(set(line.get_ydata())) == 1]
            self.assertEqual(len(pi_lines), 1)
            self.assertTrue(all(math.isclose(y, 2.2) for y in pi_lines[0].get_ydata()))
            self.assertEqual(list(pi_lines[0].get_xdata()), [.2, 8])
            self.assertEqual(rows, saved)
        finally:
            plots.plt.close(figure)

    def test_all_supported_locales_explain_pi_and_availability(self):
        for locale in supported_languages(plots.REPO_ROOT):
            caption = text("prediction_interval_caption", locale)
            self.assertIn("95%", caption.replace("95%-", "95%"))
            self.assertNotEqual(caption, "prediction_interval_caption")
            if locale != "en":
                self.assertNotEqual(caption, text("prediction_interval_caption", "en"))
        self.assertIn("below CI", text("prediction_interval_caption", "en"))
        self.assertIn("where available", text("prediction_interval_caption", "en"))


    def test_checkpoint_rejects_changed_inputs_renderer_and_pdf(self):
        import json
        from scripts import refresh_summary_prediction_intervals as refresh
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            pdf = folder / "saved.pdf"
            pdf.write_bytes(b"%PDF-1.4\nverified render\n%%EOF\n")
            receipt = {"source_workbook_sha256": {"saved.xlsx": "original"},
                       "renderer_sha256": refresh.render_signature(),
                       "renders": {"spec": {"path": str(pdf), "sha256": refresh.sha(pdf)}}}
            path = folder / "checkpoint.json"
            path.write_text(json.dumps(receipt))
            self.assertEqual(len(refresh.load_checkpoint(path, {"saved.xlsx": "original"})), 1)
            with self.assertRaisesRegex(ValueError, "source or renderer"):
                refresh.load_checkpoint(path, {"saved.xlsx": "different"})
            with patch.object(refresh, "render_signature", return_value={"renderer": "different"}):
                with self.assertRaisesRegex(ValueError, "source or renderer"):
                    refresh.load_checkpoint(path, {"saved.xlsx": "original"})
            pdf.write_bytes(pdf.read_bytes() + b"changed")
            with self.assertRaisesRegex(ValueError, "checkpoint PDF"):
                refresh.load_checkpoint(path, {"saved.xlsx": "original"})

    def test_render_reuse_requires_identical_scope_language_mode_and_rows(self):
        from scripts import refresh_summary_prediction_intervals as refresh
        job = {"target": Path("first.pdf"), "rows": [{"Pooled RR": .8}],
               "disease": "Scope", "locale": "en", "mode": "no", "dietary": False,
               "direction": "protective", "count": 1}
        original = refresh.job_identity(job)
        self.assertEqual(original, refresh.job_identity({**job, "target": Path("second.pdf")}))
        for key, value in (("rows", [{"Pooled RR": .9}]), ("disease", "Other"),
                           ("locale", "nl"), ("mode", "yes"), ("dietary", True),
                           ("direction", "harmful"), ("count", 2)):
            self.assertNotEqual(original, refresh.job_identity({**job, key: value}))

    def test_inventory_matches_two_selectable_ui_modes(self):
        from scripts import refresh_summary_prediction_intervals as refresh
        paths = refresh.manifest_paths()
        self.assertEqual(len(paths), 2)
        self.assertTrue(all(path.is_file() for path in paths))
        self.assertEqual({refresh.mode_for(path, {}) for path in paths}, {"no", "yes"})
        self.assertTrue(all("provisional_ui" in str(path) or "local_screening_views" in str(path)
                            for path in paths))


if __name__ == "__main__":
    unittest.main()
