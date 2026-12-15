"""A deeply nested JSON body under the 64 KB cap makes json.loads raise RecursionError, which _json does not catch
(it catches ValueError only): every JSON POST route answers 500 "internal" instead of a 400."""
from test_ask_api import H, site  # noqa

DEEP = ("[" * 30000 + "]" * 30000).encode()          # 60,000 bytes, under config.MAX_JSON_BYTES (64 KB)


def test_deeply_nested_body_is_a_400_not_a_500(site):
    s = site()
    hdrs = {**H, "content-type": "application/json"}
    for url in ("/api/access", "/api/ask-access", s.url("/asks"), s.url("/asks/abcdefghijklmnop/refine")):
        r = s.c.post(url, content=DEEP, headers=hdrs)
        assert r.status_code < 500, (url, r.status_code, r.text)
