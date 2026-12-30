"""
vertex/tests/test_sweep_audit.py

Readiness sweep: every Vertex URL, as every role and as a logged-out visitor.
- logged out: never a 200 page (login redirect or refusal), never a 500
- logged in, any role: never a 500, for real ids and for ids that do not exist
- write-only URLs must refuse GET without changing data (no 500)
"""

from django.urls import URLPattern, get_resolver, reverse
from django.test import Client

from vertex import urls as vertex_urls
from vertex.tests.test_roles import RoleMatrixBase, ALL
from vertex.tests.test_projects import HX


def _names():
    out = []
    for p in vertex_urls.urlpatterns:
        if isinstance(p, URLPattern) and p.name:
            converters = list(p.pattern.converters.keys())
            out.append((p.name, converters))
    return out


class SweepTests(RoleMatrixBase):
    def _url(self, name, converters, pk):
        kwargs = {}
        for c in converters:
            kwargs[c] = "expense" if c == "kind" else pk
        return reverse(name, kwargs=kwargs)

    def test_anonymous_never_gets_a_page_or_500(self):
        bad = []
        client = Client()
        public = {"vertex-teams-open"}  # the page Teams opens: no data, only a button to Ariel HR
        for name, conv in _names():
            url = self._url(name, conv, self.project.pk)
            for hx in (False, True):
                r = client.get(url, **(HX if hx else {}))
                if r.status_code >= 500 or (r.status_code == 200 and name not in public):
                    bad.append((name, url, hx, r.status_code))
        self.assertEqual(bad, [], f"anonymous reachable/500: {bad}")

    def test_no_server_error_for_any_role(self):
        errors = []
        for who in sorted(ALL):
            client = self.client_for(who)
            for name, conv in _names():
                for pk in (self.project.pk, 987654):
                    url = self._url(name, conv, pk)
                    for hx in (False, True):
                        try:
                            r = client.get(url, **(HX if hx else {}))
                        except Exception as exc:  # a crash inside the view
                            errors.append((who, name, url, hx, repr(exc)[:160]))
                            continue
                        if r.status_code >= 500:
                            errors.append((who, name, url, hx, r.status_code))
        self.assertEqual(errors, [], "\n".join(map(str, errors)))
