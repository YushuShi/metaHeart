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
    normalized = " ".join(about.split())

    assert about.index('class="background-globes"') < about.index('class="about-container"')
    assert about.index('_site_header.html') < about.index('class="about-container"')
    assert 'class="about-toolbar"' not in about
    assert "<header" not in about
    assert "max-width: 800px" in about
    assert "background: rgba(255, 255, 255, 0.85)" in about
    assert "background-color: #ffabc0" in about
    assert "border: 1px solid #f48fb1" in about
    assert "color: #880e4f" in about
    assert "About MetaHeart: Cardiovascular Disease & Nutrition" in about
    assert "<strong>cardiovascular diseases</strong>" in about
    assert "Understanding Meta-Analysis in Cardiovascular Diseases" in about
    assert "This tool uses automated algorithms to extract data from abstracts and full-text articles." in normalized
    assert "When you enter a nutritional exposure" in normalized
    assert "<strong>Finds Key Studies</strong> on PubMed using natural language processing" in normalized

    for heading in (
        "Interpreting Heterogeneity (I²)",
        "Exposure Quantification",
        "JBI Quality Appraisal",
        "Bug Reporting & Feedback",
    ):
        assert heading in about
    for design in ("rct", "cross-sectional", "cohort", "case-control"):
        assert f'id="tab-{design}"' in about
        assert f'id="jbi-{design}"' in about
    assert about.count('class="jbi-tab') == 4
    assert about.count('class="jbi-panel') == 4
    assert "Scoring Criteria:" in about
    assert "Barker, T. H., Stone, J. C., Sears, K., et al. (2023)" in about
    assert "jbi.global/critical-appraisal-tools" in about

    lowered = about.casefold()
    for women_domain_term in ("women's cancer", "women’s cancer", "breast", "ovarian", "uterine"):
        assert women_domain_term not in lowered


def test_about_route_renders_the_domain_specific_page():
    import app as app_module

    app_module.app.config["TESTING"] = True
    response = app_module.app.test_client().get("/about")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "About MetaHeart: Cardiovascular Disease & Nutrition" in body
    assert "Interpreting Heterogeneity (I²)" in body
    assert "Bug Reporting & Feedback" in body
