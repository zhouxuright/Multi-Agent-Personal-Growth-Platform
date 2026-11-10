"""日志接口：写日志会得到复盘官的即时回应，并留下记忆。"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agents import llm
from ..agents.context import build_context
from ..agents.engine import generate_journal_reply
from ..agents.orchestrator import emit_event
from ..agents.stats import add_xp
from ..database import get_db
from ..models import AgentRun, Journal, Memory
from ..schemas import Envelope, JournalCreate, JournalOut
from .common import ok

router = APIRouter(prefix="/journals", tags=["journals"])


@router.get("", response_model=Envelope[list[JournalOut]])
def list_journals(
    limit: int = Query(default=30, ge=1, le=200),
    db: Session = Depends(get_db),
):
    journals = db.scalars(
        select(Journal).order_by(Journal.created_at.desc(), Journal.id.desc()).limit(limit)
    ).all()
    return ok([JournalOut.model_validate(j) for j in journals])


@router.post("", response_model=Envelope[JournalOut])
def create_journal(body: JournalCreate, db: Session = Depends(get_db)):
    journal = Journal(**body.model_dump())
    db.add(journal)
    db.commit()
    db.refresh(journal)

    ctx = build_context(db, body.content)
    reply, engine = generate_journal_reply(ctx, body.content, body.mood, body.energy)

    journal.ai_reply = reply
    db.commit()
    db.refresh(journal)

    # 日志回应可能走 LLM（`generate_journal_reply` 成功就用模型），
    # 所以这条记录必须带上用量，否则日志这条链路的成本永远是 0
    run = AgentRun(
        agent_code="reviewer",
        trigger_event="journal.created",
        input_summary=(body.title or body.content)[:120],
        output_text=reply,
        actions={"mood": body.mood, "energy": body.energy},
        status="success",
        engine=engine,
        latency_ms=0,
    )
    llm.apply_usage(run)
    db.add(run)
    db.add(
        Memory(
            agent_code="reviewer",
            kind="fact",
            content=(
                f"{journal.created_at.strftime('%m-%d')} 情绪 {body.mood}/5、"
                f"精力 {body.energy}/5：{(body.title or body.content)[:80]}"
            ),
            importance=0.7,
        )
    )
    db.commit()

    add_xp(db, 8)
    emit_event(
        db,
        "journal.created",
        f"写下今日日志（情绪 {body.mood}/5）",
        source="user",
        payload={"journal_id": journal.id, "mood": body.mood, "energy": body.energy},
    )
    return ok(JournalOut.model_validate(journal), "日志已记录 · +8 XP")


@router.get("/{journal_id}", response_model=Envelope[JournalOut])
def get_journal(journal_id: int, db: Session = Depends(get_db)):
    journal = db.get(Journal, journal_id)
    if not journal:
        raise HTTPException(status_code=404, detail="日志不存在")
    return ok(JournalOut.model_validate(journal))


@router.delete("/{journal_id}", response_model=Envelope[dict])
def delete_journal(journal_id: int, db: Session = Depends(get_db)):
    journal = db.get(Journal, journal_id)
    if not journal:
        raise HTTPException(status_code=404, detail="日志不存在")
    db.delete(journal)
    db.commit()
    return ok({"deleted": journal_id}, "日志已删除")
