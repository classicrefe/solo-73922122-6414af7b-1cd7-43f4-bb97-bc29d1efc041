"""直接操作数据库构造异常快照，覆盖正常 API 流程走不到的防护分支。"""
import json
import sys

import pytest


@pytest.fixture()
def db_path(tmp_path, monkeypatch):
    path = str(tmp_path / "guard.db")
    monkeypatch.setenv("BROADCAST_DB_PATH", path)
    for name in list(sys.modules):
        if name == "app" or name.startswith("app."):
            del sys.modules[name]
    from app.db import init_db
    from app import service
    init_db()
    service.seed_if_empty(path)
    return path


def test_newly_affected_branch_when_preview_misses_sentence(db_path):
    """确认时若存在快照之外的新变音句 -> newly_affected，整单退回。"""
    from app import service
    from app.db import get_conn

    # 正常提交一张「长」改音单（预览含 4 句）
    ticket = service.submit_ticket(
        [{"op": "update", "term": "长", "new_reading": "cháng"}], None, db_path
    )
    conn = get_conn(db_path)
    ticket_id = conn.execute(
        "SELECT id FROM tickets WHERE ticket_no=?", (ticket["ticket_no"],)
    ).fetchone()[0]

    # 人为删掉其中一句的预览快照，制造"漏报变音句"
    conn.execute(
        "DELETE FROM ticket_sentence_previews WHERE ticket_id=?"
        " AND program_code='news' AND sentence_no=2",
        (ticket_id,),
    )
    conn.commit()
    conn.close()

    with pytest.raises(service.TicketError) as ei:
        service.confirm_ticket(ticket["ticket_no"], db_path)
    assert ei.value.status_code == 409
    payload = json.loads(ei.value.message)
    kinds = {d["kind"] for d in payload["diff"]["sentence_diffs"]}
    assert "newly_affected" in kinds

    # 词表未变
    assert {e["term"]: e["reading"]
            for e in service.list_entries(db_path)}["长"] == "zhǎng"


def test_missing_sentence_branch_when_script_sentence_deleted(db_path):
    """快照指向的稿件句被删除 -> missing 差异，整单退回。"""
    from app import service
    from app.db import get_conn

    ticket = service.submit_ticket(
        [{"op": "update", "term": "长", "new_reading": "cháng"}], None, db_path
    )
    conn = get_conn(db_path)
    conn.execute(
        "DELETE FROM sentences WHERE program_code='news' AND sentence_no=2"
    )
    conn.commit()
    conn.close()

    with pytest.raises(service.TicketError) as ei:
        service.confirm_ticket(ticket["ticket_no"], db_path)
    payload = json.loads(ei.value.message)
    missing = [d for d in payload["diff"]["sentence_diffs"]
               if d["kind"] == "missing"]
    assert missing and missing[0]["program_code"] == "news"
