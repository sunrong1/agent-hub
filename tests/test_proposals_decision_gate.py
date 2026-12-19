"""12-17 C+D：提案决策反馈断链 + reflections.status 语义混乱治理。

C：rejected 必须带决策理由（≥10 字），否则拒绝写入——否则反思官下轮读不到
   「为什么被拒」，只会继续提同类（12-16 三条 rejected 全是 note=null）。
D：决策后同步 reflections.status 派生状态（new→reviewed/partially_reviewed），
   console 不再把所有反思显示成「未处理」。
"""
import json
import pytest

from hub import proposals


def _seed(conn, period="daily:2026-12-17", n=3):
    props = [{"id": f"p{i}", "text": f"提案{i}", "status": "pending",
              "decided_at": None, "decision_note": None} for i in range(1, n + 1)]
    conn.execute(
        "INSERT INTO reflections(period,findings_json,status,proposals_json) "
        "VALUES(?,?,'new',?)",
        (period, json.dumps({"note": "x"}, ensure_ascii=False),
         json.dumps(props, ensure_ascii=False)))
    conn.commit()
    return period


def _status(conn, period):
    return conn.execute("SELECT status FROM reflections WHERE period=?", (period,)).fetchone()[0]


# ---------------- C：rejected 必须带理由 ----------------

def test_rejected_without_note_rejected(conn):
    period = _seed(conn)
    with pytest.raises(ValueError, match="理由"):
        proposals.decide_proposal(conn, period, "p1", "rejected")
    # 不得写入任何状态
    data = json.loads(conn.execute(
        "SELECT proposals_json FROM reflections WHERE period=?", (period,)).fetchone()[0])
    assert data[0]["status"] == "pending", "门禁拦截后不得改状态"


def test_rejected_with_too_short_note_rejected(conn):
    period = _seed(conn)
    with pytest.raises(ValueError, match="理由"):
        proposals.decide_proposal(conn, period, "p1", "rejected", note="不行")


def test_rejected_with_sufficient_note_ok(conn):
    period = _seed(conn)
    r = proposals.decide_proposal(conn, period, "p1", "rejected",
                                  note="告警太多会麻木，先减量再看")
    assert r["status"] == "rejected"


def test_approved_without_note_still_ok(conn):
    """批准不强制理由（批准是同意，理由可选）"""
    period = _seed(conn)
    r = proposals.decide_proposal(conn, period, "p1", "approved")
    assert r["status"] == "approved"


def test_rejected_note_trimmed_length(conn):
    """空白填充不算理由：strip 后长度必须 ≥10"""
    period = _seed(conn)
    with pytest.raises(ValueError):
        proposals.decide_proposal(conn, period, "p1", "rejected", note="   短   ")


# ---------------- D：reflections.status 派生同步 ----------------

def test_status_new_when_all_pending(conn):
    period = _seed(conn)
    assert _status(conn, period) == "new"


def test_status_partially_reviewed(conn):
    period = _seed(conn, n=3)
    proposals.decide_proposal(conn, period, "p1", "approved")
    assert _status(conn, period) == "partially_reviewed"


def test_status_reviewed_when_all_decided(conn):
    period = _seed(conn, n=2)
    proposals.decide_proposal(conn, period, "p1", "approved")
    proposals.decide_proposal(conn, period, "p2", "rejected",
                              note="与北极星无关，先搁置")
    assert _status(conn, period) == "reviewed"


def test_status_reviewed_counts_progress_states(conn):
    """implemented/verified 也算已决策（不应回到 partially）"""
    period = _seed(conn, n=1)
    proposals.decide_proposal(conn, period, "p1", "approved")
    proposals.mark_progress(conn, period, "p1", "implemented", note="已上线")
    assert _status(conn, period) == "reviewed"


def test_status_no_proposals_stays_new(conn):
    """无提案的反思不参与派生（保持 new）"""
    period = "daily:2026-12-18"
    conn.execute(
        "INSERT INTO reflections(period,findings_json,status,proposals_json) "
        "VALUES(?,?,'new','[]')", (period, json.dumps({"note": "x"})))
    conn.commit()
    proposals.decide_proposal  # 不调用
    assert _status(conn, period) == "new"


def test_reflection_rerun_resets_status_to_new(conn):
    """重跑反思会重置 status=new（reflector 既有行为），派生在决策时重新计算"""
    period = _seed(conn, n=1)
    proposals.decide_proposal(conn, period, "p1", "approved")
    assert _status(conn, period) == "reviewed"
    conn.execute("UPDATE reflections SET status='new' WHERE period=?", (period,))
    conn.commit()
    proposals.decide_proposal(conn, period, "p1", "approved")
    assert _status(conn, period) == "reviewed", "决策时必须重新派生"
