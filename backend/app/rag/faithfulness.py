"""回答忠实度：回答里的每句话，到底有没有被引用证据支撑。

`eval.py` 评的是「找得准不准」，这里评的是「答得实不实」。两件事必须分开：
检索 100% 命中的情况下，模型照样能编出一段没有根据的话，而且编得越顺越像真的。
RAG 系统最常见的失败不是「找不到」，是「找不到还硬答」——检索为空它也能写满一屏。

## 为什么不用 LLM 判

用模型评模型是最省事的做法，也是最不靠谱的做法：同一段回答问两次可能给两个分，
而且它天然偏向「读起来通顺的」。这里全部用确定性信号，好处是**可复现**——
同一段回答永远得同一个分，能进回归测试。

代价是判不出「意思对但用词全换了」的改写。所以定位要说清楚：
这是**下界**。分数低基本是真有问题，分数高不代表一定没问题。

## 三个判定信号

1. **加权关键词覆盖**：断言里的实词有多少出现在证据里。
2. **数字 / 日期精确匹配**：这是最硬的幻觉信号。「准确率 92.3%」而证据里只有 89.1%，
   覆盖再高也是错的——数字错一个字符，结论就反了。
3. **否定方向一致**：断言说「不需要加索引」，证据说「必须加索引」，
   词全对上了但意思相反。这类错误比编数字更隐蔽。
"""
from __future__ import annotations

import re

from .bm25 import tokenize

# 支撑度门槛。低于这个值判为「没有依据」。
# 取值依据：断言里没有数字时分数 = 0.85*覆盖 + 0.15*方向，
# 0.45 大致对应「覆盖率达到三成」——只对上一两个虚词不算有据。
SUPPORT_MIN = 0.45

# 这些句子不含可核验的事实，评它们只会制造假警报。
# 「建议你先把连接池调大」是对的，但证据里永远不会有这句话——
# 它是模型基于证据给出的行动建议，不是对事实的陈述。
ADVICE_PREFIXES = (
    "建议", "可以试", "不妨", "推荐", "最好", "下一步", "接下来", "如果你",
    "以下", "综上", "总之", "总结", "希望", "记住", "加油", "注意",
)

SENT_SPLIT = re.compile(r"[。！？!?；;\n]+")
CITE_RE = re.compile(r"\[(\d{1,2})\]")
MD_NOISE = re.compile(r"[#*`>|_~]+")
LIST_PREFIX = re.compile(r"^\s*(?:[-*•·]+|\d+[.、)])\s*")
NEGATIONS = "不没无未别勿非莫"

# 日期格式差异不算编造。证据里写「2026-11-01」，回答里写「11-01」，
# 说的是同一天，只是省略了年份——这种不该判成幻觉，否则全是假警报。
# 注意不能把 `2/5` 这类分数当日期，所以分隔符只认 `-` `年` `月` `日`。
DATE_RE = re.compile(
    r"\d{1,4}\s*[-年]\s*\d{1,2}\s*[-月]\s*\d{1,2}\s*日?"
    r"|\d{1,4}\s*[-年]\s*\d{1,2}\s*月"
    r"|\d{1,2}\s*[-月]\s*\d{1,2}\s*日"
    # 只有月日的简写（11-05）。这条必须单独写：上面三条都要求三段或带「月/日」，
    # 所以「11-05」一条都匹配不上，会被当成两个孤立数字去硬核。
    r"|\d{1,4}\s*-\s*\d{1,2}(?!\d)"
)


def claims(answer: str) -> list[str]:
    """把回答切成「可以拿去核对」的断言。

    切分不追求语言学正确，只追求**不漏掉该核的句子**。
    宁可多留一句废话，也不能把一句编造漏过去。

    但标题必须排除。`**跨域报错的处理路径**` 去掉星号后是一句像样的话，
    实际只是个章节标题——它不陈述任何事实，却会稳定拿 0.26 分，
    把整体分数无谓地拉低。
    """
    out: list[str] = []
    for line in (answer or "").splitlines():
        if _is_heading(line):
            continue
        body = MD_NOISE.sub(" ", line)
        for raw in SENT_SPLIT.split(body):
            s = _clean(raw)
            if checkable(s):
                out.append(s)
    return out


def _is_heading(line: str) -> bool:
    s = line.strip()
    if not s:
        return True
    if s.startswith("#"):
        return True
    # 整行只有一段加粗：那是标题，不是断言
    if s.startswith("**") and s.endswith("**") and s.count("**") == 2:
        return True
    # 表格分隔行 |---|:--:|
    return set(s) <= set("-|: ")


def _clean(sentence: str) -> str:
    s = LIST_PREFIX.sub("", sentence)
    s = CITE_RE.sub("", s)
    return s.strip()


def checkable(sentence: str) -> bool:
    s = sentence.strip()
    if len(s) < 8:
        return False
    if s.endswith(("?", "？", "吗", "呢")):
        return False
    # 建议句开头直接放过。放在开头判而不是 contains：
    # 「这套方案建议加缓存」是在陈述文档里的结论，该核；
    # 「建议你加缓存」是在给行动建议，不该核。
    return not s.startswith(ADVICE_PREFIXES)


def _tokens(text: str) -> set[str]:
    return set(tokenize(text))


def _weight(tok: str) -> float:
    """长词更具体，权重更高。

    这里不用 IDF：证据集只有 2~6 条，算出来的 IDF 抖动极大
    （某词在 1/6 条里出现是 idf 2.0，在 2/6 条里掉到 1.2），
    用它加权等于给判定结果加噪声。重排那边的 IDF 是拿全语料算的，
    量级完全不同，不能复用同一套数。
    """
    if tok.isascii():
        return 2.0
    return 1.6 if len(tok) >= 3 else 1.0


def _numbers(tokens: set[str]) -> set[str]:
    return {t for t in tokens if t.replace(".", "").isdigit()}


def _num_check(claim: str, evidence: str) -> tuple[set[str], set[str]]:
    """返回 (断言里值得硬核的数字, 证据里找不到的那些)。

    比对前先把日期整段挖掉：日期是格式敏感的，`2026-11-01` 和 `11-05`
    指的是同一天，用 token 集合比会把它们判成对不上。挖掉之后剩下的
    「89.1%」「92.3」「3000」这类数字才是真正该硬核的东西。

    单位数直接放过。`P1`、`2/5`、`第 3 步` 都会切出单个数字，而证据片段
    只有 76 字，很容易「刚好没截到那个 5」——这种假警报多了，
    用户就不看这个分数了，等于整个指标失效。
    两位以上的数字和小数是真正的幻觉信号，那些必须核。
    """
    ct = _numbers(_tokens(DATE_RE.sub(" ", claim)))
    et = _numbers(_tokens(DATE_RE.sub(" ", evidence)))
    meaningful = {t for t in ct if len(t) >= 2 or "." in t}
    return meaningful, meaningful - et


def _negated(text: str) -> bool:
    return any(ch in text for ch in NEGATIONS)


def support(claim: str, evidence_text: str) -> dict:
    """单条断言对单份证据的支撑度。返回可直接展示的分项，便于解释为什么判不支撑。"""
    ct = _tokens(claim)
    if not ct:
        return {"cover": 0.0, "num_ok": True, "polar_ok": True, "score": 0.0, "reason": "断言里没有可比对的词"}

    et = _tokens(evidence_text)
    wsum = sum(_weight(t) for t in ct)
    cover = sum(_weight(t) for t in (ct & et)) / wsum if wsum else 0.0

    claim_nums, missing = _num_check(claim, evidence_text)
    num_ok = not missing

    # 只单向判：断言带否定、证据里却一处否定都没有 → 方向可疑。
    # 反过来不判，因为证据里出现「不」可能是在讲别的事，容易误伤。
    polar_ok = not (_negated(claim) and not _negated(evidence_text))
    polar_part = 1.0 if polar_ok else 0.0

    if claim_nums:
        score = 0.62 * cover + 0.28 * (1.0 if num_ok else 0.0) + 0.10 * polar_part
    else:
        # 断言里没有数字时，「数字匹配」这一维无从判断，不能白送分，
        # 否则一句「系统运行正常」也能拿到 0.28 的底分
        score = 0.85 * cover + 0.15 * polar_part

    reason = "覆盖充分"
    if not num_ok:
        # 数字对不上是最硬的幻觉信号，直接压到门槛以下，不管覆盖多高
        score = min(score, 0.35)
        reason = "数字在证据里找不到：" + "、".join(sorted(missing)[:3])
    elif not polar_ok:
        score = min(score, 0.30)
        reason = "否定方向与证据相反"
    elif cover < 0.35:
        reason = "关键词覆盖不足"

    return {
        "cover": round(cover, 4),
        "num_ok": num_ok,
        "polar_ok": polar_ok,
        "score": round(score, 4),
        "reason": reason,
    }


def check(answer: str, citations: list[dict], evidence: list[dict] | None = None) -> dict:
    """评一段回答。

    `citations` 是回答里真正引用到的那几条（对话证据格式：ref / title / snippet）。
    `evidence` 是**完整的检索结果**，可选。为什么要分开传：
    引用里带的是给用户看的 76 字片段，拿它当依据会把「片段之外的那句话」
    判成编造。完整证据里有全文，判定才准，但那份全文不该进响应和数据库。
    """
    refs = [int(c.get("ref") or 0) for c in citations if c.get("ref")]
    cited = set(refs)

    # 先用完整证据建底稿，再用引用补漏——引用的片段比没有强。
    # 正文优先取全文（doc 用 context，结构化记录用 text），最后才退回片段。
    bodies: dict[int, str] = {}
    for e in evidence or []:
        r = int(e.get("ref") or 0)
        if not r:
            continue
        body = e.get("context") or e.get("text") or e.get("snippet") or ""
        bodies[r] = f"{e.get('title', '')} {body}"
    for c in citations:
        r = int(c.get("ref") or 0)
        if not r or r in bodies:
            continue
        body = c.get("text") or c.get("context") or c.get("snippet") or ""
        bodies[r] = f"{c.get('title', '')} {body}"

    # 回答里出现了证据列表里没有的编号。extract_citations 会把它丢掉，
    # 但丢掉了不代表没发生——这里单独记一笔，用来发现「模型在编引用」。
    ghost = sorted({int(m.group(1)) for m in CITE_RE.finditer(answer or "")} - cited)

    items: list[dict] = []
    for sentence in claims(answer):
        best: dict | None = None
        for r, body in bodies.items():
            got = support(sentence, body)
            if best is None or got["score"] > best["score"]:
                best = {**got, "ref": r}
        if best is None:
            items.append(
                {
                    "text": sentence,
                    "supported": False,
                    "score": 0.0,
                    "ref": 0,
                    "cover": 0.0,
                    "num_ok": True,
                    "polar_ok": True,
                    "reason": "没有可核对的证据",
                }
            )
            continue
        items.append({**best, "text": sentence, "supported": best["score"] >= SUPPORT_MIN})

    total = len(items)
    ok = sum(1 for i in items if i["supported"])
    used = {i["ref"] for i in items if i["supported"] and i["ref"]}
    # 引用精度：引了却一条断言都没支撑住的编号，等于白引
    precision = round(len(used & cited) / len(cited), 4) if cited else 0.0

    return {
        "score": round(ok / total, 4) if total else 0.0,
        "claims": items,
        "total": total,
        "supported_count": ok,
        "unsupported": [i["text"] for i in items if not i["supported"]],
        "ghost_refs": ghost,
        "unused_refs": sorted(cited - used),
        "citation_precision": precision,
        "cited_count": len(cited),
        "no_citation": not cited,
        "verdict": _verdict(ok, total, bool(cited)),
    }


def _verdict(ok: int, total: int, has_citation: bool) -> str:
    if not total:
        return "无可核验断言"
    if not has_citation:
        # 有断言、没引用 = 无源之水。这种回答最危险，因为读起来最完整
        return "未引用任何依据，无法核对"
    rate = ok / total
    if rate >= 0.85:
        return "可靠"
    if rate >= 0.6:
        return "部分有据"
    return "疑有编造"


def summarize(rows: list[dict]) -> dict:
    """最近若干条回答的汇总。给前端一个「整体可信度」的读数。"""
    scores = [float(r.get("score") or 0) for r in rows if r.get("total")]
    if not scores:
        return {
            "count": len(rows),
            "avg_score": 0.0,
            "low_count": 0,
            "no_citation_count": 0,
            "ghost_total": 0,
            "buckets": {"good": 0, "fair": 0, "bad": 0},
            "note": "还没有可评的回答",
        }
    good = len([s for s in scores if s >= 0.85])
    fair = len([s for s in scores if 0.6 <= s < 0.85])
    return {
        "count": len(rows),
        "avg_score": round(sum(scores) / len(scores), 4),
        "low_count": len([s for s in scores if s < 0.6]),
        "no_citation_count": len([r for r in rows if r.get("no_citation")]),
        "ghost_total": sum(len(r.get("ghost_refs") or []) for r in rows),
        "buckets": {"good": good, "fair": fair, "bad": len(scores) - good - fair},
        "note": "分数是下界：低分基本确实有问题，高分不代表一定没问题",
    }
