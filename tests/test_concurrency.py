"""并发冒烟：多线程同时提交/确认互不冲突的更正单，验证写锁串行化与无脏读。"""
import concurrent.futures

from app.matching import render_reading


def test_concurrent_confirms_are_serialized(client):
    # 准备 5 张互不冲突的 add 更正单（不同新词条）
    terms = [("京沪", "Jīng Hù"), ("京广", "Jīng Guǎng"),
             ("沪深", "Hù Shēn"), ("京津", "Jīng Jīn"),
             ("沪渝", "Hù Yú")]
    ticket_nos = []
    for term, reading in terms:
        r = client.post("/tickets", json={
            "changes": [{"op": "add", "term": term, "new_reading": reading}]
        })
        assert r.status_code == 201
        ticket_nos.append(r.json()["ticket_no"])

    def confirm(no):
        return client.post(f"/tickets/{no}/confirm").status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        statuses = list(pool.map(confirm, ticket_nos))
    assert statuses == [200] * 5

    entries = {e["term"]: e["reading"] for e in
               client.get("/entries").json()}
    for term, reading in terms:
        assert entries[term] == reading

    # 播报端始终能读到完整一致的已生效词表
    for s in client.get("/broadcast/news").json():
        assert s["reading"] == render_reading(
            s["text"], {e["term"]: e["reading"]
                        for e in client.get("/entries").json()}
        )


def test_concurrent_competing_updates_one_wins_one_rejected(client):
    """同一词条两张更正单并发确认：一张生效，另一张必须被退回，词表只改一次。"""
    nos = []
    for reading in ("cháng", "zhàng"):
        r = client.post("/tickets", json={
            "changes": [{"op": "update", "term": "长",
                         "new_reading": reading}]
        })
        nos.append(r.json()["ticket_no"])

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda no: client.post(f"/tickets/{no}/confirm").status_code, nos))
    assert sorted(results) == [200, 409]

    entries = {e["term"]: e["reading"] for e in
               client.get("/entries").json()}
    assert entries["长"] in ("cháng", "zhàng")
    statuses = [client.get(f"/tickets/{no}").json()["status"] for no in nos]
    assert sorted(statuses) == ["confirmed", "rejected"]
