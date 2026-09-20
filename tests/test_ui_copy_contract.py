import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_baujat_download_and_study_verification_labels_are_current():
    template = (ROOT / "templates" / "index.html").read_text()
    script = (ROOT / "static" / "script.js").read_text()
    catalog = json.loads((ROOT / "static" / "i18n-translations.json").read_text())

    assert 'id="download-baujat-png"' in template
    assert 'aria-disabled="true">Download</a>' in template
    assert "Download PNG" not in template
    assert ">VERIFY</th>" in template
    assert "'Quality Score', 'VERIFY', 'Exclusion Flags'" in script
    assert {"Download", "VERIFY"} <= catalog.keys()


def test_about_page_uses_metafemina_presentation_baseline():
    about = (ROOT / "templates" / "about.html").read_text()

    assert about.index('class="background-globes"') < about.index('class="about-container"')
    assert about.index('class="about-container"') < about.index('class="about-toolbar"')
    assert "<header" not in about
    assert "max-width: 800px" in about
    assert "background: rgba(255, 255, 255, 0.85)" in about
    assert "background-color: #ffabc0" in about
    assert "border: 1px solid #f48fb1" in about
    assert "color: #880e4f" in about
