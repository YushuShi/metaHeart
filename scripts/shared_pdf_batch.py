"""Share PDF font embedding across a small batch without retaining figures.

Call ``add_page`` from the PDF save hook, retaining the original Figure.savefig
method. After all companion outputs for a figure have been written, call
``flush`` at a modest batch size (for example, ten pages). Only returned paths
are complete and may be recorded in export receipts or checkpoints.

PyMuPDF is required only for this optional batch-export path.
"""
from __future__ import annotations

import io
from pathlib import Path

import matplotlib as mpl
from matplotlib.backends.backend_pdf import PdfPages


class SharedPdfBatch:
    def __init__(self, original_savefig):
        self._savefig = original_savefig
        self._buffer = None
        self._pages = None
        self._settings = None
        self._targets = []
        self._metadata = []

    @property
    def pending_count(self):
        return len(self._targets)

    def add_page(self, figure, path, *args, **kwargs):
        target = Path(path)
        if str(kwargs.get('format', target.suffix.lstrip('.'))).lower() != 'pdf':
            raise ValueError('SharedPdfBatch accepts PDF pages only')
        settings = {key: value for key, value in mpl.rcParams.items() if key.startswith('pdf.')}
        if self._settings is not None and settings != self._settings:
            raise ValueError('Flush before changing effective PDF settings')
        if target in self._targets:
            raise ValueError('Duplicate output path in PDF batch')
        if self._pages is None:
            self._settings = settings
            self._buffer = io.BytesIO()
            self._pages = PdfPages(self._buffer, metadata={'CreationDate': None})
        options = dict(kwargs)
        options['format'] = 'pdf'
        options['backend'] = 'pdf'
        self._savefig(figure, self._pages, *args, **options)
        self._targets.append(target)
        self._metadata.append(dict(kwargs.get('metadata') or {}))

    def flush(self):
        """Write complete one-page PDFs, then return paths eligible for auditing."""
        if not self._targets:
            return []
        import fitz
        # Font embedding reads rcParams during finalization, after individual
        # renderer decorators may already have restored their caller's settings.
        with mpl.rc_context(self._settings):
            self._pages.close()
        completed = list(self._targets)
        exports = []
        with fitz.open(stream=self._buffer.getvalue(), filetype='pdf') as combined:
            if combined.page_count != len(completed):
                raise ValueError('PDF batch page count differs from requested outputs')
            for index, target in enumerate(completed):
                with fitz.open() as output:
                    output.insert_pdf(combined, from_page=index, to_page=index)
                    metadata = dict(combined.metadata)
                    for key in ('Title', 'Author', 'Subject', 'Keywords', 'Creator', 'Producer'):
                        if key in self._metadata[index]:
                            metadata[key.lower()] = self._metadata[index][key] or ''
                    output.set_metadata(metadata)
                    payload = output.tobytes(garbage=4, deflate=True)
                    if not payload.startswith(b'%PDF-') or not payload.rstrip().endswith(b'%%EOF'):
                        raise ValueError('Incomplete split PDF')
                    exports.append((target, payload))
        # No target is touched unless the entire batch has finalized and split.
        for target, payload in exports:
            target.parent.mkdir(parents=True, exist_ok=True)
            staged = target.with_name(target.name + '.batch-tmp')
            staged.write_bytes(payload)
            staged.replace(target)
        self._buffer.close()
        self._buffer = self._pages = self._settings = None
        self._targets, self._metadata = [], []
        return completed
