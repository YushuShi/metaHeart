"""Rendered navigation is complete and consistent on every application page."""
from html.parser import HTMLParser
from urllib.parse import urlsplit
import pytest
import app as web


class Navigation(HTMLParser):
    def __init__(self):
        super().__init__()
        self.header = False
        self.controls = []
        self.home = None
        self.dialogs = 0

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == 'header' and 'site-header' in attrs.get('class', ''):
            self.header = True
        if attrs.get('id') == 'analysis-settings-dialog':
            self.dialogs += 1
        if not self.header:
            return
        if 'data-language-toggle' in attrs:
            self.controls.append('Language')
        elif attrs.get('id') == 'open-analysis-settings':
            self.controls.append('Settings')
        elif tag == 'a' and 'data-site-link' in attrs:
            if 'logo' in attrs.get('class', ''):
                self.home = attrs['href']
            else:
                self.controls.append(urlsplit(attrs['href']).path)

    def handle_endtag(self, tag):
        if tag == 'header':
            self.header = False


@pytest.mark.parametrize('route', ['/', '/about', '/summary', '/study-selection', '/sample-size-summary', '/summary-across-cvds'])
def test_all_pages_share_seven_working_navigation_controls(route):
    web.app.testing = True
    client = web.app.test_client()
    response = client.get(route + '?include_subexposures=no')
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    navigation = Navigation()
    navigation.feed(html)
    assert navigation.controls == ['Language', 'Settings', '/study-selection', '/sample-size-summary', '/summary', '/summary-across-cvds', '/about']
    assert navigation.dialogs == 1
    assert client.get(navigation.home, follow_redirects=True).status_code == 200
    assert 'Back to Tool' not in html and 'Back to evidence tool' not in html
    assert '/static/site-navigation.css?v=20260925-identity' in html
    assert '/static/site-navigation.js?v=20260925-identity' in html
