"""撤卡收口 · 介质页撤卡的两听法 / 两套脏态袋 / 撤脏册16 / 幽灵映射检索.

Every test drives the public HTTP surface (the same surface the 介质 page uses),
reads receipts and list endpoints immediately afterwards, and keeps the
"介质·在途·盘面·映射·擦除·核读 同屏" requirement by snapshotting all six in
one shot where it matters.
"""
from __future__ import annotations


LEDGER = "/api/撤脏册16"
HALF_LEDGER = "/api/撤脏半16"


def media_names(client):
    return [m["name"] for m in client.get("/api/介质").json()]


def media_by_name(client, name):
    for m in client.get("/api/介质").json():
        if m["name"] == name:
            return m
    return None


def current_media(client):
    return client.get("/api/介质/当前").json()


def shots(client):
    """Same-window snapshot of 介质/在途/盘面/映射/擦除/核读."""
    return {
        "介质": client.get("/api/介质").json(),
        "在途": client.get("/api/在途").json(),
        "盘面": client.get("/api/盘面").json(),
        "映射": client.get("/api/映射").json(),
        "擦除": client.get("/api/擦除").json(),
        "核读": client.get("/api/核读").json(),
    }


def dirty_ledger(client):
    return client.get(LEDGER).json()


def make_misaligned(client, lba=2, payload="半截字节"):
    """造错位: 写到一半 leaves align=错位 and a 残留 block + 落空 spare."""
    res = client.post("/api/读写/半截", json={"lba": lba, "payload": payload})
    assert res.status_code == 200, res.text
    assert res.json()["align"] == "错位"
    inflight = client.get("/api/在途").json()
    assert any(r["lba"] == lba for r in inflight)


def make_residual_only(client, lba=3):
    """造残留: 磨损先迁把旧在用块变成残留 (映射对齐, 无错位)."""
    # 把磨损阈值压到 0, 让一次普通写入触发迁写 → 旧块成 残留.
    assert client.post("/api/块规", json={"wear_limit": 0}).status_code == 200
    res = client.post("/api/读写/写入", json={"lba": lba, "payload": "迁后字节"})
    assert res.status_code == 200, res.text
    assert res.json()["align"] == "对齐"
    client.post("/api/块规", json={"wear_limit": 5})
    face = client.get("/api/盘面").json()
    assert any(c["kind"] == "残留" for c in face), "需要残留块才有意义"
    assert client.get("/api/在途").json() == []


def retire(client, name, listen=None):
    media = media_by_name(client, name)
    body = {"media_id": media["id"]}
    if listen is not None:
        body["listen"] = listen
    return client.post("/api/介质/撤卡", json=body)


# ---------------------------------------------------------------------------
# 撤卡钮对拍: 介质页必有撤卡钮 (spec: 撤卡钮缺失对拍先红)
# ---------------------------------------------------------------------------
def test_media_page_has_retire_button(client):
    page = client.get("/api/页面/介质").json()
    assert page["buttons"]["撤卡"] is True
    assert page["撤卡听法"] in ("拒绝", "允许撤", "未定")
    # 三格 must be present even before any retire.
    assert set(page["撤脏册16格"]) == {"撤前卡名全集", "脏态种类", "撤后卡有无"}


# ---------------------------------------------------------------------------
# 干净对照 · 净撤16甲: 无脏态 → 允许撤, 主卡映射不得被连带清空
# ---------------------------------------------------------------------------
def test_clean_retire_16a_allows_and_keeps_secondary_mapping(client):
    assert media_names(client) == ["主存卡", "副卡"]
    # 干净: 没有任何错位/残留
    assert client.get("/api/在途").json() == []
    assert not any(c["kind"] == "残留" for c in client.get("/api/盘面").json())

    before = shots(client)
    second_id = media_by_name(client, "副卡")["id"]
    before_secondary_map = len([r for r in before["映射"] if True])  # main map before retire

    res = retire(client, "主存卡")
    assert res.status_code == 200, res.text
    receipt = res.json()
    assert receipt["result"] == "已撤"
    assert receipt["listen"] == "允许撤"

    after = shots(client)
    assert [m["name"] for m in after["介质"]] == ["副卡"]
    cur = current_media(client)
    assert cur["name"] == "副卡"
    # 副卡自有映射必须还在, 不得被连带清空
    assert len(after["映射"]) > 0
    assert all(r["lba"] is not None for r in after["映射"])
    # 没有任何指向已撤卡的幽灵映射
    ghost = client.get("/api/幽灵映射").json()
    assert ghost["hits"] == []
    # 核读投影不得引用已撤卡
    assert not any("主存卡" in (r["projection"] or "") for r in after["核读"])
    # 擦除队不得挂已撤卡物理号 (trail/erase follow the new current media only)
    assert all(j["media_id"] == second_id for j in after["擦除"])


def test_clean_retire_secondary_keeps_primary_mapping(client):
    """干净撤掉副卡后主卡映射不得被清空, 主卡仍是当前卡."""
    main_before = current_media(client)
    main_map_before = client.get("/api/映射").json()
    assert main_map_before
    res = retire(client, "副卡")
    assert res.status_code == 200, res.text
    assert media_names(client) == ["主存卡"]
    cur = current_media(client)
    assert cur["name"] == "主存卡" and cur["id"] == main_before["id"]
    assert client.get("/api/映射").json() == main_map_before
    assert client.get("/api/幽灵映射").json()["hits"] == []


def test_clean_retire_records_three_cells(client):
    res = retire(client, "副卡")
    assert res.status_code == 200, res.text
    entry = dirty_ledger(client)[-1]
    assert entry["撤前卡名全集"] == ["主存卡", "副卡"]
    assert entry["脏态种类"] == []  # clean bag
    assert entry["撤后卡有无"] is None  # 被撤的副卡已不在列表
    assert entry["听法"] == "允许撤"


# ---------------------------------------------------------------------------
# 有错位撤 · 听拒绝: 卡仍在列表, 错位与残留仍在, 映射行数不空
# ---------------------------------------------------------------------------
def test_misaligned_retire_denied_keeps_card_and_state(client):
    make_misaligned(client)
    before_inflight = client.get("/api/在途").json()
    before_map = client.get("/api/映射").json()
    before_face = client.get("/api/盘面").json()

    res = retire(client, "主存卡", listen="拒绝")
    assert res.status_code == 409, res.text
    assert res.json()["detail"]["listen"] == "拒绝"

    after = shots(client)
    assert "主存卡" in [m["name"] for m in after["介质"]]
    assert after["在途"] == before_inflight
    assert after["映射"] == before_map
    assert after["盘面"] == before_face
    # 拒绝不得删空映射
    assert len(after["映射"]) > 0
    entry = dirty_ledger(client)[-1]
    assert entry["听法"] == "拒绝"
    assert "错位" in entry["脏态种类"]
    assert entry["撤后卡有无"]["name"] == "主存卡"


# ---------------------------------------------------------------------------
# 有残留撤 · 听拒绝: 残留块仍在, 卡仍在
# ---------------------------------------------------------------------------
def test_residual_retire_denied_keeps_card_and_residual(client):
    make_residual_only(client)
    residual_before = [c for c in client.get("/api/盘面").json() if c["kind"] == "残留"]
    assert residual_before
    res = retire(client, "主存卡", listen="拒绝")
    assert res.status_code == 409, res.text
    residual_after = [c for c in client.get("/api/盘面").json() if c["kind"] == "残留"]
    assert residual_after == residual_before
    assert "主存卡" in media_names(client)
    entry = dirty_ledger(client)[-1]
    assert "残留" in entry["脏态种类"]


# ---------------------------------------------------------------------------
# 有错位撤 · 听允许撤: 卡消失, 副卡为当前, 幽灵为空, 脏态可查
# ---------------------------------------------------------------------------
def test_misaligned_retire_allowed_clears_ghosts(client):
    make_misaligned(client)
    res = retire(client, "主存卡", listen="允许撤")
    assert res.status_code == 200, res.text
    receipt = res.json()
    assert receipt["listen"] == "允许撤"
    assert receipt["脏态种类"], "允许撤必须明确错位残留的去向"

    names = media_names(client)
    assert "主存卡" not in names
    assert current_media(client)["name"] == "副卡"

    ghost = client.get("/api/幽灵映射").json()
    assert ghost["hits"] == [], ghost
    # 幽灵检索路径必须覆盖 映射导出 与 核读投影
    assert set(ghost["范围"]) >= {"映射导出", "核读投影"}

    entry = dirty_ledger(client)[-1]
    assert "错位" in entry["脏态种类"]
    assert entry["撤后卡有无"] is None
    # 允许撤的脏态 fate 必须写明 收口/转存
    assert entry["脏态去向"], entry


def test_retire_allowed_does_not_leave_erase_jobs_on_retired_card(client):
    make_misaligned(client)
    retired_id = media_by_name(client, "主存卡")["id"]
    retire(client, "主存卡", listen="允许撤")
    # 擦除列表只反映当前卡; 后端全表不得再挂已撤卡物理号
    all_jobs = client.get("/api/擦除/全表").json()
    assert all(j["media_id"] != retired_id for j in all_jobs), all_jobs


def test_residual_retire_allowed_clears_ghosts(client):
    """有残留撤 · 听允许撤: 卡消失, 幽灵为空, 残留去向可查."""
    make_residual_only(client)
    res = retire(client, "主存卡", listen="允许撤")
    assert res.status_code == 200, res.text
    receipt = res.json()
    assert receipt["listen"] == "允许撤"
    assert "残留" in receipt["脏态种类"]
    assert receipt["脏态去向"]
    assert "主存卡" not in media_names(client)
    assert current_media(client)["name"] == "副卡"
    assert client.get("/api/幽灵映射").json()["hits"] == []
    entry = dirty_ledger(client)[-1]
    assert "残留" in entry["脏态种类"]


# ---------------------------------------------------------------------------
# 听法互斥: 一次只听一种; 未指定时按持久听法; 脏态下必须二选一
# ---------------------------------------------------------------------------
def test_one_listener_at_a_time(client):
    make_misaligned(client)
    res = client.post("/api/介质/撤卡", json={"media_id": media_by_name(client, "主存卡")["id"]})
    assert res.status_code == 409, res.text
    assert res.json()["detail"]["reason"] == "听法未定"
    assert "主存卡" in media_names(client)
    # 界面闪一下不得把映射/在途清空
    assert len(client.get("/api/映射").json()) > 0
    assert len(client.get("/api/在途").json()) > 0


def test_listener_is_persisted(client):
    make_misaligned(client)
    set_res = client.post("/api/介质/撤卡听法", json={"listen": "拒绝"})
    assert set_res.status_code == 200
    res = client.post("/api/介质/撤卡", json={"media_id": media_by_name(client, "主存卡")["id"]})
    assert res.status_code == 409, res.text
    assert res.json()["detail"]["listen"] == "拒绝"
    assert "主存卡" in media_names(client)


# ---------------------------------------------------------------------------
# 半截失败: 介质列表与在途同回, 撤脏半16 可读
# ---------------------------------------------------------------------------
def test_half_failure_restores_media_and_inflight(client):
    make_misaligned(client)
    before = shots(client)
    # 强制半截: 注入故障点让撤卡在删映射前中断
    res = client.post(
        "/api/介质/撤卡",
        json={"media_id": media_by_name(client, "主存卡")["id"], "listen": "允许撤", "fault": "半截"},
    )
    assert res.status_code == 500
    after = shots(client)
    assert [m["name"] for m in after["介质"]] == [m["name"] for m in before["介质"]]
    assert after["在途"] == before["在途"]
    assert after["映射"] == before["映射"]
    half = client.get(HALF_LEDGER).json()
    assert half, "半截水位必须写入撤脏半16"
    assert half[-1]["同回"] is True


def test_half_ledger_survives_reprocess(client):
    """进程重开后撤脏册16/撤脏半16 仍可读 —— 用直接连库模拟重启后读取."""
    make_misaligned(client)
    client.post(
        "/api/介质/撤卡",
        json={"media_id": media_by_name(client, "主存卡")["id"], "listen": "允许撤", "fault": "半截"},
    )
    from app.db import connect

    conn = connect()
    try:
        rows = conn.execute("SELECT * FROM retire_half16").fetchall()
        assert len(rows) >= 1
        ledgers = conn.execute("SELECT * FROM retire_ledger16").fetchall()
        assert len(ledgers) >= 1
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 副卡自有在途不被误伤: 撤主卡时副卡的错位旁证抄本仍在
# ---------------------------------------------------------------------------
def test_secondary_inflight_not_harmed(client):
    # 先切到副卡造它自己的错位, 再切回主卡
    second_id = media_by_name(client, "副卡")["id"]
    main_id = media_by_name(client, "主存卡")["id"]
    client.post("/api/介质/切换", json={"media_id": second_id})
    res = client.post("/api/读写/半截", json={"lba": 1, "payload": "副卡半截"})
    assert res.json()["align"] == "错位"
    client.post("/api/介质/切换", json={"media_id": main_id})

    # 旁证抄本: 副卡自己的错位必须落盘可查
    copy = client.get("/api/旁证抄本").json()
    assert any(c["media_id"] == second_id and c["lba"] == 1 for c in copy), copy

    make_misaligned(client, lba=5)
    retire(client, "主存卡", listen="允许撤")
    # 副卡自己的在途不能被撤主卡误伤
    from app.db import connect

    conn = connect()
    try:
        rows = conn.execute(
            "SELECT * FROM map_rows WHERE media_id=? AND align='错位'", (second_id,)
        ).fetchall()
        assert len(rows) == 1, rows
        proof = conn.execute(
            "SELECT * FROM side_inflight_copy WHERE media_id=? AND lba=1", (second_id,)
        ).fetchall()
        assert len(proof) == 1, proof
    finally:
        conn.close()


def _stable_copies(rows):
    return [(c["media_id"], c["lba"], c["phys_no"], c["align"], c["payload"]) for c in rows]


def test_retiring_secondary_keeps_primary_side_copy(client):
    """撤副卡不得误伤主卡的旁证抄本 (反向对拍)."""
    main_id = media_by_name(client, "主存卡")["id"]
    make_misaligned(client, lba=7)
    copy_before = [c for c in client.get("/api/旁证抄本").json() if c["media_id"] == main_id]
    assert copy_before, "主卡错位须有旁证"
    # 副卡干净, 干净撤掉它
    assert retire(client, "副卡").status_code == 200
    copy_after = [c for c in client.get("/api/旁证抄本").json() if c["media_id"] == main_id]
    assert _stable_copies(copy_after) == _stable_copies(copy_before)


# ---------------------------------------------------------------------------
# 红线条死法: 禁切视图/冻结冒充撤卡; 卡消失 + 幽灵/脏态吞没 不得同时成立
# ---------------------------------------------------------------------------
def test_switch_and_freeze_are_not_retire(client):
    make_misaligned(client)
    m = media_by_name(client, "主存卡")
    client.post("/api/介质/切换", json={"media_id": media_by_name(client, "副卡")["id"]})
    client.post("/api/介质/冻结", json={"frozen": True})
    assert "主存卡" in media_names(client)  # 切视图/冻结不撤卡
    assert any(r["lba"] == 2 for r in client.get("/api/在途/全表").json())


def test_no_ghost_without_retire(client):
    make_misaligned(client)
    ghost = client.get("/api/幽灵映射").json()
    # 没撤卡时, 幽灵检索按当前卡, 不应把在途谎报成幽灵
    assert all(h["kind"] != "映射导出" for h in ghost["hits"])
