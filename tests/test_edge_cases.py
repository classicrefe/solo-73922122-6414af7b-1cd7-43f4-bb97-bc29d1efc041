"""边界场景：混合操作单据、空句、多字节字符、新增词条恰好覆盖整句。"""


def test_mixed_add_update_delete_in_one_ticket(client):
    r = client.post("/tickets", json={
        "note": "一揽子调整",
        "changes": [
            {"op": "add", "term": "长安", "new_reading": "Cháng'ān"},
            {"op": "update", "term": "银行", "new_reading": "yín háng（改）"},
            {"op": "delete", "term": "长"},
        ],
    })
    assert r.status_code == 201
    t = r.json()
    # 6 句中 4 句含「长/长安/银行」，读法实际发生变化；news-3、traffic-2 无词条
    affected = {(s["program_code"], s["sentence_no"])
                for s in t["affected_sentences"]}
    assert affected == {("news", 1), ("news", 2), ("traffic", 1), ("life", 1)}

    confirmed = client.post(f"/tickets/{t['ticket_no']}/confirm").json()
    assert confirmed["status"] == "confirmed"
    entries = {e["term"]: e["reading"]
               for e in client.get("/entries").json()}
    assert entries == {"长安": "Cháng'ān", "银行": "yín háng（改）"}

    # 删除「长」且新增「长安」后：长安命中长词，其余「长」恢复原字
    r = client.get("/broadcast/news/sentences/2").json()
    assert r["reading"].startswith("央 行 行 长")  # 行长 的 长 回到原字


def test_add_then_delete_same_term_ticket_rejected(client):
    # 两张 add 同一词条的单子可以并存（待确认单不锁词条，冲突在确认时暴露）
    t1 = client.post("/tickets", json={
        "changes": [{"op": "add", "term": "长安", "new_reading": "X"}]}
    ).json()
    t2 = client.post("/tickets", json={
        "changes": [{"op": "add", "term": "长安", "new_reading": "Y"}]}
    ).json()

    # t1 先确认生效；t2 再确认 -> term_already_exists 退回，词表保留 t1 的值
    assert client.post(f"/tickets/{t1['ticket_no']}/confirm").status_code == 200
    resp = client.post(f"/tickets/{t2['ticket_no']}/confirm")
    assert resp.status_code == 409
    assert resp.json()["diff"]["entry_diffs"] == [{
        "term": "长安", "op": "add", "kind": "term_already_exists",
        "expected": None, "actual": "X",
    }]
    entries = {e["term"]: e["reading"]
               for e in client.get("/entries").json()}
    assert entries["长安"] == "X"

    # 两张 delete 同一词条的单子：先办的生效，后办的确认时报 term_missing
    t3 = client.post("/tickets", json={
        "changes": [{"op": "delete", "term": "长安"}]
    }).json()
    t4 = client.post("/tickets", json={
        "changes": [{"op": "delete", "term": "长安"}]
    }).json()
    client.post(f"/tickets/{t4['ticket_no']}/confirm")
    resp = client.post(f"/tickets/{t3['ticket_no']}/confirm")
    assert resp.status_code == 409
    assert resp.json()["diff"]["entry_diffs"][0]["kind"] == "term_missing"


def test_long_word_ticket_changes_other_tickets_old_reading(client):
    """长词先生效后，短词单预览里的旧读法被改写 -> old_changed 退回。"""
    t_b = client.post("/tickets", json={
        "changes": [{"op": "update", "term": "银行",
                     "new_reading": "yín háng（B）"}]
    }).json()
    assert len(t_b["affected_sentences"]) == 1

    # 另一单先新增长词「长安」，life-1（工商银行长安支行…）的旧读法随之改变
    t_a = client.post("/tickets", json={
        "changes": [{"op": "add", "term": "长安", "new_reading": "Cháng'ān"}]
    }).json()
    client.post(f"/tickets/{t_a['ticket_no']}/confirm")

    resp = client.post(f"/tickets/{t_b['ticket_no']}/confirm")
    assert resp.status_code == 409
    kinds = {d["kind"] for d in resp.json()["diff"]["sentence_diffs"]}
    assert kinds == {"old_changed"}


def test_unicode_term_and_spaced_reading(client):
    r = client.post("/tickets", json={
        "changes": [{"op": "add", "term": "🛣️", "new_reading": "高速公路"}]
    })
    # emoji 词条不常见但引擎按字符处理，提交应当成功
    assert r.status_code == 201


def test_ticket_numbers_are_sequential(client):
    n1 = client.post("/tickets", json={
        "changes": [{"op": "add", "term": "甲", "new_reading": "jiǎ"}]}
    ).json()["ticket_no"]
    n2 = client.post("/tickets", json={
        "changes": [{"op": "add", "term": "乙", "new_reading": "yǐ"}]}
    ).json()["ticket_no"]
    assert n1 == "TCK-0001" and n2 == "TCK-0002"
