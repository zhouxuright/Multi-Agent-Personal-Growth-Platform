"""记忆体检（E）：把「重复 / 矛盾 / 噪声」三类脏记忆挑出来，交给用户裁决。

为什么需要它：
记忆是 Agent 判断的地基。地基脏了，五个 Agent 会一起错，而且错得很自信。
实际跑下来最常见的三类问题：

1. **重复** —— 同一句话换了标点、加了日期，记了十几遍。
   后果不是「浪费空间」，而是 `pick()` 的 6 个名额被同一件事占满，
   别的有用记忆永远挤不进来。
2. **矛盾** —— 「我晚上效率高」和「我早上效率高」并存。
   Agent 每次只能随机看到其中一条，于是行为忽左忽右，用户觉得它「没记住我说的话」。
3. **噪声** —— 日报、周报、作战地图这类一次性产出被当成长期事实。
   它们有日期，过期即废，但会一直占据注入名额。

检测不依赖 LLM：字符二元组相似度 + 极性/反义判断，够用且零成本、可解释。
裁决不硬删：默认软删除（archived），点错了还能捞回来。
"""
from __future__ import annotations

import re

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Memory
from . import memory as mem

# 相似度阈值
# 0.68 而不是 0.72：LLM 生成的同一句话，换两个词的措辞差异会让二元组重合度掉到 0.7 附近。
# 实测「你的月储蓄率目标停在 25%，7 天没推进」的十种说法，两两包含度在 0.66~0.72 之间，
# 阈值 0.72 一条都聚不上，它们就散在库里既不算重复也不算矛盾，白占名额。
DUP_THRESHOLD = 0.68
# 判断「在说同一件事」用包含度，不用 Jaccard：
# 「我膝盖有伤不能跑步」和「我膝盖好了可以跑步」长度差一截，Jaccard 只有 0.43，
# 但它们确实在说同一件事。包含度只看短的那条有多少被长的那条覆盖，更适合这个场景。
TOPIC_THRESHOLD = 0.32

# 判矛盾要求两条确实在说同一件事，不能只是「提到了同一个对象」。
# 门槛取 0.33，和「同一话题」基本一致——真正把误报挡住的是下面两个额外条件，
# 而不是单纯把阈值抬高（抬高会连真矛盾一起漏掉）。
ANTONYM_THRESHOLD = 0.33
NEGATION_THRESHOLD = 0.33

# 「只有否定词差异」这条判据只在短句上成立。
# 「我不喜欢喝咖啡」和「我每天必须喝咖啡」九字对九字，否定就是全部差异，判得准；
# 但长句里否定词可能挂在从句上（「还挂着账单任务没动」），
# 和另一句的「帮我建个账单任务」共享对象却毫无冲突，实测误报过十几组。
# 所以超过这个长度就只认反义词对，不认否定词。
NEGATION_MAX_LEN = 40

# 否定词：出现在一条里、不出现在另一条里，往往就是相反的结论
NEGATIONS = ("不", "没", "别", "无", "非", "未", "勿")

# 成对的反义表达：一条里出现左边、另一条里出现右边，就是矛盾
#
# 表里**只放具体、不易误伤的词**。曾经有 ("前", "后")，结果
# 「周五前整理账单」和「做完后只回答一个问题」被判成「说法相反」——
# 中文里「前」「后」到处都是（之前 / 之后 / 然后 / 以后），
# 它们在不同句子里根本不是对立面。单字对只留语义够窄的。
ANTONYMS: tuple[tuple[str, str], ...] = (
    ("高", "低"),
    ("多", "少"),
    ("早", "晚"),
    ("快", "慢"),
    ("增加", "减少"),
    ("喜欢", "讨厌"),
    ("擅长", "不擅长"),
    ("早上", "晚上"),
    ("晨", "夜"),
    ("有效", "无效"),
    ("适合", "不适合"),
    ("可以", "不能"),
    ("能", "不能"),
    ("坚持", "放弃"),
)

# 判断「在说同一件事」时忽略的高频虚词
STOP_BIGRAMS = {
    "用户", "我的", "我们", "一个", "可以", "应该", "需要", "比较", "有点",
    "今天", "最近", "感觉", "觉得", "就是", "还是", "已经", "因为", "所以",
}

PUNCT = re.compile(r"[\s，。、；：！？,.;:!?~～\-—_（）()\[\]【】\"'“”‘’]")

# 写记忆时会自动加的前缀。「用户曾问：我还有哪些没做」和「用户曾问：完成写」
# 的包含度能到 0.4，全是这层壳贡献的，不剥掉会把任意两条记录都判成矛盾。
SCAFFOLD = ("用户曾问", "用户问", "用户说", "用户提到", "用户偏好", "用户")

# ---- 进度快照 ----
# 「当前主线：… 进度 62%」这类记录不是重复，是同一件事在不同时间点的快照。
# 判成重复技术上没错（确实占名额），但处理方式不同：重复要合并，快照只需留最新。
# 单个信号不足以定性 —— 「我每天 7 点起床，已连续 30 天」是事实不是快照，
# 所以要命中 2 个以上信号才认。
SNAPSHOT_SIGNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"进度\s*\d+\s*%"),
    re.compile(r"今日进度"),
    re.compile(r"\d+\s*/\s*\d+\s*已完成"),
    re.compile(r"本周打卡\s*\d+\s*次"),
    re.compile(r"连续(?:活跃|打卡)\s*\d+\s*天"),
    re.compile(r"当前主线"),
    re.compile(r"完成率\s*\d+\s*%"),
    re.compile(r"还剩\s*\d+\s*[天项]"),
)


def _norm(text: str) -> str:
    s = PUNCT.sub("", (text or "").lower())
    for prefix in SCAFFOLD:
        if s.startswith(prefix):
            s = s[len(prefix) :]
            break
    return s


def lcs(a: str, b: str) -> str:
    """最长公共子串。用来确认两条记忆是不是在说同一件事。"""
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return ""
    best_len, best_end = 0, 0
    prev = [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best_len:
                    best_len, best_end = cur[j], i
        prev = cur
    return a[best_end - best_len : best_end]


def _bigrams(text: str) -> set[str]:
    s = _norm(text)
    if len(s) < 2:
        return {s} if s else set()
    return {s[i : i + 2] for i in range(len(s) - 1)} - STOP_BIGRAMS


def similarity(a: str, b: str) -> float:
    """字符二元组 Jaccard。中文不用分词也能抓住「同一句话换了说法」。"""
    ba, bb = _bigrams(a), _bigrams(b)
    if not ba or not bb:
        return 0.0
    inter = len(ba & bb)
    return round(inter / len(ba | bb), 4)


def containment(a: str, b: str) -> float:
    """包含度：短的那条有多少比例出现在长的那条里。"""
    ba, bb = _bigrams(a), _bigrams(b)
    if not ba or not bb:
        return 0.0
    return round(len(ba & bb) / min(len(ba), len(bb)), 4)


def _has_negation(text: str) -> bool:
    return any(neg in text for neg in NEGATIONS)


def _antonym_hit(a: str, b: str) -> str | None:
    """找出两条记忆里互相打架的那对词。

    表里有几对存在**子串包含**关系：「无效」含「有效」、「不擅长」含「擅长」、
    「不能」含「能」。直接写 `"有效" in a` 会把「无效」也判成「有效」，
    于是「这条说有效、那条说无效」永远检不出来，而「都说无效」反而被当成矛盾。

    所以每对先分出长短：长的（带否定的那个）优先匹配，短的那个要排除
    「其实是长词的一部分」的情况。
    """
    for left, right in ANTONYMS:
        longer, shorter = (right, left) if left in right else (left, right)
        # 两条都在说同一个长词，说明观点一致，不构成矛盾
        if longer in a and longer in b:
            continue
        if longer in a and shorter in b and longer not in b:
            return f"「{longer}」对「{shorter}」"
        if longer in b and shorter in a and longer not in a:
            return f"「{longer}」对「{shorter}」"
    return None


def _brief(m: Memory) -> dict:
    return {
        "id": m.id,
        "agent_code": m.agent_code,
        "content": m.content,
        "scope": m.scope,
        "kind": m.kind,
        "importance": float(m.importance or 0.5),
        "created_at": m.created_at.isoformat() if m.created_at else None,
    }


def is_noise(m: Memory) -> str | None:
    """一次性产出 / 空壳记忆。返回原因，不是噪声则返回 None。"""
    text = (m.content or "").strip()
    # 6 字是下限：「我不喜欢喝咖啡」只有 7 个字，却是一条完全有效的事实，
    # 门槛设到 8 会把这类短事实误判成噪声，连带让矛盾检测也漏掉它。
    if len(text) < 6:
        return "内容过短，不足以作为事实"
    head = text[:24]
    for marker in mem.EPISODIC_MARKERS:
        if marker in head:
            return f"一次性产出（{marker}），过期即废"
    # 「今日财务建议」「今日健康建议」这类，中间夹了领域词，枚举永远补不全
    episodic = re.search(r"今日.{0,4}(建议|复盘|路径|清单|提醒)", head)
    if episodic:
        return f"一次性产出（{episodic.group(0)}），过期即废"
    if text.startswith(("#", "|", ">")):
        return "报告结构，不是结论"
    if re.match(r"^\d+[.、)]\s*", text):
        return "报告条目，不是结论"
    if text.count("\n") >= 3:
        return "多段文本，不是结论"
    return None


def is_snapshot(text: str) -> str | None:
    """进度快照：同一件事在不同时间点的数字快照。返回原因，不是快照则 None。"""
    raw = (text or "").strip()
    hits = [rx.pattern for rx in SNAPSHOT_SIGNS if rx.search(raw)]
    if len(hits) < 2:
        return None
    return "进度快照，只留最新一条即可"


def snapshot_key(text: str) -> str:
    """把数字抹掉，得到「模板指纹」：同一个目标的历次快照会落到同一个 key。"""
    return PUNCT.sub("", re.sub(r"\d+(?:\.\d+)?", "#", (text or "").strip())).lower()


def _active(db: Session) -> list[Memory]:
    return list(
        db.scalars(
            select(Memory)
            .where(Memory.status == mem.ACTIVE)
            .order_by(Memory.id.desc())
            .limit(500)
        ).all()
    )


def scan(db: Session) -> dict:
    """全量体检，返回报告。

    重复用并查集聚成「组」而不是两两配对：三条一模一样的内容如果按配对算，
    会报出 3 组，用户会以为有三处问题，其实只有一处。
    """
    items = _active(db)
    n = len(items)

    noise: list[dict] = []
    clean: list[Memory] = []
    for m in items:
        reason = is_noise(m)
        if reason:
            noise.append({**_brief(m), "reason": reason})
        else:
            clean.append(m)

    # ---- 快照：先摘出去，否则它们会被当成「重复」要求合并 ----
    # 同一个目标的历次进度快照，抹掉数字后模板一模一样，按 snapshot_key 分组，
    # 组内留最新一条（created_at 最大，没有就比 id），其余进 drops。
    snap_buckets: dict[str, list[Memory]] = {}
    rest: list[Memory] = []
    for m in clean:
        if is_snapshot(m.content):
            snap_buckets.setdefault(snapshot_key(m.content), []).append(m)
        else:
            rest.append(m)

    snapshots: list[dict] = []
    for members in snap_buckets.values():
        if len(members) < 2:
            continue
        # 按时间排，最新的留下；没有 created_at 的退回用 id（自增，等价于先后）
        members.sort(key=lambda m: (m.created_at.isoformat() if m.created_at else "", m.id))
        keep, drops = members[-1], members[:-1]
        snapshots.append(
            {
                "keep": _brief(keep),
                "drops": [_brief(d) for d in drops],
                "size": len(members),
                "reason": "同一件事的历次进度快照，留最新一条",
            }
        )
    clean = rest

    # ---- 相似度矩阵只算一次，后面聚类和找矛盾都用它 ----
    sims: dict[tuple[int, int], float] = {}
    conts: dict[tuple[int, int], float] = {}
    parent: dict[int, int] = {m.id: m.id for m in clean}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    for i, a in enumerate(clean):
        for b in clean[i + 1 :]:
            key = (min(a.id, b.id), max(a.id, b.id))
            sim = similarity(a.content, b.content)
            cont = containment(a.content, b.content)
            # 聚类用包含度，不用 Jaccard —— 这是这块最早的取舍，但代码一度写成了 sim，
            # 导致「同一句话换两个词」（Jaccard 0.5 左右、包含度 0.7 左右）一条都聚不上，
            # 十种措辞的说法就散在库里既不算重复也不算矛盾。README 里写的也是包含度。
            if cont >= DUP_THRESHOLD:
                sims[key] = sim
                union(a.id, b.id)
                continue
            if cont >= TOPIC_THRESHOLD:
                sims[key] = sim
                conts[key] = cont

    clusters: dict[int, list[Memory]] = {}
    for m in clean:
        clusters.setdefault(find(m.id), []).append(m)

    by_id = {m.id: m for m in clean}
    duplicates: list[dict] = []
    for members in clusters.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda m: (-float(m.importance or 0.5), m.id))
        keep, drops = members[0], members[1:]
        duplicates.append(
            {
                "keep": _brief(keep),
                "drops": [_brief(d) for d in drops],
                "size": len(members),
                "similarity": round(
                    max(sims.get((min(keep.id, d.id), max(keep.id, d.id)), 0.0) for d in drops), 4
                ),
            }
        )

    # ---- 矛盾：只在「不属于同一组重复」的记忆之间找，否则会把同义重复报成矛盾 ----
    conflicts: list[dict] = []
    for key, cont in conts.items():
        ida, idb = key
        if find(ida) == find(idb):
            continue
        a, b = by_id.get(ida), by_id.get(idb)
        if a is None or b is None:
            continue

        antonym = _antonym_hit(a.content, b.content)
        neg_split = _has_negation(a.content) != _has_negation(b.content)
        shared = lcs(a.content, b.content)
        long_enough = max(len(a.content or ""), len(b.content or "")) <= NEGATION_MAX_LEN

        if antonym and cont >= ANTONYM_THRESHOLD:
            level, reason = "high", f"说法相反（{antonym}）"
        elif neg_split and long_enough and len(shared) >= 3 and cont >= NEGATION_THRESHOLD:
            level, reason = "low", f"一条带否定、一条没有（都围绕「{shared}」）"
        else:
            continue

        conflicts.append(
            {
                "a": _brief(a),
                "b": _brief(b),
                "reason": reason,
                "level": level,
                "similarity": round(cont, 4),
            }
        )

    # ---- 打分：四类问题各设上限，避免一个问题把分数压到 0 就看不出改善 ----
    noise_penalty = min(50.0, (len(noise) / n if n else 0.0) * 100)
    dup_penalty = min(25.0, len(duplicates) * 2.5)
    conflict_penalty = min(25.0, len(conflicts) * 6)
    # 快照比重复轻：内容不冲突，只是占名额，且留最新一条就解决了
    snap_penalty = min(15.0, len(snapshots) * 2.5)
    score = int(
        max(0, min(100, round(100 - noise_penalty - dup_penalty - conflict_penalty - snap_penalty)))
    )

    archived = db.scalar(
        select(func.count(Memory.id)).where(Memory.status == mem.ARCHIVED)
    ) or 0

    parts = []
    if noise:
        parts.append(f"{len(noise)} 条噪声")
    if snapshots:
        parts.append(f"{len(snapshots)} 组进度快照")
    if duplicates:
        parts.append(f"{len(duplicates)} 组重复")
    if conflicts:
        parts.append(f"{len(conflicts)} 组矛盾")

    return {
        "total": n,
        "active": n,
        "archived": int(archived),
        "health_score": score,
        "noise": noise,
        "snapshots": snapshots,
        "duplicates": duplicates,
        "conflicts": conflicts,
        "summary": (" · ".join(parts) if parts else "记忆库很干净，没有发现需要处理的问题"),
    }


def resolve(
    db: Session,
    action: str,
    keep_id: int | None = None,
    drop_ids: list[int] | None = None,
    merged: str = "",
) -> dict:
    """裁决一组记忆。

    - keep：保留 keep_id，软删其余
    - merge：全部软删，写入一条合并后的新记忆（默认取较长的正文）
    - delete：保留 keep_id，硬删其余
    - archive_noise：软删 drop_ids（噪声清理，不需要保留项）
    """
    drops = [db.get(Memory, i) for i in (drop_ids or [])]
    drops = [d for d in drops if d is not None]
    keep = db.get(Memory, keep_id) if keep_id else None

    if action == "archive_noise":
        if not drops:
            raise ValueError("要清理的记忆不存在")
        return {"action": action, "archived": mem.archive(db, [d.id for d in drops]), "created": None}

    # 合并允许只给一条（等于「以这条为准重写」），所以先处理 merge
    if action == "merge":
        if keep is None:
            raise ValueError("合并需要指明以哪条为主")
        text = (merged or "").strip()
        if not text:
            longest = max([keep, *drops], key=lambda m: len(m.content or ""))
            text = longest.content
        # 合并后原条目全部退场，否则「保留的那条」和新合并出来的内容会重复
        archived = mem.archive(db, [m.id for m in [keep, *drops]])
        weights = [float(keep.importance or 0.5)] + [float(d.importance or 0.5) for d in drops]
        # 这里必须直接插入，不能走 mem.remember：
        # remember 按内容去重，而合并结果往往和某条原条目一字不差，
        # 会被它捞出来「复活」，刚归档的原条目又回到活跃列表里。
        item = Memory(
            agent_code=keep.agent_code,
            kind=keep.kind,
            content=text[:500],
            importance=max(weights),
            scope=keep.scope,
            status=mem.ACTIVE,
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        return {"action": action, "archived": archived, "created": _brief(item)}

    if not drops:
        raise ValueError("没有要处理的记忆")

    if action in ("keep", "delete"):
        if keep is None:
            raise ValueError("需要指明保留哪一条")
        targets = [d for d in drops if d.id != keep.id]
        if not targets:
            raise ValueError("保留项和丢弃项不能是同一条")
        if action == "keep":
            return {
                "action": action,
                "archived": mem.archive(db, [d.id for d in targets]),
                "created": None,
            }
        for d in targets:
            db.delete(d)
        db.commit()
        return {"action": action, "archived": 0, "created": None}

    raise ValueError("action 只能是 keep / merge / delete / archive_noise")


def archive_all_noise(db: Session) -> int:
    """一键清掉所有噪声记忆。"""
    ids = [m.id for m in _active(db) if is_noise(m)]
    return mem.archive(db, ids)


def archive_old_snapshots(db: Session) -> int:
    """一键归档历次进度快照里的旧版本，每组只留最新一条。"""
    buckets: dict[str, list[Memory]] = {}
    for m in _active(db):
        if is_noise(m) is None and is_snapshot(m.content):
            buckets.setdefault(snapshot_key(m.content), []).append(m)

    stale: list[int] = []
    for members in buckets.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda m: (m.created_at.isoformat() if m.created_at else "", m.id))
        stale.extend(m.id for m in members[:-1])
    return mem.archive(db, stale)
