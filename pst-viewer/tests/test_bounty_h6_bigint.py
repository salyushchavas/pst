"""Integers past SQLite's 64-bit range in a path, query or body reach a SQL bind and raise OverflowError, answered
500 "internal" (and logged as an unexpected error) instead of a 400/404."""
from test_ask_api import H, site  # noqa

BIG = str(2 ** 63)        # 9223372036854775808: one past the largest SQLite INTEGER


def test_huge_ids_and_versions_are_not_500(site):
    s = site()
    aid = s.ask("Everyone in this mailbox", kind="directory").json()["id"]
    s.wait(aid)
    gets = [(f"/items/{BIG}", {}), (f"/items/{BIG}/body", {}), (f"/attachments/{BIG}", {}),
            ("/items", {"offset": BIG}), ("/items", {"folder": BIG}), ("/facets", {"folder": BIG}),
            (f"/asks/{aid}/table", {"v": BIG}), (f"/asks/{aid}/sources", {"v": BIG}),
            (f"/asks/{aid}/download", {"v": BIG})]
    bad = []
    for tail, params in gets:
        r = s.c.get(s.url(tail), params=params)
        if r.status_code >= 500:
            bad.append((tail, params, r.status_code))
    r = s.c.post(s.url("/asks"), headers=H, json={"request": "Everyone in this mailbox", "kind": "directory",
                                                    "from": {"ask": aid, "n": 2 ** 63}})
    if r.status_code >= 500:
        bad.append(("POST /asks from.n", r.status_code))
    assert not bad, bad
