"""FastAPI 入口：改音确认 API + 播报端读句 API。"""
from __future__ import annotations

import json
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import service
from .db import init_db
from .schemas import (
    EntryOut,
    SentenceReadingOut,
    TicketOut,
    TicketSubmitIn,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    service.seed_if_empty()
    yield


app = FastAPI(
    title="电台共用词表改音确认 API",
    description=(
        "几档电台节目共用一份播报词表。编辑提交词条增删改生成更正单（带逐句"
        "变音预览快照），确认时重新校验词条值与逐句变音明细，全部对得上才生效；"
        "否则整单退回并报告当前差异，词表不变。"
    ),
    version="1.0.0",
    lifespan=lifespan,
)


@app.exception_handler(service.TicketError)
def _ticket_error_handler(_: Request, exc: service.TicketError) -> JSONResponse:
    # 确认被退回时 message 本身是结构化 JSON（含 diff），解析后返回
    try:
        payload = json.loads(exc.message)
    except (json.JSONDecodeError, TypeError):
        payload = {"message": exc.message}
    return JSONResponse(status_code=exc.status_code, content=payload)


@app.get("/health", tags=["meta"])
def health() -> dict:
    return {"status": "ok"}


# ---------- 编辑端：更正单 ----------

@app.post("/tickets", response_model=TicketOut, status_code=201,
          tags=["编辑端-更正单"],
          summary="提交词条增删改，返回单号与所有变音句的新旧读法")
def submit_ticket(body: TicketSubmitIn) -> dict:
    return service.submit_ticket(
        [c.model_dump() for c in body.changes], body.note
    )


@app.post("/tickets/{ticket_no}/confirm", response_model=TicketOut,
          tags=["编辑端-更正单"],
          summary="确认更正单：两项校验都通过才生效，否则退回并返回当前差异")
def confirm_ticket(ticket_no: str) -> dict:
    return service.confirm_ticket(ticket_no)


@app.get("/tickets/{ticket_no}", response_model=TicketOut,
         tags=["编辑端-更正单"], summary="查询更正单（含变音预览/退回差异）")
def get_ticket(ticket_no: str) -> dict:
    return service.get_ticket(ticket_no)


# ---------- 编辑端：词表 ----------

@app.get("/entries", response_model=list[EntryOut], tags=["编辑端-词表"],
         summary="查看当前生效词表（长词条在前）")
def list_entries() -> list[dict]:
    return service.list_entries()


# ---------- 播报端：按已生效词表取逐句读法 ----------

@app.get("/programs", tags=["播报端"], summary="节目列表")
def list_programs() -> list[dict]:
    return service.list_programs()


@app.get("/broadcast/{program_code}",
         response_model=list[SentenceReadingOut], tags=["播报端"],
         summary="取某档节目全部句子的逐句读法（只读已生效词表）")
def program_readings(program_code: str) -> list[dict]:
    return service.list_program_readings(program_code)


@app.get("/broadcast/{program_code}/sentences/{sentence_no}",
         response_model=SentenceReadingOut, tags=["播报端"],
         summary="取单句读法（按句编号）")
def sentence_reading(program_code: str, sentence_no: int) -> dict:
    return service.get_sentence_reading(program_code, sentence_no)
