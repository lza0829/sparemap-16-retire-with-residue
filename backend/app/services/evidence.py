"""撤卡收口所需的旁证、撤脏册16、撤脏半16 与幽灵映射检索.

These helpers deliberately open their own short-lived transactions (via the
caller) so that a rolled-back retire still leaves a readable receipt behind.
"""
from __future__ import annotations

import json

from app.services.common import now_iso

GHOST_SCOPE = ["映射导出", "核读投影", "块表", "擦除队", "迁迹", "当前卡指针"]


# ---------------------------------------------------------------------------
# 旁证抄本: 错位映射一出现就留底，撤主卡时副卡自有在途才不会被误伤。
# ---------------------------------------------------------------------------
def insert_side_copy(conn, media_id: int, media_name: str, lba: int, phys_no: int,
                     align: str, payload: str) -> None:
    conn.execute(
        "DELETE FROM side_inflight_copy WHERE media_id=? AND lba=?",
        (media_id, lba),
    )
    conn.execute(
        "INSERT INTO side_inflight_copy(media_id, media_name, lba, phys_no, align, payload, at)"
        " VALUES (?,?,?,?,?,?,?)",
        (media_id, media_name, lba, phys_no, align, payload, now_iso()),
    )


def refresh_side_copies(conn, exclude_media_id: int | None = None) -> None:
    """在撤卡水位上重抄所有未撤卡的在途，作为误伤对拍的旁证.

    只动「被撤卡之外」的抄本; 被撤卡自己的抄本由撤卡流程在其退场时删除。
    旁证不得降级: 已抄到的非空字节不会被空字节覆盖。
    """
    media_ids = [r["id"] for r in conn.execute("SELECT id FROM media").fetchall()]
    for mid in media_ids:
        if mid == exclude_media_id:
            continue
        old = {
            (r["media_id"], r["lba"]): dict(r)
            for r in conn.execute(
                "SELECT * FROM side_inflight_copy WHERE media_id=?", (mid,)
            ).fetchall()
        }
        conn.execute("DELETE FROM side_inflight_copy WHERE media_id=?", (mid,))
        rows = conn.execute(
            "SELECT m.name AS media_name, r.media_id, r.lba, r.phys_no, r.align, b.payload"
            " FROM map_rows r"
            " JOIN media m ON m.id = r.media_id"
            " LEFT JOIN blocks b ON b.media_id = r.media_id AND b.phys_no = r.phys_no"
            " WHERE r.align='错位' AND r.media_id=?"
            " ORDER BY r.lba",
            (mid,),
        ).fetchall()
        for r in rows:
            prev = old.get((r["media_id"], r["lba"]))
            payload = r["payload"] or ""
            if prev is not None and not payload and prev["payload"]:
                payload = prev["payload"]
            conn.execute(
                "INSERT INTO side_inflight_copy(media_id, media_name, lba, phys_no, align, payload, at)"
                " VALUES (?,?,?,?,?,?,?)",
                (r["media_id"], r["media_name"], r["lba"], r["phys_no"], r["align"],
                 payload, now_iso()),
            )


# ---------------------------------------------------------------------------
# 幽灵映射检索: 任何指向已撤卡 (或悬空/多重当前卡) 的引用都是幽灵。
# 检索范围覆盖 映射导出、核读投影、块表、擦除队、迁迹、当前卡指针。
# ---------------------------------------------------------------------------
def ghost_scan(conn) -> dict:
    live = {r["id"] for r in conn.execute("SELECT id FROM media").fetchall()}
    hits: list[dict] = []

    def orphan(table: str, kind: str) -> None:
        for r in conn.execute(f"SELECT * FROM {table}").fetchall():
            if r["media_id"] not in live:
                hits.append({
                    "kind": kind,
                    "table": table,
                    "media_id": r["media_id"],
                    "detail": dict(r),
                })

    orphan("map_rows", "映射导出")
    orphan("verify_proj", "核读投影")
    orphan("blocks", "块表")
    orphan("erase_jobs", "擦除队")
    orphan("trail_events", "迁迹")
    orphan("side_inflight_copy", "旁证抄本")

    actives = conn.execute("SELECT id, name FROM media WHERE active='是'").fetchall()
    if len(actives) != 1:
        hits.append({
            "kind": "当前卡指针",
            "table": "media",
            "media_id": None,
            "detail": {"active_count": len(actives), "actives": [dict(r) for r in actives]},
        })

    names = [r["media_name"] for r in
             conn.execute("SELECT DISTINCT media_name FROM retired_tombstone").fetchall()]
    if names:
        for r in conn.execute("SELECT * FROM verify_proj").fetchall():
            projection = r["projection"] or ""
            for name in names:
                if name in projection:
                    hits.append({
                        "kind": "核读投影",
                        "table": "verify_proj",
                        "media_id": r["media_id"],
                        "detail": {"retired_name": name, "projection": projection,
                                   "ref_id": r["ref_id"]},
                    })
        for r in conn.execute("SELECT * FROM map_rows").fetchall():
            for name in names:
                if name in str(r["align"]):
                    hits.append({
                        "kind": "映射导出",
                        "table": "map_rows",
                        "media_id": r["media_id"],
                        "detail": {"retired_name": name, "row": dict(r)},
                    })

    return {"hits": hits, "范围": list(GHOST_SCOPE)}


# ---------------------------------------------------------------------------
# 撤脏册16 / 撤脏半16 落账 (独立事务，回滚后仍可读)
# ---------------------------------------------------------------------------
def write_retire_ledger(conn, *, media_id: int, media_name: str, names_before: list[str],
                        dirty_kinds: list[str], presence_after: dict | None,
                        listen: str, fate: str, ghost_hits: list[dict]) -> None:
    conn.execute(
        "INSERT INTO retire_ledger16(media_id, media_name, names_before, dirty_kinds,"
        " presence_after, listen, fate, ghost_hits, at) VALUES (?,?,?,?,?,?,?,?,?)",
        (media_id, media_name, json.dumps(names_before, ensure_ascii=False),
         json.dumps(dirty_kinds, ensure_ascii=False),
         json.dumps(presence_after, ensure_ascii=False),
         listen, fate, json.dumps(ghost_hits, ensure_ascii=False), now_iso()),
    )


def write_retire_half(conn, *, media_id: int, media_name: str, listen: str,
                      stage: str, same_return: bool, detail: str) -> None:
    conn.execute(
        "INSERT INTO retire_half16(media_id, media_name, listen, stage, same_return,"
        " detail, at) VALUES (?,?,?,?,?,?,?)",
        (media_id, media_name, listen, stage, "是" if same_return else "否",
         detail, now_iso()),
    )


def ledger_rows(conn) -> list[dict]:
    out = []
    for r in conn.execute("SELECT * FROM retire_ledger16 ORDER BY id").fetchall():
        out.append({
            "id": r["id"],
            "media_id": r["media_id"],
            "media_name": r["media_name"],
            "撤前卡名全集": json.loads(r["names_before"]),
            "脏态种类": json.loads(r["dirty_kinds"]),
            "撤后卡有无": json.loads(r["presence_after"]),
            "听法": r["listen"],
            "脏态去向": r["fate"],
            "幽灵映射": json.loads(r["ghost_hits"]),
            "at": r["at"],
        })
    return out


def half_rows(conn) -> list[dict]:
    return [dict(r) | {"同回": r["same_return"] == "是"}
            for r in conn.execute("SELECT * FROM retire_half16 ORDER BY id").fetchall()]
