"""端到端 API 测试：提交/确认/退回/并发互不干扰/播报只读已生效词表。"""


def _submit(client, changes, note=None):
    return client.post("/tickets", json={"changes": changes, "note": note})


def test_health_and_seed(client):
    assert client.get("/health").json() == {"status": "ok"}
    entries = {e["term"]: e["reading"] for e in client.get("/entries").json()}
    assert entries == {"长": "zhǎng", "银行": "yín háng"}
    programs = {p["code"] for p in client.get("/programs").json()}
    assert programs == {"news", "traffic", "life", "music"}


def test_broadcast_reading_uses_effective_entries(client):
    # 种子词表下：长安 -> 长(zhǎng)+安；标点原样保留
    r = client.get("/broadcast/news/sentences/1").json()
    assert r["reading"].startswith("zhǎng 安 街")
    assert r["tokens"][0] == {"surface": "长", "reading": "zhǎng"}
    # 整档节目逐句
    news = client.get("/broadcast/news").json()
    assert [s["sentence_no"] for s in news] == [1, 2, 3]


def test_submit_add_long_word_preview(client):
    resp = _submit(client, [
        {"op": "add", "term": "长安", "new_reading": "Cháng'ān"}
    ], note="新增地名长词")
    assert resp.status_code == 201
    body = resp.json()
    assert body["ticket_no"].startswith("TCK-")
    assert body["status"] == "previewed"
    affected = {(s["program_code"], s["sentence_no"]): s
                for s in body["affected_sentences"]}
    # 含“长安”的 3 句（news-1、traffic-1、life-1）都应进入变音明细
    assert set(affected) == {("news", 1), ("traffic", 1), ("life", 1)}
    s = affected[("news", 1)]
    assert s["old_reading"].startswith("zhǎng 安 街")
    assert s["new_reading"].startswith("Cháng'ān 街")
    # 预览期间词表未变
    assert client.get("/broadcast/news/sentences/1").json()["reading"] \
        .startswith("zhǎng 安 街")


def test_confirm_long_word_takes_effect(client):
    t = _submit(client, [
        {"op": "add", "term": "长安", "new_reading": "Cháng'ān"}
    ]).json()
    confirmed = client.post(f"/tickets/{t['ticket_no']}/confirm").json()
    assert confirmed["status"] == "confirmed"
    entries = {e["term"]: e["reading"] for e in client.get("/entries").json()}
    assert entries["长安"] == "Cháng'ān"
    # 播报端立刻按新的已生效词表取读法，且长词优先
    r = client.get("/broadcast/news/sentences/1").json()
    assert r["reading"].startswith("Cháng'ān 街")
    assert r["tokens"][0] == {"surface": "长安", "reading": "Cháng'ān"}


def test_short_word_ticket_rejected_after_long_word_confirmed(client):
    """题面演示场景：先新增长词，后确认早先提交的短词更正 -> 必须退回。"""
    # B：先提交短词「长」改音的更正单（快照基于旧词表）
    ticket_b = _submit(client, [
        {"op": "update", "term": "长", "new_reading": "cháng"}
    ], note="短词改音").json()
    assert len(ticket_b["affected_sentences"]) == 4  # 所有含“长”的句子

    # A：另一张新增长词「长安」的更正单先办并生效
    ticket_a = _submit(client, [
        {"op": "add", "term": "长安", "new_reading": "Cháng'ān"}
    ]).json()
    client.post(f"/tickets/{ticket_a['ticket_no']}/confirm")

    # 确认 B：词条值其实没变（entry_diffs 为空），但逐句快照对不上 -> 退回
    resp = client.post(f"/tickets/{ticket_b['ticket_no']}/confirm")
    assert resp.status_code == 409
    payload = resp.json()
    assert payload["ticket_no"] == ticket_b["ticket_no"]
    assert payload["diff"]["entry_diffs"] == []
    kinds = {d["kind"] for d in payload["diff"]["sentence_diffs"]}
    assert "old_changed" in kinds
    # 含长安的 3 句旧读法已变；另一句（news-2 央行行长）仍受 长 改音影响，
    # 但在候选词表下读法也和快照不同，同样会被逐句比对捕获
    changed_terms = {d["term"] for d in payload["diff"]["entry_diffs"]}
    assert "长" not in changed_terms  # 词条层面确实没被别人改过

    # 单据状态落为 rejected，差异可复查；词表照旧
    got = client.get(f"/tickets/{ticket_b['ticket_no']}").json()
    assert got["status"] == "rejected"
    assert got["diff"] is not None
    entries = {e["term"]: e["reading"] for e in client.get("/entries").json()}
    assert entries["长"] == "zhǎng"
    # 长词已生效，短词未被改成 cháng
    assert client.get("/broadcast/news/sentences/1").json()["reading"] \
        .startswith("Cháng'ān 街")


def test_unrelated_ticket_still_confirms_after_another_one(client):
    """两项都对得上时，其他更正先办也能确认（互不冲突）。"""
    t_other = _submit(client, [
        {"op": "add", "term": "长安", "new_reading": "Cháng'ān"}
    ]).json()
    client.post(f"/tickets/{t_other['ticket_no']}/confirm")

    t_bank = _submit(client, [
        {"op": "update", "term": "银行", "new_reading": "yín háng（轻声）"}
    ]).json()
    resp = client.post(f"/tickets/{t_bank['ticket_no']}/confirm")
    assert resp.status_code == 200
    assert resp.json()["status"] == "confirmed"
    # 变音只影响含“银行”的 life-1 一句
    affected = [(s["program_code"], s["sentence_no"])
                for s in resp.json()["affected_sentences"]]
    assert affected == [("life", 1)]
    r = client.get("/broadcast/life/sentences/1").json()
    assert "yín háng（轻声）" in r["reading"]


def test_entry_value_change_detected(client):
    """确认时词条值已被其他更正改动 -> entry_diffs 报告 value_changed。"""
    t1 = _submit(client, [
        {"op": "update", "term": "长", "new_reading": "cháng"}
    ]).json()
    # 别的编辑先把「长」改成了另一个读法并确认
    t2 = _submit(client, [
        {"op": "update", "term": "长", "new_reading": "zhàng"}
    ]).json()
    assert client.post(f"/tickets/{t2['ticket_no']}/confirm").status_code == 200

    resp = client.post(f"/tickets/{t1['ticket_no']}/confirm")
    assert resp.status_code == 409
    diff = resp.json()["diff"]
    assert diff["entry_diffs"] == [{
        "term": "长", "op": "update", "kind": "value_changed",
        "expected": "zhǎng", "actual": "zhàng",
    }]
    # 词表保持先办那张单子的值
    entries = {e["term"]: e["reading"] for e in client.get("/entries").json()}
    assert entries["长"] == "zhàng"


def test_delete_ticket_flow(client):
    t = _submit(client, [{"op": "delete", "term": "银行"}]).json()
    body = client.post(f"/tickets/{t['ticket_no']}/confirm").json()
    assert body["status"] == "confirmed"
    assert "银行" not in {e["term"] for e in client.get("/entries").json()}
    # 删除后「银」「行」恢复原样
    r = client.get("/broadcast/life/sentences/1").json()
    assert r["reading"].startswith("工 商 银 行")


def test_validation_errors(client):
    # 空改动
    assert _submit(client, []).status_code == 422
    # add 已存在词条
    r = _submit(client, [
        {"op": "add", "term": "长", "new_reading": "cháng"}
    ])
    assert r.status_code == 422
    # update 不存在词条
    r = _submit(client, [
        {"op": "update", "term": "不存在", "new_reading": "x"}
    ])
    assert r.status_code == 422
    # update 缺读法
    r = _submit(client, [{"op": "update", "term": "长"}])
    assert r.status_code == 422
    # 同单重复词条
    r = _submit(client, [
        {"op": "update", "term": "长", "new_reading": "cháng"},
        {"op": "update", "term": "长", "new_reading": "zhàng"},
    ])
    assert r.status_code == 422


def test_terminal_ticket_cannot_confirm_twice(client):
    t = _submit(client, [
        {"op": "add", "term": "长安", "new_reading": "Cháng'ān"}
    ]).json()
    client.post(f"/tickets/{t['ticket_no']}/confirm")
    resp = client.post(f"/tickets/{t['ticket_no']}/confirm")
    assert resp.status_code == 409
    assert "confirmed" in resp.json()["message"]


def test_unknown_resources_404(client):
    assert client.get("/tickets/TCK-9999").status_code == 404
    assert client.post("/tickets/TCK-9999/confirm").status_code == 404
    assert client.get("/broadcast/news/sentences/99").status_code == 404
    assert client.get("/broadcast/nope").status_code == 404


def test_no_change_ticket_preview_is_empty_but_confirms(client):
    """改成与当前相同的读法：没有变音句，两项校验自然通过，可确认（空操作）。"""
    t = _submit(client, [
        {"op": "update", "term": "长", "new_reading": "zhǎng"}
    ]).json()
    assert t["affected_sentences"] == []
    resp = client.post(f"/tickets/{t['ticket_no']}/confirm")
    assert resp.status_code == 200
    assert resp.json()["status"] == "confirmed"
