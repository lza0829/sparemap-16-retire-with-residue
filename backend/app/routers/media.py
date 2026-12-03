from __future__ import annotations
from pydantic import BaseModel, Field
from fastapi import APIRouter, HTTPException
from app.db import db
from app.services.remap import face, list_media, media_one, set_active, set_frozen
from app.services.evidence import ghost_scan, half_rows, ledger_rows
from app.services.retire import get_listen, retire_media, retire_page_contract, set_listen
from app.services.common import row_dict

router = APIRouter()


class ActiveIn(BaseModel):
    media_id: int = Field(ge=1)


class RetireIn(BaseModel):
    media_id: int = Field(ge=1)
    listen: str | None = None
    fault: str | None = None


class ListenIn(BaseModel):
    listen: str


class FreezeIn(BaseModel):
    frozen: bool


@router.get("/介质")
def get_media():
    with db() as conn:
        return list_media(conn)


@router.get("/介质/当前")
def current_media():
    with db() as conn:
        return row_dict(media_one(conn))


@router.post("/介质/切换")
def switch_media(body: ActiveIn):
    with db() as conn:
        return set_active(conn, body.media_id)


@router.post("/介质/撤卡")
def drop_media(body: RetireIn):
    return retire_media(body.media_id, listen=body.listen, fault=body.fault)


@router.get("/介质/撤卡听法")
def read_listen():
    with db() as conn:
        return {"listen": get_listen(conn)}


@router.post("/介质/撤卡听法")
def write_listen(body: ListenIn):
    with db() as conn:
        return {"listen": set_listen(conn, body.listen)}


@router.post("/介质/冻结")
def freeze_media(body: FreezeIn):
    with db() as conn:
        return set_frozen(conn, body.frozen)


@router.get("/盘面")
def get_face():
    with db() as conn:
        return face(conn)


@router.get("/页面/介质")
def page_contract():
    with db() as conn:
        return retire_page_contract(conn)


@router.get("/撤脏册16")
def retire_ledger():
    with db() as conn:
        return ledger_rows(conn)


@router.get("/撤脏半16")
def retire_half_ledger():
    with db() as conn:
        return half_rows(conn)


@router.get("/幽灵映射")
def ghosts():
    with db() as conn:
        return ghost_scan(conn)


@router.get("/旁证抄本")
def side_copies():
    with db() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM side_inflight_copy ORDER BY media_id, lba"
        ).fetchall()]


@router.get("/擦除/全表")
def erase_full_table():
    with db() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM erase_jobs ORDER BY media_id, id"
        ).fetchall()]


@router.get("/在途/全表")
def inflight_full_table():
    with db() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM map_rows WHERE align='错位' ORDER BY media_id, lba"
        ).fetchall()]


@router.get("/盘面/全表")
def face_full_table():
    with db() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT media_id, phys_no, kind, payload, wear, soft_hits FROM blocks"
            " ORDER BY media_id, phys_no"
        ).fetchall()]
