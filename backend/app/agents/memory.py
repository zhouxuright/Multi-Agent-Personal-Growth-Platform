"""记忆层：写入、打分、注入、遗忘。

三条设计线：
1. **作用域** —— `global` 是所有 Agent 共享的硬约束与稳定偏好（「膝盖有伤不能跑步」），
   `agent` 只对创建它的 Agent 可见。多 Agent 相对单 Agent 最实在的收益就在这里：
   守夜发现的约束，阿序排计划时会自动避开。
2. **时间衰减** —— 记忆不是越多越好。90 天没被用过的记忆权重会下降，
   避免上下文里塞满半年前的琐事。衰减在读取时计算，不写库、不需要后台任务。
3. **槽位覆盖** —— 「我搬到杭州了」必须让「住北京」退场，否则两条并存，
   Agent 每次随机看到一条，行为忽左忽右。覆盖不删除，留 `superseded_by` 链，
   能回答「我什么时候改的口径」。
"""
from __future__ import annotations

import math
import re
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..models import Memory

GLOBAL = "global"
AGENT = "agent"

ACTIVE = "active"
ARCHIVED = "archived"
SUPERSEDED = "superseded"

MAX_GLOBAL = 4
MAX_TOTAL = 6
DECAY_HALF_LIFE_DAYS = 90
DECAY_FLOOR = 0.35

# ---------------------------------------------------------------- 槽位
#
# 只给**天然单值**的属性开槽位，这是这套设计的第一原则：
# 「住哪」只能有一个答案，所以新答案该覆盖旧答案；
# 但「过敏」可以有很多个，「不吃辣」和「不吃香菜」同时成立，
# 给它们开槽位会把第二条真事实误杀。宁可少覆盖，也不能把有效记忆冲掉。
#
# 槽位值从正文里现取，不另存一列：正文本身是不变的，
# 重新提取的结果一定一致，多存一份反而会出现两处不同步。
SLOT_RULES: dict[str, tuple[re.Pattern[str], ...]] = {
    "residence": (
        re.compile(r"(?:搬到|住在|家住|定居在?|现居)\s*([\u4e00-\u9fa5A-Za-z]{2,10})"),
    ),
    "wake": (
        re.compile(r"(?:每天|通常|习惯)?\s*(\d{1,2})\s*[:：点]\s*(\d{1,2})?\s*(?:起床|起来)"),
        re.compile(r"(?:起床|早起)(?:时间)?(?:是|在)?\s*(\d{1,2})\s*[:：点]"),
    ),
    "sleep": (
        re.compile(r"(?:每天|通常|习惯)?\s*(\d{1,2})\s*[:：点]\s*(\d{1,2})?\s*(?:睡觉|入睡|上床)"),
        re.compile(r"(?:睡觉|入睡)(?:时间)?(?:是|在)?\s*(\d{1,2})\s*[:：点]"),
    ),
    "job": (
        re.compile(r"(?:我是(?:一名|一个)?|职业是|工作是)\s*([\u4e00-\u9fa5A-Za-z]{2,12})"),
    ),
}


def detect_slot(text: str) -> tuple[str, str]:
    """从正文里认出「这是哪个单值属性的第几个值」。认不出返回 ("", "")。

    返回 (槽位, 归一化后的值)。值不同才构成覆盖，值相同只更新重要度。
    """
    raw = (text or "").strip()
    if not raw:
        return "", ""
    for slot, patterns in SLOT_RULES.items():
        for rx in patterns:
            m = rx.search(raw)
            if not m:
                continue
            groups = [g for g in m.groups() if g]
            if not groups:
                continue
            value = "".join(groups)
            # 起床/睡觉取到的是时刻，统一成 HH:MM，避免「7点」和「07:00」被当成两个值
            if slot in ("wake", "sleep"):
                hour = int(groups[0])
                minute = int(groups[1]) if len(groups) > 1 else 0
                value = f"{hour:02d}:{minute:02d}"
            else:
                # 「搬到杭州了」取到「杭州了」，尾巴的语气词要剥掉，
                # 否则「搬到杭州了」和「搬到杭州」会被判成两个不同的值
                value = re.sub(r"[了啦吧呀嘛哈呢]$", "", value)
            if not value:
                continue
            return slot, value
    return "", ""


# 「今日建议」「本周复盘」这类是一次性产出，不是长期事实。
# 以前 run_agent 每次跑完都往记忆里写，结果 141 条记忆里一半是重复的日报标题，
# 每次对话注入的都是这些噪声。这里做一道闸：像一次性产出的不落记忆。
EPISODIC_MARKERS = (
    "今日建议",
    "今日复盘",
    "今日作战地图",
    "本周复盘",
    "今日学习路径",
    "财务教练建议",
    "健康动作建议",
    "数据快照",
    "守住一个动作",
    "最容易守住",
)

# 真正值得长期记住的：用户自己的约束、偏好、事实
DURABLE_MARKERS = (
    "我",
    "偏好",
    "不能",
    "不要",
    "过敏",
    "有伤",
    "习惯",
    "目标",
    "每天",
    "固定",
)


def looks_durable(text: str) -> bool:
    """判断一段输出值不值得进长期记忆。

    规则很保守：一次性产出一律不要，剩下的还得像「关于用户本人的事实」。
    宁可少记，也不要把噪声塞进上下文——错记一条会在之后每次对话里误导 Agent。
    """
    clean = (text or "").strip()
    if len(clean) < 8 or len(clean) > 240:
        return False
    if any(marker in clean[:24] for marker in EPISODIC_MARKERS):
        return False
    # Markdown 小标题、表格、列表多半是报告结构，不是结论
    if clean.startswith(("#", "|", "-", "*", ">", "1.", "2.", "3.")):
        return False
    return any(marker in clean for marker in DURABLE_MARKERS)


def score(memory: Memory, now: datetime | None = None) -> float:
    """重要度 × 时间衰减。最近用过的时间优先于创建时间。"""
    now = now or datetime.now()
    ref = memory.last_used_at or memory.created_at or now
    days = max(0, (now - ref).days)
    decay = max(DECAY_FLOOR, math.exp(-days / DECAY_HALF_LIFE_DAYS * math.log(2)))
    return round(float(memory.importance or 0.5) * decay, 4)


def pick(db: Session, code: str, limit: int = MAX_TOTAL) -> list[Memory]:
    """取该 Agent 本次对话要注入的记忆：全局约束优先，再按得分补私有记忆。"""
    now = datetime.now()
    globals_ = db.scalars(
        select(Memory)
        .where(Memory.scope == GLOBAL, Memory.status == ACTIVE)
        .order_by(Memory.importance.desc(), Memory.id.desc())
        .limit(MAX_GLOBAL)
    ).all()

    own = db.scalars(
        select(Memory)
        .where(Memory.agent_code == code, Memory.scope != GLOBAL, Memory.status == ACTIVE)
        .order_by(Memory.importance.desc(), Memory.created_at.desc())
        .limit(40)
    ).all()
    own = sorted(own, key=lambda m: score(m, now), reverse=True)

    picked: list[Memory] = list(globals_)
    seen = {m.id for m in picked}
    for m in own:
        if len(picked) >= limit:
            break
        if m.id in seen:
            continue
        picked.append(m)
        seen.add(m.id)
    return picked[:limit]


def touch(db: Session, memories: list[Memory]) -> None:
    """标记这些记忆刚被用过，供下次衰减计算。"""
    if not memories:
        return
    ids = [m.id for m in memories]
    db.execute(update(Memory).where(Memory.id.in_(ids)).values(last_used_at=datetime.now()))
    db.commit()


def _visible_old(db: Session, item: Memory, slot: str) -> list[Memory]:
    """找出和新事实同槽位、且当前仍然生效的旧记忆。"""
    stmt = select(Memory).where(
        Memory.slot == slot,
        Memory.status == ACTIVE,
        Memory.id != item.id,
    )
    rows = list(db.scalars(stmt).all())
    # 只覆盖「新事实看得见的那一层」：全局槽位对所有 Agent 生效，
    # 私有槽位只覆盖同一个 Agent 的。否则 A 的私有偏好会被 B 的随口一说冲掉。
    out: list[Memory] = []
    for old in rows:
        if old.scope == GLOBAL or old.agent_code == item.agent_code or item.scope == GLOBAL:
            out.append(old)
    return out


def supersede_conflicts(db: Session, item: Memory) -> list[Memory]:
    """写入新事实后，把同槽位但值不同的旧事实标记为「已被取代」。

    不删除：旧事实留在库里并指向新事实，才能回答「我什么时候改的口径」。
    也不改 archived：`archived` 是「用户主动遗忘」，`superseded` 是「事实更新」，
    两者混在一起的话，记忆体检会把正常的口径更新报成需要处理的脏数据。
    """
    if not item.slot:
        return []
    _slot, new_value = detect_slot(item.content)
    if not new_value:
        return []

    replaced: list[Memory] = []
    for old in _visible_old(db, item, item.slot):
        _old_slot, old_value = detect_slot(old.content)
        # 取不出旧值就不敢覆盖——宁可两条并存，也不能凭猜把有效记忆废掉
        if not old_value or old_value == new_value:
            continue
        old.status = SUPERSEDED
        old.superseded_by = item.id
        old.superseded_at = datetime.now()
        replaced.append(old)
        # 旧事实的重要度和作用域要传给新事实，否则一条全局硬约束被随口一提覆盖后
        # 降级成某个 Agent 的私有记忆，其他 Agent 就再也看不到了
        item.importance = max(float(item.importance or 0.5), float(old.importance or 0.5))
        if old.scope == GLOBAL:
            item.scope = GLOBAL

    if replaced:
        db.commit()
        db.refresh(item)
    return replaced


def chain(db: Session, memory_id: int) -> list[Memory]:
    """取一条记忆的完整口径链：从最早到最新。

    向前沿 `superseded_by` 找最新，向后按 `superseded_by == id` 找历史。
    只做两跳：链正常只有几节，做深了万一有环会死循环。
    """
    start = db.get(Memory, memory_id)
    if start is None:
        return []

    # 先回到链头
    head = start
    for _ in range(8):
        prev = db.scalar(select(Memory).where(Memory.superseded_by == head.id).limit(1))
        if prev is None:
            break
        head = prev

    out: list[Memory] = [head]
    seen = {head.id}
    cur = head
    for _ in range(8):
        if not cur.superseded_by:
            break
        nxt = db.get(Memory, cur.superseded_by)
        if nxt is None or nxt.id in seen:
            break
        out.append(nxt)
        seen.add(nxt.id)
        cur = nxt
    return out


def remember(
    db: Session,
    code: str,
    content: str,
    scope: str = AGENT,
    importance: float = 0.6,
    kind: str = "fact",
) -> Memory:
    """写入一条记忆。

    三件事按顺序：完全同内容只提重要度 → 认出槽位 → 同槽位不同值时覆盖旧的。
    """
    text = (content or "").strip()
    if not text:
        raise ValueError("记忆内容不能为空")
    scope = GLOBAL if scope == GLOBAL else AGENT

    existing = db.scalar(select(Memory).where(Memory.content == text).limit(1))
    if existing is not None:
        # 同一句话已经以全局身份存在时，不必再存一份私有副本——
        # 全局本来就会被所有 Agent 读到，再存一份只会让同一事实出现两条，
        # 记忆体检还会把它报成重复。
        existing.importance = max(float(existing.importance or 0.5), float(importance))
        existing.agent_code = code or existing.agent_code
        # 之前被遗忘过的内容又被明确提起，说明它其实重要，复活它
        existing.status = ACTIVE
        existing.superseded_by = None
        existing.superseded_at = None
        db.commit()
        db.refresh(existing)
        return existing

    slot, _value = detect_slot(text)
    item = Memory(
        agent_code=code,
        kind=kind,
        content=text[:500],
        importance=max(0.0, min(1.0, float(importance))),
        scope=scope,
        status=ACTIVE,
        slot=slot,
    )
    db.add(item)
    db.flush()
    supersede_conflicts(db, item)
    db.commit()
    db.refresh(item)
    return item


def archive(db: Session, ids: list[int]) -> int:
    """软删除：留档但不再注入上下文。比硬删安全——用户点错了还能捞回来。"""
    if not ids:
        return 0
    result = db.execute(
        update(Memory).where(Memory.id.in_(ids), Memory.status == ACTIVE).values(status=ARCHIVED)
    )
    db.commit()
    return result.rowcount or 0


def list_for(
    db: Session,
    code: str | None = None,
    limit: int = 50,
    include_superseded: bool = False,
) -> list[Memory]:
    """列出记忆：不传 code 时返回全部（含全局）。默认只看还在用的。

    `include_superseded=True` 时把被取代的旧事实也带出来，
    前端才能画出「北京 → 杭州」这条口径链。
    """
    statuses = [ACTIVE, SUPERSEDED] if include_superseded else [ACTIVE]
    stmt = (
        select(Memory)
        .where(Memory.status.in_(statuses))
        .order_by(Memory.importance.desc(), Memory.id.desc())
        .limit(limit)
    )
    if code:
        stmt = stmt.where((Memory.agent_code == code) | (Memory.scope == GLOBAL))
    return list(db.scalars(stmt).all())


def render(memories: list[Memory]) -> tuple[str, str]:
    """渲染成提示词里的两段：全局约束 / 私有记忆。"""
    globals_ = [m.content for m in memories if m.scope == GLOBAL]
    own = [m.content for m in memories if m.scope != GLOBAL]
    g = "\n".join(f"- {c}" for c in globals_)
    o = "\n".join(f"- {c}" for c in own)
    return g, o
