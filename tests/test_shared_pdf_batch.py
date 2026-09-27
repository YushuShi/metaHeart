"""Batch export preserves PDF rendering and defers receipts until flush."""
import tempfile
import unittest
from pathlib import Path

try:
    import fitz
except ImportError:
    fitz = None
import matplotlib as mpl
from matplotlib import pyplot as plt
from matplotlib.figure import Figure

from scripts.shared_pdf_batch import SharedPdfBatch


class SharedPdfBatchTests(unittest.TestCase):
    @unittest.skipIf(fitz is None, 'Optional batch export requires PyMuPDF')
    def test_type42_context_survives_renderer_exit_with_identical_page(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            separate, grouped = root / 'separate.pdf', root / 'grouped.pdf'
            batch = SharedPdfBatch(Figure.savefig)
            figure, axis = plt.subplots(figsize=(3, 2))
            try:
                axis.plot([.5, 2], [1, 1], linestyle='--')
                axis.set_title('Saved 95% prediction interval')
                with mpl.rc_context({'pdf.fonttype': 42}):
                    figure.savefig(separate, bbox_inches='tight')
                    batch.add_page(figure, grouped, bbox_inches='tight')
                self.assertEqual(batch.pending_count, 1)
                self.assertFalse(grouped.exists())
                with mpl.rc_context({'pdf.fonttype': 3}):
                    self.assertEqual(batch.flush(), [grouped])
                self.assertEqual(batch.pending_count, 0)
                self.assertEqual(batch.flush(), [])
                with fitz.open(separate) as before, fitz.open(grouped) as after:
                    self.assertEqual(before[0].rect, after[0].rect)
                    self.assertEqual(before[0].get_text(), after[0].get_text())
                    self.assertEqual(before[0].get_pixmap().samples, after[0].get_pixmap().samples)
                    self.assertEqual({font[2] for font in before.get_page_fonts(0)},
                                     {font[2] for font in after.get_page_fonts(0)})
            finally:
                plt.close(figure)

    @unittest.skipIf(fitz is None, 'Optional batch export requires PyMuPDF')
    def test_mixed_font_settings_and_duplicate_target_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            figure, axis = plt.subplots(figsize=(2, 1))
            axis.text(.1, .5, 'First page')
            batch = SharedPdfBatch(Figure.savefig)
            try:
                with mpl.rc_context({'pdf.fonttype': 3}):
                    batch.add_page(figure, root / 'first.pdf')
                    with self.assertRaisesRegex(ValueError, 'Duplicate'):
                        batch.add_page(figure, root / 'first.pdf')
                with mpl.rc_context({'pdf.fonttype': 42}):
                    with self.assertRaisesRegex(ValueError, 'PDF settings'):
                        batch.add_page(figure, root / 'second.pdf')
                self.assertFalse((root / 'first.pdf').exists())
                self.assertEqual(batch.flush(), [root / 'first.pdf'])
                self.assertFalse((root / 'second.pdf').exists())
            finally:
                plt.close(figure)

    def test_non_pdf_input_is_rejected_before_export(self):
        batch = SharedPdfBatch(Figure.savefig)
        with self.assertRaisesRegex(ValueError, 'PDF pages only'):
            batch.add_page(None, Path('not-a-pdf.png'))
        self.assertEqual(batch.pending_count, 0)


if __name__ == '__main__':
    unittest.main()
