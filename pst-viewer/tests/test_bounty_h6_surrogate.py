"""A lone UTF-16 surrogate ("\\ud800") is valid JSON; json.loads gives a str that cannot be encoded to UTF-8. It
reaches hashlib (/api/access) or a SQLite bind (asks, refine, ops) and raises UnicodeEncodeError -> 500."""
from test_ask_api import H, site  # noqa

HDRS = {**H, "content-type": "application/json"}


def test_access_code_with_lone_surrogate(site):
    s = site(ACCESS_CODE="letmein")
    r = s.c.post("/api/access", content=b'{"code": "\\ud800"}', headers=HDRS)
    assert r.status_code < 500, r.text


def test_ask_routes_with_lone_surrogate(site):
    s = site()
    aid = s.ask("Everyone in this mailbox", kind="directory").json()["id"]
    a = s.wait(aid)
    col = a["columns"][0]["key"]
    cases = [(s.url("/asks"), '{"request": "java \\ud800 2024"}'),
             (s.url(f"/asks/{aid}/refine"), '{"base_v": %d, "text": "only \\ud800", "open": true}' % a["current_v"]),
             (s.url(f"/asks/{aid}/ops"), '{"base_v": %d, "ops": [{"op": "filter_rows", "column": "%s", '
                                         '"value": "\\ud800"}]}' % (a["current_v"], col))]
    bad = []
    for url, raw in cases:
        r = s.c.post(url, content=raw.encode(), headers=HDRS)
        if r.status_code >= 500:
            bad.append((url.rsplit("/", 1)[-1], r.status_code))
    assert not bad, bad
