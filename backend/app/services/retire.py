"""介质撤卡: 两听法 (拒绝 / 允许撤) 的收口实现.

一次撤卡只听一种:
  * 听拒绝 -> 卡仍在列表, 错位/残留原样, 映射与在途行数不动.
  * 听允许撤 -> 卡从列表消失, 脏态去向写进撤脏册16, 副卡成为当前卡,
              且不得残留任何指向已删卡的幽灵映射.

听法未定而有脏态时, 该次撤卡一律拒绝 (409 · 听法未定), 绝不擅自允许.
任何一次半截失败都同回介质列表与在途, 并把水位写进撤脏半16.
"""
from __future__ import annotations

from fastapi import HTTPException

from app.db import connect
from app.services.evidence import (
    ghost_scan,
    half_rows,
    ledger_rows,
    refresh_side_copies,
    write_retire_half,
    write_retire_ledger,
)
from app.services.common import now_iso

LISTENS = ("拒绝", "允许撤")


# ---------------------------------------------------------------------------
# 听完法 (持久化, 进程重开后仍生效)
# ---------------------------------------------------------------------------
def get_listen(conn) -> str | None:
    row = conn.execute("SELECT value FROM app_state WHERE key='retire_listen'").fetchone()
    return row["value"] if row else None


def set_listen(conn, listen: str) -> str:
    if listen not in LISTENS:
        raise HTTPException(400, "听法只能是 拒绝 或 允许撤")
    conn.execute(
        "INSERT INTO app_state(key, value) VALUES ('retire_listen', ?)"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (listen,),
    )
    return listen


def _dirty_kinds(conn, media_id: int) -> tuple[list[str], list[dict], list[dict]]:
    inflight = [dict(r) for r in conn.execute(
        "SELECT lba, phys_no, generation FROM map_rows WHERE media_id=? AND align='错位' ORDER BY lba",
        (media_id,),
    ).fetchall()]
    residual = [dict(r) for r in conn.execute(
        "SELECT phys_no, kind, payload FROM blocks WHERE media_id=? AND kind='残留' ORDER BY phys_no",
        (media_id,),
    ).fetchall()]
    kinds = []
    if inflight:
        kinds.append("错位")
    if residual:
        kinds.append("残留")
    return kinds, inflight, residual


def _presence(conn, media_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
    return dict(row) if row else None


def _current(conn) -> dict | None:
    row = conn.execute("SELECT * FROM media WHERE active='是' ORDER BY id LIMIT 1").fetchone()
    return dict(row) if row else None


def retire_media(media_id: int, listen: str | None = None,
                 fault: str | None = None) -> dict:
    """执行一次撤卡. 由调用方保证 media_id 存在性; 这里自行管理事务."""
    conn = connect()
    try:
        media = conn.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
        if media is None:
            raise HTTPException(404, "介质不在")

        names_before = [r["name"] for r in conn.execute("SELECT name FROM media ORDER BY id")]
        dirty, inflight, residual = _dirty_kinds(conn, media_id)

        chosen = listen if listen in LISTENS else None
        if chosen:
            set_listen(conn, chosen)
        else:
            chosen = get_listen(conn)

        # 有未收口脏态而听法未定: 一律拒绝, 卡与脏态都不动.
        if dirty and chosen is None:
            conn.commit()
            raise HTTPException(409, detail={
                "reason": "听法未定",
                "listen": None,
                "media_id": media_id,
                "media_name": media["name"],
                "脏态种类": dirty,
                "错位行数": len(inflight),
                "残留块数": len(residual),
            })

        # 听拒绝: 卡在列表, 错位残留原样, 映射行数不得清空.
        if dirty and chosen == "拒绝":
            write_retire_ledger(
                conn,
                media_id=media_id,
                media_name=media["name"],
                names_before=names_before,
                dirty_kinds=dirty,
                presence_after=_presence(conn, media_id),
                listen="拒绝",
                fate="拒绝撤卡：错位与残留原样保留，未做任何映射/块表改动",
                ghost_hits=[],
            )
            conn.commit()
            raise HTTPException(409, detail={
                "listen": "拒绝",
                "reason": "听拒绝：卡仍在列表",
                "media_id": media_id,
                "media_name": media["name"],
                "脏态种类": dirty,
                "错位行数": len(inflight),
                "残留块数": len(residual),
            })

        # 干净卡即便没有听法也允许撤 (净撤16甲).
        listen_used = "允许撤"

        # 最后一张卡不能撤.
        if media["active"] == "是":
            other = conn.execute(
                "SELECT id, name FROM media WHERE id<>? ORDER BY id LIMIT 1", (media_id,)
            ).fetchone()
            if other is None:
                raise HTTPException(409, detail={
                    "listen": listen_used,
                    "reason": "最后一张卡不能撤",
                    "media_id": media_id,
                })
        else:
            other = conn.execute(
                "SELECT id, name FROM media WHERE id<>? ORDER BY id LIMIT 1", (media_id,)
            ).fetchone()

        # 脏态去向必须可核: 写明收口/转存.
        fate_parts = []
        if inflight:
            fate_parts.append(
                f"错位{len(inflight)}行转存撤脏册16({','.join('逻'+str(r['lba'])+'→物'+str(r['phys_no']) for r in inflight)})后随卡撤除"
            )
        if residual:
            fate_parts.append(
                f"残留{len(residual)}块转存撤脏册16(物{','.join(str(r['phys_no']) for r in residual)})，其擦除队行随卡一并收口"
            )
        fate = "；".join(fate_parts) if fate_parts else "无脏态"

        conn.execute("SAVEPOINT retire16")
        try:
            # 留下未撤卡的旁证抄本 (副卡自有在途不被误伤).
            refresh_side_copies(conn, exclude_media_id=media_id)

            if media["active"] == "是" and other is not None:
                conn.execute("UPDATE media SET active='否' WHERE id=?", (media_id,))
                conn.execute("UPDATE media SET active='是' WHERE id=?", (other["id"],))

            # 已撤卡任何引用都不留: 映射/块表/核读/擦除/迁迹/旁证.
            conn.execute("DELETE FROM verify_proj WHERE media_id=?", (media_id,))
            conn.execute("DELETE FROM erase_jobs WHERE media_id=?", (media_id,))
            conn.execute("DELETE FROM trail_events WHERE media_id=?", (media_id,))
            conn.execute("DELETE FROM io_log WHERE media_id=?", (media_id,))
            conn.execute("DELETE FROM side_inflight_copy WHERE media_id=?", (media_id,))
            conn.execute("DELETE FROM map_rows WHERE media_id=?", (media_id,))
            conn.execute("DELETE FROM blocks WHERE media_id=?", (media_id,))
            conn.execute("DELETE FROM media WHERE id=?", (media_id,))
            conn.execute(
                "INSERT INTO retired_tombstone(media_id, media_name, at) VALUES (?,?,?)",
                (media_id, media["name"], now_iso()),
            )

            if fault == "半截":
                conn.execute("ROLLBACK TO retire16")
                conn.execute("RELEASE retire16")
                # 同回验证: 介质列表与在途与撤前一致.
                same_return = (
                    [m["name"] for m in conn.execute("SELECT name FROM media ORDER BY id")] == names_before
                    and conn.execute(
                        "SELECT COUNT(*) AS n FROM map_rows WHERE media_id=? AND align='错位'",
                        (media_id,),
                    ).fetchone()["n"] == len(inflight)
                )
                write_retire_half(
                    conn,
                    media_id=media_id,
                    media_name=media["name"],
                    listen=listen_used,
                    stage="删映射前中断",
                    same_return=same_return,
                    detail="注入半截，撤卡改动已同回介质列表与在途",
                )
                write_retire_ledger(
                    conn,
                    media_id=media_id,
                    media_name=media["name"],
                    names_before=names_before,
                    dirty_kinds=dirty,
                    presence_after=_presence(conn, media_id),  # 半截同回，卡仍在
                    listen=listen_used,
                    fate="半截同回：撤卡改动未落地，卡仍在列表，脏态仍在",
                    ghost_hits=[],
                )
                conn.commit()
                raise HTTPException(500, detail={
                    "listen": listen_used,
                    "reason": "半截失败，已同回",
                    "media_id": media_id,
                    "media_name": media["name"],
                    "同回": same_return,
                })

            ghost = ghost_scan(conn)
            if ghost["hits"]:
                # 幽灵错账: 回到撤卡前的水位, 卡与在途同回.
                conn.execute("ROLLBACK TO retire16")
                conn.execute("RELEASE retire16")
                same_return = (
                    [m["name"] for m in conn.execute("SELECT name FROM media ORDER BY id")] == names_before
                    and conn.execute(
                        "SELECT COUNT(*) AS n FROM map_rows WHERE media_id=? AND align='错位'",
                        (media_id,),
                    ).fetchone()["n"] == len(inflight)
                )
                write_retire_half(
                    conn,
                    media_id=media_id,
                    media_name=media["name"],
                    listen=listen_used,
                    stage="幽灵校验",
                    same_return=same_return,
                    detail=f"发现幽灵映射，已同回: {ghost['hits']}",
                )
                conn.commit()
                raise HTTPException(500, detail={
                    "listen": listen_used,
                    "reason": "幽灵映射校验失败，已同回",
                    "hits": ghost["hits"],
                    "同回": same_return,
                })

            conn.execute("RELEASE retire16")

            write_retire_ledger(
                conn,
                media_id=media_id,
                media_name=media["name"],
                names_before=names_before,
                dirty_kinds=dirty,
                presence_after=None,  # 目标卡已不在列表
                listen=listen_used,
                fate=fate,
                ghost_hits=ghost["hits"],
            )
            conn.commit()
            return {
                "id": media_id,
                "name": media["name"],
                "result": "已撤",
                "listen": listen_used,
                "脏态种类": dirty,
                "脏态去向": fate,
                "撤前卡名全集": names_before,
                "当前卡": _current(conn),
                "幽灵映射": ghost,
            }
        except HTTPException:
            raise
        except Exception:
            try:
                conn.execute("ROLLBACK TO retire16")
                conn.execute("RELEASE retire16")
            except Exception:
                conn.rollback()
            raise
    finally:
        conn.close()


def retire_page_contract(conn) -> dict:
    """介质页契约: 撤卡钮必须在, 三格齐全, 六面同屏."""
    return {
        "buttons": {
            "撤卡": True,
            "切到这张": True,
            "冻结": True,
        },
        "撤卡听法": get_listen(conn) or "未定",
        "撤脏册16格": ["撤前卡名全集", "脏态种类", "撤后卡有无"],
        "同屏": ["介质", "在途", "盘面", "映射", "擦除", "核读"],
        "禁冒充": ["切当前卡视图", "冻结"],
    }


__all__ = [
    "retire_media",
    "retire_page_contract",
    "get_listen",
    "set_listen",
    "ledger_rows",
    "half_rows",
]
