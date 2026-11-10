import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import type {
  DocChunk,
  DocumentBrief,
  EvalCase,
  EvalResult,
  FaithRecent,
  FaithReport,
  KnowledgeDoc,
  KnowledgeStats,
  RagTrace,
} from '../types'
import { Modal } from './ui'
import { useToast } from './Toast'

type Tab = 'docs' | 'debug' | 'eval' | 'faith'

const DOC_TYPES: [string, string][] = [
  ['note', '笔记'],
  ['spec', '规范'],
  ['journal', '长文'],
  ['reference', '资料'],
  ['other', '其它'],
]

// 重排的六个维度，顺序与后端 WEIGHTS 一致
const FEATURES: [string, string][] = [
  ['cover', '字面覆盖'],
  ['bm25', 'BM25'],
  ['vec', '向量'],
  ['consensus', '多路共识'],
  ['title', '标题命中'],
  ['len_fit', '长度'],
]

const STRATEGIES: [string, string][] = [
  ['structure', '按标题结构'],
  ['sentence', '按句子'],
  ['fixed', '定长窗口'],
]

export default function KnowledgePanel() {
  const toast = useToast()
  const [tab, setTab] = useState<Tab>('docs')
  const [stats, setStats] = useState<KnowledgeStats | null>(null)
  const [docs, setDocs] = useState<DocumentBrief[]>([])
  const [filter, setFilter] = useState('')
  const [selected, setSelected] = useState<KnowledgeDoc | null>(null)
  const [chunks, setChunks] = useState<DocChunk[]>([])
  const [importOpen, setImportOpen] = useState(false)
  const [loading, setLoading] = useState(true)

  const load = useCallback(async () => {
    try {
      const [s, d] = await Promise.all([api.knowledgeStats(), api.documents(filter)])
      setStats(s)
      setDocs(d)
    } catch (e: any) {
      toast(e.message || '加载知识库失败', 'err')
    } finally {
      setLoading(false)
    }
  }, [filter, toast])

  useEffect(() => {
    load()
  }, [load])

  const openDoc = async (id: number) => {
    try {
      const [doc, cs] = await Promise.all([api.document(id), api.documentChunks(id)])
      setSelected(doc)
      setChunks(cs)
      setTab('docs')
    } catch (e: any) {
      toast(e.message || '打开文档失败', 'err')
    }
  }

  const removeDoc = async (id: number) => {
    if (!window.confirm('删除这份文档？它的分块和向量会一起删掉。')) return
    try {
      await api.deleteDocument(id)
      if (selected?.id === id) {
        setSelected(null)
        setChunks([])
      }
      toast('已删除', 'ok')
      load()
    } catch (e: any) {
      toast(e.message || '删除失败', 'err')
    }
  }

  const reindexOne = async (id: number) => {
    try {
      const r = await api.reindex({ doc_id: id })
      toast(`已重建 ${r.chunks ?? 0} 块`, 'ok')
      load()
      if (selected?.id === id) openDoc(id)
    } catch (e: any) {
      toast(e.message || '重建失败', 'err')
    }
  }

  return (
    <div className="kn-wrap">
      <div className="kn-stats">
        <div className="kn-stat">
          <div className="kn-stat-label">文档</div>
          <div className="kn-stat-value">{stats?.documents ?? 0}</div>
        </div>
        <div className="kn-stat">
          <div className="kn-stat-label">分块</div>
          <div className="kn-stat-value">{stats?.chunks ?? 0}</div>
        </div>
        <div className="kn-stat">
          <div className="kn-stat-label">平均块长</div>
          <div className="kn-stat-value">
            {stats?.avg_chunk_chars ?? 0}
            <span className="kn-unit">字</span>
          </div>
        </div>
        <div className="kn-stat">
          <div className="kn-stat-label">总字符</div>
          <div className="kn-stat-value">{(stats?.chars ?? 0).toLocaleString()}</div>
        </div>
        <div className={`kn-embedder ${stats?.embedder?.provider === 'hash' ? 'local' : 'semantic'}`}>
          <div className="kn-embedder-head">
            <span className="kn-dot" />
            {stats?.embedder?.provider === 'hash' ? '本地哈希向量' : '语义向量'}
            <span className="kn-dim">{stats?.embedder?.dim ?? 0} 维</span>
          </div>
          <div className="kn-embedder-note">
            {stats?.embedder?.provider === 'hash'
              ? '只捕捉字面邻近，靠 BM25 + 同义词补语义'
              : `模型 ${stats?.embedder?.model ?? ''}`}
          </div>
        </div>
        {!!stats?.stale_chunks && (
          <div className="kn-stale">
            ⚠ {stats.stale_chunks} 块的向量与当前配置不一致
            <button
              className="btn btn-xs"
              onClick={async () => {
                await api.reindex({})
                toast('已全量重建', 'ok')
                load()
              }}
            >
              重建索引
            </button>
          </div>
        )}
      </div>

      <div className="kn-tabs">
        <button className={tab === 'docs' ? 'on' : ''} onClick={() => setTab('docs')}>
          文档与分块
        </button>
        <button className={tab === 'debug' ? 'on' : ''} onClick={() => setTab('debug')}>
          检索调试台
        </button>
        <button className={tab === 'eval' ? 'on' : ''} onClick={() => setTab('eval')}>
          效果评测
        </button>
        <button className={tab === 'faith' ? 'on' : ''} onClick={() => setTab('faith')}>
          回答忠实度
        </button>
      </div>

      {tab === 'docs' && (
        <div className="kn-split">
          <div className="kn-side">
            <div className="kn-side-head">
              <input
                className="kn-search"
                placeholder="搜标题或正文…"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
              />
              <button className="btn btn-primary btn-sm" onClick={() => setImportOpen(true)}>
                + 导入
              </button>
            </div>
            {loading && <div className="kn-empty">加载中…</div>}
            {!loading && docs.length === 0 && (
              <div className="kn-empty">
                知识库还是空的。
                <br />
                把技术笔记、读书摘录、项目复盘粘进来，Agent 回答时就能引用它们。
              </div>
            )}
            <div className="kn-doclist">
              {docs.map((d) => (
                <div
                  key={d.id}
                  className={`kn-doc ${selected?.id === d.id ? 'on' : ''}`}
                  onClick={() => openDoc(d.id)}
                >
                  <div className="kn-doc-title">{d.title}</div>
                  <div className="kn-doc-meta">
                    <span className="kn-tag">{DOC_TYPES.find((t) => t[0] === d.doc_type)?.[1] ?? d.doc_type}</span>
                    <span>{d.chunk_count} 块</span>
                    <span>{d.char_count} 字</span>
                  </div>
                </div>
              ))}
            </div>
          </div>

          <div className="kn-main">
            {!selected && (
              <div className="kn-empty tall">
                左边选一份文档，看它被切成了什么样。
                <br />
                分块是 RAG 里最容易被做坏的一步：块太大混主题，块太小答案被切断。
              </div>
            )}
            {selected && (
              <>
                <div className="kn-doc-head">
                  <div>
                    <div className="kn-doc-h1">{selected.title}</div>
                    <div className="kn-doc-sub">
                      {selected.char_count} 字 · {selected.chunk_count} 块 · {selected.tags || '无标签'}
                    </div>
                  </div>
                  <div className="kn-doc-acts">
                    <button className="btn btn-sm" onClick={() => reindexOne(selected.id)}>
                      重建分块
                    </button>
                    <button className="btn btn-sm btn-ghost" onClick={() => removeDoc(selected.id)}>
                      删除
                    </button>
                  </div>
                </div>
                <div className="kn-chunks">
                  {chunks.map((c) => {
                    // 标题路径常以文档标题开头（`# 文档标题` 本身就是第一节），
                    // 原样显示会变成「时间管理四象限 > 时间管理四象限 > 分类」
                    const sub = c.heading
                      .split(' > ')
                      .filter((s) => s && s !== selected.title)
                      .join(' > ')
                    return (
                      <div key={c.id} className="kn-chunk">
                        <div className="kn-chunk-head">
                          <span className="kn-chunk-idx">#{c.ordinal + 1}</span>
                          {sub && <span className="kn-chunk-heading">{sub}</span>}
                          <span className="kn-chunk-len">{c.text.length} 字</span>
                          <span className="kn-chunk-vec">
                            {c.vec_provider}:{c.vec_dim}
                          </span>
                        </div>
                        <div className="kn-chunk-text">{c.text}</div>
                        <div className="kn-chunk-pos">
                          原文 {c.char_start}–{c.char_end}
                        </div>
                      </div>
                    )
                  })}
                </div>
              </>
            )}
          </div>
        </div>
      )}

      {tab === 'debug' && <DebugPanel />}
      {tab === 'eval' && <EvalPanel docs={docs} />}
      {tab === 'faith' && <FaithPanel />}

      <ImportModal
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onDone={() => {
          setImportOpen(false)
          load()
        }}
      />
    </div>
  )
}

function ImportModal({ open, onClose, onDone }: { open: boolean; onClose: () => void; onDone: () => void }) {
  const toast = useToast()
  const [title, setTitle] = useState('')
  const [content, setContent] = useState('')
  const [docType, setDocType] = useState('note')
  const [tags, setTags] = useState('')
  const [size, setSize] = useState(420)
  const [overlap, setOverlap] = useState(80)
  const [strategy, setStrategy] = useState('structure')
  const [preview, setPreview] = useState<{ count: number; avg_chars: number; min_chars: number; max_chars: number } | null>(null)
  const [busy, setBusy] = useState(false)

  const doPreview = async () => {
    if (content.trim().length < 2) return
    try {
      const r = await api.previewChunks({ content, chunk_size: size, chunk_overlap: overlap, strategy })
      setPreview(r)
    } catch (e: any) {
      toast(e.message || '预览失败', 'err')
    }
  }

  const submit = async () => {
    if (content.trim().length < 2) {
      toast('正文太短', 'err')
      return
    }
    setBusy(true)
    try {
      await api.createDocument({
        title: title.trim(),
        content,
        doc_type: docType,
        tags,
        chunk_size: size,
        chunk_overlap: overlap,
        strategy,
      })
      toast('已导入', 'ok')
      setTitle('')
      setContent('')
      setPreview(null)
      onDone()
    } catch (e: any) {
      toast(e.message || '导入失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open={open} onClose={onClose} title="导入文档" wide>
      <div className="kn-form">
        <div className="kn-form-row">
          <label className="kn-field">
            <span>标题</span>
            <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="留空则取正文开头" />
          </label>
          <label className="kn-field narrow">
            <span>类型</span>
            <select value={docType} onChange={(e) => setDocType(e.target.value)}>
              {DOC_TYPES.map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </select>
          </label>
          <label className="kn-field narrow">
            <span>标签</span>
            <input value={tags} onChange={(e) => setTags(e.target.value)} placeholder="用逗号分隔" />
          </label>
        </div>

        <textarea
          className="kn-textarea"
          value={content}
          onChange={(e) => setContent(e.target.value)}
          placeholder="粘贴正文。支持 Markdown 标题（# / ##），分块会按标题结构切，标题也会进索引。"
        />

        <div className="kn-form-row">
          <label className="kn-field narrow">
            <span>块大小</span>
            <input
              type="number"
              value={size}
              min={80}
              max={2000}
              onChange={(e) => setSize(Number(e.target.value))}
            />
          </label>
          <label className="kn-field narrow">
            <span>重叠</span>
            <input
              type="number"
              value={overlap}
              min={0}
              max={1000}
              onChange={(e) => setOverlap(Number(e.target.value))}
            />
          </label>
          <label className="kn-field narrow">
            <span>切法</span>
            <select value={strategy} onChange={(e) => setStrategy(e.target.value)}>
              {STRATEGIES.map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </select>
          </label>
          <button className="btn btn-sm" onClick={doPreview}>
            预览分块
          </button>
        </div>

        {preview && (
          <div className="kn-preview">
            会切成 <b>{preview.count}</b> 块 · 平均 <b>{preview.avg_chars}</b> 字 · 最短{' '}
            <b>{preview.min_chars}</b> · 最长 <b>{preview.max_chars}</b>
            {preview.max_chars > size * 1.2 && (
              <span className="kn-warn">　最长块超过设定值，检查是否有一整段没有标点</span>
            )}
          </div>
        )}

        <div className="kn-form-acts">
          <button className="btn btn-ghost" onClick={onClose}>
            取消
          </button>
          <button className="btn btn-primary" onClick={submit} disabled={busy}>
            {busy ? <span className="spin" /> : '导入并建索引'}
          </button>
        </div>
      </div>
    </Modal>
  )
}

function DebugPanel() {
  const toast = useToast()
  const [q, setQ] = useState('')
  const [trace, setTrace] = useState<RagTrace | null>(null)
  const [busy, setBusy] = useState(false)
  const [llm, setLlm] = useState(false)

  const run = async () => {
    if (!q.trim()) return
    setBusy(true)
    try {
      setTrace(await api.ragSearch(q, 4, llm))
    } catch (e: any) {
      toast(e.message || '检索失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="kn-debug">
      <div className="kn-debug-bar">
        <input
          className="kn-search wide"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => e.key === 'Enter' && run()}
          placeholder="输入一个问题，看它到底是怎么被检索出来的…"
        />
        <label className="kn-check">
          <input type="checkbox" checked={llm} onChange={(e) => setLlm(e.target.checked)} />
          用 LLM 重排
        </label>
        <button className="btn btn-primary" onClick={run} disabled={busy}>
          {busy ? <span className="spin" /> : '检索'}
        </button>
      </div>

      {!trace && (
        <div className="kn-empty tall">
          这里会把检索拆开给你看：改写了哪几路、每路召回了什么、
          RRF 怎么融合、六个特征怎么重排。
          <br />
          调参时最怕「感觉变好了」，这里能直接看到变在哪。
        </div>
      )}

      {trace && (
        <div className="kn-trace">
          <section className="kn-sec">
            <div className="kn-sec-title">
              1. 查询改写 <span className="kn-sec-note">{trace.routes.length} 路</span>
            </div>
            <div className="kn-routes">
              {trace.routes.map((r) => (
                <div key={r.route} className="kn-route">
                  <span className={`kn-route-tag r-${r.route.replace(/\d+$/, '')}`}>{r.route}</span>
                  <span className="kn-route-w">×{r.weight}</span>
                  <span className="kn-route-text">{r.text}</span>
                </div>
              ))}
            </div>
          </section>

          <section className="kn-sec">
            <div className="kn-sec-title">
              2. 多路召回 <span className="kn-sec-note">{trace.stats.candidates ?? 0} 个候选</span>
            </div>
            <div className="kn-recall">
              {trace.recall.map((r) => (
                <div key={r.route} className="kn-recall-row">
                  <span className="kn-recall-name">{r.route}</span>
                  <div className="kn-recall-hits">
                    <span className="kn-hit-label">BM25</span>
                    {r.bm25.slice(0, 3).map((h) => (
                      <span key={`b${h.chunk_id}`} className="kn-hit">
                        #{h.chunk_id} <b>{h.score.toFixed(2)}</b>
                      </span>
                    ))}
                    {r.bm25.length === 0 && <span className="kn-hit none">无</span>}
                  </div>
                  <div className="kn-recall-hits">
                    <span className="kn-hit-label vec">向量</span>
                    {r.vec.slice(0, 3).map((h) => (
                      <span key={`v${h.chunk_id}`} className="kn-hit">
                        #{h.chunk_id} <b>{h.score.toFixed(2)}</b>
                      </span>
                    ))}
                    {r.vec.length === 0 && <span className="kn-hit none">无</span>}
                  </div>
                </div>
              ))}
            </div>
          </section>

          <section className="kn-sec">
            <div className="kn-sec-title">
              3. RRF 融合 <span className="kn-sec-note">只比排名，不比原始分</span>
            </div>
            <div className="kn-fused">
              {trace.fused.map((f, i) => (
                <div key={f.chunk_id} className="kn-fused-row">
                  <span className="kn-rank">{i + 1}</span>
                  <span className="kn-fused-doc">doc {f.document_id}</span>
                  <span className="kn-fused-score">{f.rrf.toFixed(4)}</span>
                  <span className="kn-fused-routes">
                    {Object.entries(f.routes)
                      .map(([k, v]) => `${k}#${v}`)
                      .join(' · ')}
                  </span>
                </div>
              ))}
            </div>
          </section>

          <section className="kn-sec">
            <div className="kn-sec-title">
              4. 重排 <span className="kn-sec-note">{trace.engine === 'llm' ? 'LLM 重排' : '特征级重排'}</span>
            </div>
            <div className="kn-reranked">
              {trace.reranked.slice(0, 6).map((c) => (
                <div key={c.chunk_id} className="kn-rerank-card">
                  <div className="kn-rerank-head">
                    <span className="kn-rank">{c.final_rank}</span>
                    <span className="kn-rerank-title">
                      {c.title}
                      {c.heading && <span className="kn-rerank-heading"> · {c.heading}</span>}
                    </span>
                    <span className="kn-rerank-score">{c.rerank_score.toFixed(3)}</span>
                  </div>
                  <div className="kn-feats">
                    {FEATURES.map(([k, label]) => (
                      <div key={k} className="kn-feat">
                        <span className="kn-feat-label">{label}</span>
                        <div className="kn-feat-bar">
                          <div style={{ width: `${Math.min(100, (c.features[k] ?? 0) * 100)}%` }} />
                        </div>
                        <span className="kn-feat-val">{(c.features[k] ?? 0).toFixed(2)}</span>
                      </div>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          </section>

          <section className="kn-sec">
            <div className="kn-sec-title">
              5. 最终证据{' '}
              <span className="kn-sec-note">
                {trace.final.length} 条进提示词
                {(trace.stats.filtered ?? 0) > 0 && `，滤掉 ${trace.stats.filtered} 条纯向量噪声`}
              </span>
            </div>
            {trace.final.length === 0 && <div className="kn-empty">没有命中任何块——模型会被告知「没有相关记录」。</div>}
            {trace.final.map((f) => (
              <div key={`${f.id}-${f.chunk_id}`} className="kn-final">
                <span className="kn-final-ref">[{f.ref}]</span>
                <div>
                  <div className="kn-final-title">{f.title}</div>
                  <div className="kn-final-snip">{f.snippet}</div>
                </div>
                <span className="kn-final-score">{f.score.toFixed(3)}</span>
              </div>
            ))}
          </section>
        </div>
      )}
    </div>
  )
}

function faithClass(score: number): string {
  return score >= 0.85 ? 'good' : score >= 0.6 ? 'fair' : 'bad'
}

function ClaimList({ report }: { report: FaithReport }) {
  if (!report.claims.length) {
    return <div className="kn-faith-empty">这段回答里没有可核验的断言（只有建议和标题）。</div>
  }
  return (
    <div className="kn-claims">
      {report.claims.map((c, i) => (
        <div key={i} className={`kn-claim ${c.supported ? 'ok' : 'bad'}`}>
          <div className="kn-claim-head">
            <span className="kn-claim-flag">{c.supported ? '✓' : '✗'}</span>
            <span className="kn-claim-score">{c.score.toFixed(2)}</span>
            {c.ref > 0 && <span className="kn-claim-ref">[{c.ref}]</span>}
            <span className="kn-claim-reason">{c.reason}</span>
          </div>
          <div className="kn-claim-text">{c.text}</div>
          <div className="kn-claim-bars">
            <span>覆盖 {(c.cover * 100).toFixed(0)}%</span>
            <span className={c.num_ok ? '' : 'warn'}>数字 {c.num_ok ? '对得上' : '对不上'}</span>
            <span className={c.polar_ok ? '' : 'warn'}>方向 {c.polar_ok ? '一致' : '相反'}</span>
          </div>
        </div>
      ))}
    </div>
  )
}

function FaithPanel() {
  const toast = useToast()
  const [recent, setRecent] = useState<FaithRecent | null>(null)
  const [openId, setOpenId] = useState<number | null>(null)
  const [detail, setDetail] = useState<FaithReport | null>(null)
  // 手贴核验：没有对话历史时也能演示，也方便拿一段可疑回答来验
  const [answer, setAnswer] = useState('')
  const [evidence, setEvidence] = useState('')
  const [manual, setManual] = useState<FaithReport | null>(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      setRecent(await api.faithRecent(20))
    } catch (e: any) {
      toast(e.message || '加载忠实度失败', 'err')
    }
  }, [toast])

  useEffect(() => {
    load()
  }, [load])

  const toggle = async (id: number) => {
    if (openId === id) {
      setOpenId(null)
      setDetail(null)
      return
    }
    try {
      const d = await api.faithDetail(id)
      setDetail(d.faith)
      setOpenId(id)
    } catch (e: any) {
      toast(e.message || '读取明细失败', 'err')
    }
  }

  const check = async () => {
    if (!answer.trim()) {
      toast('先贴一段回答', 'err')
      return
    }
    if (!evidence.trim()) {
      toast('再贴一段它声称引用的原文', 'err')
      return
    }
    setBusy(true)
    try {
      setManual(
        await api.checkFaith(answer.trim(), [
          { ref: 1, title: '手贴原文', snippet: evidence.trim() },
        ]),
      )
    } catch (e: any) {
      toast(e.message || '核验失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  const s = recent?.summary ?? {}
  const buckets = s.buckets ?? { good: 0, fair: 0, bad: 0 }

  return (
    <div className="kn-faith">
      <div className="kn-eval-intro">
        检索评测回答的是「找得准不准」，这里回答的是「答得实不实」。
        两件事必须分开看：<b>检索全中的情况下，模型照样能编</b>，而且编得越顺越像真的。
        判定用三个确定性信号——关键词覆盖、数字精确匹配、否定方向，
        不用 LLM 评 LLM，所以同一段回答永远得同一个分。
      </div>

      <div className="kn-metrics">
        <div className="kn-metric">
          <div className="kn-metric-label">平均忠实度</div>
          <div className={`kn-metric-value ${faithClass(s.avg_score ?? 0)}`}>
            {((s.avg_score ?? 0) * 100).toFixed(1)}%
          </div>
          <div className="kn-metric-base">最近 {s.count ?? 0} 条回答</div>
        </div>
        <div className="kn-metric">
          <div className="kn-metric-label">分档</div>
          <div className="kn-metric-value small">
            {buckets.good} / {buckets.fair} / {buckets.bad}
          </div>
          <div className="kn-metric-base">可靠 / 部分有据 / 疑有编造</div>
        </div>
        <div className="kn-metric">
          <div className="kn-metric-label">低分回答</div>
          <div className={`kn-metric-value ${(s.low_count ?? 0) > 0 ? 'bad' : ''}`}>
            {s.low_count ?? 0}
          </div>
          <div className="kn-metric-base">低于 60% 的条数</div>
        </div>
        <div className="kn-metric">
          <div className="kn-metric-label">幽灵引用</div>
          <div className={`kn-metric-value ${(s.ghost_total ?? 0) > 0 ? 'bad' : ''}`}>
            {s.ghost_total ?? 0}
          </div>
          <div className="kn-metric-base">回答里标了、证据里没有的编号</div>
        </div>
      </div>

      <div className="kn-faith-manual">
        <div className="kn-faith-manual-head">
          <b>手贴核验</b>
          <span className="small muted">
            贴一段回答和它声称引用的原文，逐句看有没有依据。数字对不上会被直接压到门槛以下。
          </span>
        </div>
        <div className="kn-faith-grid">
          <label className="kn-field">
            <span>回答</span>
            <textarea
              className="kn-faith-area"
              value={answer}
              placeholder="例如：跨域报错是因为没配 CORS 白名单，训练集准确率 92.3% [1]。"
              onChange={(e) => setAnswer(e.target.value)}
            />
          </label>
          <label className="kn-field">
            <span>原文</span>
            <textarea
              className="kn-faith-area"
              value={evidence}
              placeholder="例如：跨域报错是因为后端没配 CORS 白名单，实测准确率 89.1%。"
              onChange={(e) => setEvidence(e.target.value)}
            />
          </label>
        </div>
        <div className="flex items-center gap-8 mt-8">
          <button className="btn btn-primary btn-sm" onClick={check} disabled={busy}>
            {busy ? <span className="spin" /> : '核验'}
          </button>
          {manual && (
            <>
              <span className={`kn-faith-score ${faithClass(manual.score)}`}>
                {(manual.score * 100).toFixed(0)}%
              </span>
              <span className="small muted">
                {manual.verdict} · {manual.supported_count}/{manual.total} 句有依据
                {manual.ghost_refs.length > 0 && ` · 幽灵引用 ${manual.ghost_refs.join(',')}`}
              </span>
            </>
          )}
        </div>
        {manual && <ClaimList report={manual} />}
      </div>

      <div className="kn-faith-recent">
        <div className="kn-side-head" style={{ padding: '0 0 10px' }}>
          <b style={{ fontSize: 13 }}>最近回答</b>
          <button className="btn btn-ghost btn-xs" onClick={load}>
            刷新
          </button>
        </div>
        {!recent?.items.length && (
          <div className="kn-empty">
            还没有带评分的回答。去 Agent 团队问一句需要查资料的话，回来就能看到逐句判定。
          </div>
        )}
        {recent?.items.map((it) => (
          <div key={it.id} className="kn-faith-row">
            <button className="kn-faith-line" onClick={() => toggle(it.id)}>
              <span className={`kn-faith-score ${faithClass(it.score ?? 0)}`}>
                {it.score == null ? '—' : `${(it.score * 100).toFixed(0)}%`}
              </span>
              <span className="kn-faith-verdict">{it.verdict || '未评'}</span>
              <span className="kn-faith-snip">{it.snippet}</span>
              <span className="kn-faith-agent">{it.agent_code}</span>
              <span className="kn-faith-arrow">{openId === it.id ? '▴' : '▾'}</span>
            </button>
            {openId === it.id && (
              <div className="kn-faith-detail">
                {detail ? (
                  <ClaimList report={detail} />
                ) : (
                  <div className="small muted">这条回答没有留下明细（评分功能上线前产生的）。</div>
                )}
              </div>
            )}
            {openId !== it.id && it.unsupported.length > 0 && (
              <div className="kn-faith-warn">
                没找到依据：{it.unsupported.map((u) => `「${u.slice(0, 24)}…」`).join(' ')}
              </div>
            )}
          </div>
        ))}
        {s.note && <div className="kn-faith-note">{s.note}</div>}
      </div>
    </div>
  )
}

function EvalPanel({ docs }: { docs: DocumentBrief[] }) {
  const toast = useToast()
  const [cases, setCases] = useState<EvalCase[]>([])
  const [result, setResult] = useState<EvalResult | null>(null)
  const [query, setQuery] = useState('')
  const [expect, setExpect] = useState<number[]>([])
  const [busy, setBusy] = useState(false)
  const [k, setK] = useState(3)

  const load = useCallback(async () => {
    try {
      setCases(await api.evalCases())
    } catch (e: any) {
      toast(e.message || '加载评测集失败', 'err')
    }
  }, [toast])

  useEffect(() => {
    load()
  }, [load])

  const add = async () => {
    if (!query.trim() || expect.length === 0) {
      toast('要填问题并选一份期望文档', 'err')
      return
    }
    try {
      await api.createEvalCase({ query: query.trim(), expect_ids: expect })
      setQuery('')
      setExpect([])
      load()
    } catch (e: any) {
      toast(e.message || '添加失败', 'err')
    }
  }

  const run = async () => {
    setBusy(true)
    try {
      setResult(await api.runEval(k))
    } catch (e: any) {
      toast(e.message || '评测失败', 'err')
    } finally {
      setBusy(false)
    }
  }

  const titleOf = (id: number) => docs.find((d) => d.id === id)?.title ?? `doc ${id}`

  return (
    <div className="kn-eval">
      <div className="kn-eval-intro">
        调分块、改权重、加重排，每次都觉得「好像更准了」。固定一组「问题 → 该命中文档」，
        每次改动跑一遍，指标掉了就是掉了。右边同时给出<b>朴素 BM25 的基线</b>——
        没有基线，单独的 recall 数字说明不了任何事。
      </div>

      <div className="kn-eval-add">
        <input
          className="kn-search wide"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="加一条评测用例：一个真实的问题…"
        />
        <select
          className="kn-multi"
          multiple
          value={expect.map(String)}
          onChange={(e) => setExpect(Array.from(e.target.selectedOptions).map((o) => Number(o.value)))}
        >
          {docs.map((d) => (
            <option key={d.id} value={d.id}>
              {d.title}
            </option>
          ))}
        </select>
        <button className="btn btn-sm" onClick={add}>
          添加
        </button>
      </div>

      <div className="kn-eval-cases">
        {cases.length === 0 && <div className="kn-empty">还没有用例。至少加 5 条，指标才有意义。</div>}
        {cases.map((c) => (
          <div key={c.id} className="kn-case">
            <span className="kn-case-q">{c.query}</span>
            <span className="kn-case-exp">→ {c.expect_ids.map(titleOf).join(' / ')}</span>
            <button
              className="btn btn-xs btn-ghost"
              onClick={async () => {
                await api.deleteEvalCase(c.id)
                load()
              }}
            >
              ✕
            </button>
          </div>
        ))}
      </div>

      <div className="kn-eval-bar">
        <label className="kn-field narrow">
          <span>top-k</span>
          <input type="number" value={k} min={1} max={10} onChange={(e) => setK(Number(e.target.value))} />
        </label>
        <button className="btn btn-primary" onClick={run} disabled={busy || cases.length === 0}>
          {busy ? <span className="spin" /> : `跑评测（${cases.length} 条）`}
        </button>
      </div>

      {result && result.full && (
        <>
          <div className="kn-metrics">
            {(['recall', 'mrr', 'ndcg', 'hit'] as const).map((key) => {
              const full = (result.full[key] ?? 0) * 100
              const base = (result.baseline?.[key] ?? 0) * 100
              const delta = result.delta?.[key] ?? 0
              return (
                <div key={key} className="kn-metric">
                  <div className="kn-metric-label">{key.toUpperCase()}@{result.full.k ?? k}</div>
                  <div className="kn-metric-value">{full.toFixed(1)}%</div>
                  <div className="kn-metric-base">
                    基线 {base.toFixed(1)}%
                    <span className={delta > 0 ? 'up' : delta < 0 ? 'down' : ''}>
                      {delta > 0 ? ` +${(delta * 100).toFixed(1)}` : delta < 0 ? ` ${(delta * 100).toFixed(1)}` : ' ±0'}
                    </span>
                  </div>
                </div>
              )
            })}
          </div>

          <div className="kn-eval-detail">
            {result.details.map((d, i) => (
              <div key={i} className={`kn-ed ${d.hit ? 'ok' : 'miss'}`}>
                <span className="kn-ed-flag">{d.hit ? '✓' : '✗'}</span>
                <span className="kn-ed-q">{d.query}</span>
                <span className="kn-ed-got">
                  命中{' '}
                  {Array.from(new Set(d.got.slice(0, k)))
                    .map((g) => titleOf(g).slice(0, 8))
                    .join(' / ') || '无'}
                </span>
                <span className="kn-ed-score">MRR {d.mrr.toFixed(2)}</span>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  )
}
