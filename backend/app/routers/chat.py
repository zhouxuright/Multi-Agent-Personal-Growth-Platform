"""多轮对话接口。"""
import json

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agents.conversation import chat, chat_stream
from ..agents.intent import route_intent
from ..agents.registry import AGENT_MAP
from ..agents.tools import can_undo
from ..database import get_db
from ..models import Agent, Conversation
from ..schemas import (
    ActionOut,
    ChatRequest,
    ChatResult,
    CitationOut,
    ConversationOut,
    Envelope,
    MessageOut,
    RouteRequest,
    RouteResult,
)
from .common import ok

router = APIRouter(tags=["chat"])


def _to_actions(items: list[dict]) -> list[ActionOut]:
    return [ActionOut(undoable=can_undo(a["name"]), **a) for a in items]

@router.post("/agents/{code}/chat", response_model=Envelope[ChatResult])
def chat_with_agent(code: str, body: ChatRequest, db: Session = Depends(get_db)):
    if code not in AGENT_MAP:
        raise HTTPException(status_code=404, detail=f"Agent 不存在: {code}")
    try:
        conv, reply, actions, meta = chat(db, code, body.message, body.conversation_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    result = ChatResult(
        conversation_id=conv.id,
        conversation_title=conv.title,
        reply=MessageOut.model_validate(reply),
        engine=reply.engine,
        # 追问由 agents/followup.py 按本轮的动作、数据缺口和引用现场生成，
        # 不再是每个 Agent 写死的三条（那样问什么都推一样的问题）
        suggestions=meta.get("followups") or [],
        actions=_to_actions(actions),
        citations=[CitationOut(**c) for c in meta["citations"]],
        retrieval_used=meta["retrieval_used"],
        # 忠实度判定：每句断言是否被引用支撑。null 表示没评出来，不影响回答本身
        faith=meta.get("faith"),
    )
    return ok(result, "ok")


def _sse(event: str, data: dict) -> str:
    """一条 SSE 记录。必须用 `\n\n` 结尾，否则前端 reader 会一直等下一段。"""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/agents/{code}/chat/stream")
def chat_with_agent_stream(code: str, body: ChatRequest, db: Session = Depends(get_db)):
    """流式对话（SSE）。前端按 `event:` 分流，`delta` 直接追加到气泡。

    和 `/chat` 共用同一套准备与收尾逻辑，区别只在「文本怎么来」：
    模型可用时逐 chunk 转发；规则路径把算好的文本切块模拟打字机。

    依赖注入的 session 在流结束后才释放（FastAPI 的 yield 依赖就是这样），
    所以生成器里可以安全地读写库。但**不能**在生成器里抛异常就跑——
    流已经开始了，HTTP 状态码改不了，只能推一个 `error` 事件。
    """
    if code not in AGENT_MAP:
        raise HTTPException(status_code=404, detail=f"Agent 不存在: {code}")

    def event_stream():
        try:
            for event, data in chat_stream(db, code, body.message, body.conversation_id):
                if event == "done":
                    asst = data["asst"]
                    meta = data["meta"]
                    yield _sse(
                        "done",
                        {
                            "message": MessageOut.model_validate(asst).model_dump(mode="json"),
                            "actions": [
                                ActionOut(undoable=can_undo(a["name"]), **a).model_dump(mode="json")
                                for a in data["actions"]
                            ],
                            "citations": [CitationOut(**c).model_dump(mode="json") for c in meta["citations"]],
                            "suggestions": meta.get("followups") or [],
                            "faith": meta.get("faith"),
                            "retrieval_used": meta["retrieval_used"],
                            "conversation_id": asst.conversation_id,
                        },
                    )
                else:
                    yield _sse(event, data)
        except Exception as exc:  # noqa: BLE001
            # 流已经开始，改不了状态码了，只能把错误当事件推出去
            yield _sse("error", {"message": f"{type(exc).__name__}: {exc}"})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            # nginx 之类的反代默认会攒够 buffer 再发，等于把流式变回一次性
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/route", response_model=Envelope[RouteResult])
def route_message(body: RouteRequest, db: Session = Depends(get_db)):
    """一句话自动分派：先规则匹配，模糊时交给 LLM 分类，最后兜底规划师。"""
    code, reason, method, confidence = route_intent(body.message)
    agent = db.scalar(select(Agent).where(Agent.code == code))
    if agent is None:
        raise HTTPException(status_code=404, detail=f"Agent 不存在: {code}")

    conv, reply, actions, meta = chat(db, code, body.message)

    result = RouteResult(
        agent_code=code,
        agent_name=agent.name,
        agent_role=agent.role,
        emoji=agent.emoji,
        color=agent.color,
        reason=reason,
        method=method,
        confidence=confidence,
        conversation_id=conv.id,
        reply=MessageOut.model_validate(reply),
        actions=_to_actions(actions),
        citations=[CitationOut(**c) for c in meta["citations"]],
        retrieval_used=meta["retrieval_used"],
        faith=meta.get("faith"),
        suggestions=meta.get("followups") or [],
    )
    return ok(result, f"已分派给 {agent.name}（{agent.role}）")


@router.get("/conversations", response_model=Envelope[list[ConversationOut]])
def list_conversations(
    agent_code: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    stmt = select(Conversation).order_by(Conversation.updated_at.desc()).limit(limit)
    if agent_code:
        stmt = stmt.where(Conversation.agent_code == agent_code)
    items = db.scalars(stmt).all()
    return ok([ConversationOut.model_validate(c) for c in items])


@router.get("/conversations/{conversation_id}", response_model=Envelope[ConversationOut])
def get_conversation(conversation_id: int, db: Session = Depends(get_db)):
    conv = db.get(Conversation, conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="会话不存在")
    return ok(ConversationOut.model_validate(conv))


@router.delete("/conversations/{conversation_id}", response_model=Envelope[dict])
def delete_conversation(conversation_id: int, db: Session = Depends(get_db)):
    conv = db.get(Conversation, conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="会话不存在")
    db.delete(conv)
    db.commit()
    return ok({"deleted": conversation_id}, "会话已删除")
