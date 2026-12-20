import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from 'react'
import cytoscape, { type Core } from 'cytoscape'
import type { AskResult, EvidenceRecord, EvaluationSummary, GraphResponse, SourceRef } from './types'

const examples = [
  'Why can’t we build SO-179 on 18 Dec?',
  'Is the toughened glass for SO-179 in stock?',
  'Which supplier has the most variable lead time?',
  'What blocks the most value in the January draft plan?',
]

function Icon({ name }: { name: 'search' | 'arrow' | 'close' | 'expand' | 'nodes' | 'file' | 'spark' }) {
  const paths: Record<typeof name, string> = {
    search: 'M21 21l-4.35-4.35M19 10.5a8.5 8.5 0 1 1-17 0 8.5 8.5 0 0 1 17 0Z',
    arrow: 'M5 12h14m-6-6 6 6-6 6',
    close: 'M18 6 6 18M6 6l12 12',
    expand: 'M8 3H5a2 2 0 0 0-2 2v3m13-5h3a2 2 0 0 1 2 2v3M3 16v3a2 2 0 0 0 2 2h3m13-5v3a2 2 0 0 1-2 2h-3',
    nodes: 'M12 3.5 20.5 8v8L12 20.5 3.5 16V8L12 3.5ZM12 12l8.5-4M12 12v8.5M12 12 3.5 8',
    file: 'M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Zm0 0v6h6M8 13h8M8 17h8',
    spark: 'm12 3 1.9 5.8L20 11l-6.1 2.2L12 19l-1.9-5.8L4 11l6.1-2.2L12 3Z',
  }
  return <svg className="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[name]} /></svg>
}

function citationSegments(answer: string, sources: SourceRef[], open: (source: SourceRef) => void): ReactNode[] {
  const pattern = /\[([^\]]+)\]/g
  const parts: ReactNode[] = []
  let start = 0
  for (const match of answer.matchAll(pattern)) {
    const index = match.index ?? 0
    if (index > start) parts.push(answer.slice(start, index))
    const label = match[1]
    const source = sources.find((item) => label.includes(item.file) && label.includes(item.locator))
    parts.push(source ? <button className="citation" key={`${index}-${source.source_record_id}`} onClick={() => open(source)}>{match[0]}</button> : match[0])
    start = index + match[0].length
  }
  if (start < answer.length) parts.push(answer.slice(start))
  return parts
}

export default function App() {
  const [health, setHealth] = useState<'checking' | 'ready' | 'error'>('checking')
  const [healthMessage, setHealthMessage] = useState('Connecting to local knowledge store')
  const [question, setQuestion] = useState('')
  const [pending, setPending] = useState(false)
  const [answer, setAnswer] = useState<AskResult | null>(null)
  const [error, setError] = useState('')
  const [graph, setGraph] = useState<GraphResponse | null>(null)
  const [pathSources, setPathSources] = useState<SourceRef[]>([])
  const [graphError, setGraphError] = useState('')
  const [graphSearch, setGraphSearch] = useState('')
  const [entityFilter, setEntityFilter] = useState('all')
  const [selectedNode, setSelectedNode] = useState<Record<string, unknown> | null>(null)
  const [nodeEvidence, setNodeEvidence] = useState<SourceRef[]>([])
  const [nodeEvidenceBusy, setNodeEvidenceBusy] = useState(false)
  const [selectedSource, setSelectedSource] = useState<EvidenceRecord | null>(null)
  const [evidenceBusy, setEvidenceBusy] = useState(false)
  const [evidenceError, setEvidenceError] = useState('')
  const [evaluation, setEvaluation] = useState<EvaluationSummary | null>(null)
  const cyRef = useRef<Core | null>(null)
  const graphHost = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    fetch('/api/health').then(async (response) => {
      const data = await response.json()
      if (!response.ok || !data.ok) throw new Error(data.message || 'Local API is not ready.')
      setHealth('ready')
      setHealthMessage(`${data.counts.entities.toLocaleString()} entities · ${data.counts.claims.toLocaleString()} claims`)
    }).catch((reason: unknown) => {
      setHealth('error')
      setHealthMessage(reason instanceof Error ? reason.message : 'Could not reach the local API.')
    })
  }, [])

  useEffect(() => {
    fetch('/api/evaluation').then(async (response) => {
      const data = await response.json() as EvaluationSummary
      if (response.ok) setEvaluation(data)
    }).catch(() => setEvaluation(null))
  }, [])

  const openEvidence = useCallback(async (source: SourceRef) => {
    setEvidenceBusy(true)
    setEvidenceError('')
    setSelectedSource(null)
    try {
      const response = await fetch(`/api/evidence/${source.source_record_id}`)
      const data = await response.json()
      if (!response.ok) throw new Error(data.error || 'Could not load this source record.')
      setSelectedSource(data.record as EvidenceRecord)
    } catch (reason) {
      setEvidenceError(reason instanceof Error ? reason.message : 'Could not load this source record.')
    } finally {
      setEvidenceBusy(false)
    }
  }, [])

  const submit = async (event?: FormEvent) => {
    event?.preventDefault()
    const value = question.trim()
    if (!value || pending) return
    setPending(true)
    setError('')
    setGraphError('')
    setAnswer(null)
    setGraph(null)
    setPathSources([])
    setSelectedNode(null)
    setNodeEvidence([])
    setSelectedSource(null)
    try {
      const response = await fetch('/api/ask', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ question: value }) })
      const data = await response.json()
      if (!response.ok || !data.result) throw new Error(data.error || 'The answer service did not return a result.')
      const result = data.result as AskResult
      setAnswer(result)
      const graphToolOrder = ['production_blockers', 'january_plan_exposure', 'lookup_po', 'supplier_delivery_stats', 'person_open_pos', 'order_material_path']
      const focusedCall = graphToolOrder.map((name) => result.tool_calls.find((call) => call.name === name && call.source_record_ids?.length)).find(Boolean)
      const ids = focusedCall?.source_record_ids?.length
        ? [...new Set(focusedCall.source_record_ids)].slice(0, 32)
        : [...new Set(result.sources.map((source) => source.source_record_id).filter((id) => Number.isInteger(id)))].slice(0, 24)
      setPathSources(ids.map((id) => result.sources.find((source) => source.source_record_id === id)).filter((source): source is SourceRef => Boolean(source)))
      if (ids.length) {
        try {
          const graphResponse = await fetch('/api/graph/neighborhood', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ source_record_ids: ids }) })
          const graphData = await graphResponse.json()
          if (!graphResponse.ok) throw new Error(graphData.error || 'Could not load the cited graph neighborhood.')
          setGraph(graphData as GraphResponse)
        } catch (reason) {
          setGraphError(reason instanceof Error ? reason.message : 'Could not load the cited graph neighborhood.')
          setGraph({ elements: { nodes: [], edges: [] }, source_count: 0, claim_count: 0, truncated: false })
        }
      } else setGraph({ elements: { nodes: [], edges: [] }, source_count: 0, claim_count: 0, truncated: false })
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'The request could not be completed.')
    } finally {
      setPending(false)
    }
  }

  const elements = graph?.elements
  useEffect(() => {
    if (!graphHost.current || !elements) return
    cyRef.current?.destroy()
    const cy = cytoscape({
      container: graphHost.current,
      elements: [...elements.nodes, ...elements.edges] as cytoscape.ElementDefinition[],
      minZoom: 0.18,
      maxZoom: 2.7,
      wheelSensitivity: 0.18,
      layout: { name: 'cose', animate: true, animationDuration: 520, fit: true, padding: 42, nodeRepulsion: 7200, idealEdgeLength: 92, edgeElasticity: 90, gravity: 0.22, numIter: 650, randomize: false },
      style: [
        { selector: 'node', style: { 'background-color': '#738c83', 'border-color': '#9bafa3', 'border-width': '1px', label: 'data(label)', color: '#e8ece8', 'font-size': '10px', 'font-family': 'Inter, ui-sans-serif, system-ui', 'text-wrap': 'wrap', 'text-max-width': '112px', 'text-valign': 'bottom', 'text-margin-y': 9, width: '27px', height: '27px', 'overlay-opacity': 0 } },
        { selector: 'node[entity_type = "PurchaseOrder"]', style: { 'background-color': '#c19761', 'border-color': '#d9b583', width: '34px', height: '34px' } },
        { selector: 'node[entity_type = "SalesOrder"]', style: { 'background-color': '#83a9b5', 'border-color': '#acc5cb', width: '36px', height: '36px' } },
        { selector: 'node[entity_type = "Vendor"]', style: { 'background-color': '#9c9a78', 'border-color': '#c3c0a1', width: '31px', height: '31px' } },
        { selector: 'node[entity_type = "Person"]', style: { 'background-color': '#b07d72', 'border-color': '#d09a8e', width: '28px', height: '28px' } },
        { selector: 'node[entity_type = "Product"]', style: { 'background-color': '#7a9b83', 'border-color': '#a2b8a8', width: '30px', height: '30px' } },
        { selector: 'node[kind = "fact"]', style: { shape: 'round-rectangle', 'background-color': '#242a27', 'border-color': '#59665e', width: 'label', height: '23px', padding: '7px', 'font-size': '9px', 'text-valign': 'center', 'text-margin-y': 0, color: '#c8d0ca' } },
        { selector: 'edge', style: { width: '1px', 'line-color': '#4a5650', 'target-arrow-color': '#69766e', 'target-arrow-shape': 'triangle', 'curve-style': 'bezier', label: 'data(label)', color: '#89958c', 'font-size': '8px', 'text-rotation': 'autorotate', 'text-background-color': '#111513', 'text-background-opacity': 0.9, 'text-background-padding': '2px', 'arrow-scale': 0.75, 'overlay-opacity': 0 } },
        { selector: 'edge[conflict_group_id]', style: { 'line-color': '#d07b5d', 'target-arrow-color': '#d07b5d', width: '1.7px', color: '#dfa189' } },
        { selector: '.dimmed', style: { opacity: 0.12 } },
        { selector: '.filtered', style: { display: 'none' } },
        { selector: '.focus', style: { 'border-width': 2.3, 'border-color': '#e3c18c', 'z-index': 10 } },
      ],
    })
    cy.on('tap', 'node', (event) => {
      const node = event.target.data() as Record<string, unknown>
      setSelectedNode(node)
      setNodeEvidence([])
      setNodeEvidenceBusy(true)
      fetch(`/api/graph/node/${encodeURIComponent(String(node.id))}`).then(async (response) => {
        const data = await response.json()
        if (response.ok) setNodeEvidence(data.evidence as SourceRef[])
      }).catch(() => setNodeEvidence([])).finally(() => setNodeEvidenceBusy(false))
    })
    cy.on('tap', 'edge', (event) => {
      const refs = event.target.data('evidence') as { source_record_id: number; file: string; locator: string }[]
      if (refs?.[0]) void openEvidence(refs[0] as SourceRef)
    })
    cy.on('tap', (event) => { if (event.target === cy) setSelectedNode(null) })
    cyRef.current = cy
    return () => { cy.destroy(); cyRef.current = null }
  }, [elements, openEvidence])

  useEffect(() => {
    const cy = cyRef.current
    if (!cy) return
    cy.elements().removeClass('dimmed filtered focus')
    const query = graphSearch.trim().toLowerCase()
    if (query) {
      const matched = cy.nodes().filter((node) => `${node.data('label')} ${node.data('canonical_key')} ${node.data('entity_type')} ${node.data('predicate')}`.toLowerCase().includes(query))
      if (matched.length) {
        cy.elements().addClass('dimmed')
        matched.removeClass('dimmed').addClass('focus')
        matched.connectedEdges().removeClass('dimmed')
        matched.neighborhood().removeClass('dimmed')
      } else cy.elements().addClass('dimmed')
    }
    if (entityFilter !== 'all') {
      cy.nodes().filter((node) => node.data('kind') === 'entity' && node.data('entity_type') !== entityFilter).addClass('filtered')
      cy.edges().filter((edge) => edge.source().hasClass('filtered') || edge.target().hasClass('filtered')).addClass('filtered')
    }
  }, [entityFilter, graphSearch, graph])

  const entityTypes = useMemo(() => [...new Set((graph?.elements.nodes ?? []).map((node) => node.data.entity_type).filter((value): value is string => typeof value === 'string'))].sort(), [graph])
  const sourceList = nodeEvidence.length ? nodeEvidence : pathSources.length ? pathSources : answer?.sources ?? []
  const formatSourceName = (source: SourceRef) => source.file.replace(/^.*\//, '')

  return (
    <div className="app-shell">
      <header className="topbar">
        <a className="brand" href="#top" aria-label="Destila home"><span className="brand-mark">D</span><span className="brand-word">DESTILA<span className="brand-divider">/</span>GRAPH</span></a>
        <div className="topbar-context"><span className="eyebrow">FACTORY INTELLIGENCE</span><span className="context-divider" /><span>Assessment snapshot · 15 Dec 2026</span></div>
        <div className={`system-state ${health}`} title={healthMessage}><span className="state-dot" />{health === 'ready' ? 'LOCAL DATA READY' : health === 'checking' ? 'CONNECTING' : 'API OFFLINE'}</div>
      </header>

      <main className="workspace" id="top">
        <section className="query-column panel">
          <div className="section-heading"><div><div className="eyebrow">01 / ASK</div><h1>Follow the signal.</h1></div><Icon name="spark" /></div>
          <p className="intro-copy">Ask about an order, part or supplier. Every answer stays tied to its source.</p>
          <form onSubmit={(event) => void submit(event)} className="ask-form">
            <label className="field-label" htmlFor="question">YOUR QUESTION</label>
            <textarea id="question" value={question} onChange={(event) => setQuestion(event.target.value)} placeholder="Why is SO-179 at risk?" rows={4} maxLength={2000} disabled={pending} />
            <div className="form-foot"><span>{question.length}/2,000</span><button className="ask-button" type="submit" disabled={pending || !question.trim() || health !== 'ready'}>{pending ? <span className="spinner" /> : <Icon name="arrow" />}{pending ? 'Tracing' : 'Ask graph'}</button></div>
          </form>
          {error && <div className="error-box" role="alert"><span className="error-mark">!</span><div><strong>Couldn’t complete that query</strong><p>{error}</p></div></div>}
          {health === 'error' && <div className="connection-note"><span className="state-dot offline" />{healthMessage}<code>python api.py</code></div>}
          {!answer && !pending && !error && <div className="examples"><div className="field-label">START WITH A QUESTION</div>{examples.map((example, index) => <button className="example-row" key={example} onClick={() => setQuestion(example)}><span className="example-index">0{index + 1}</span><span>{example}</span><span className="example-arrow">↗</span></button>)}</div>}

          {pending && <div className="thinking-state"><span className="pulse-line" /><span>Following sourced relationships</span></div>}
          {answer && <section className="answer-block" aria-live="polite">
            <div className="answer-heading"><div className="eyebrow">ANSWER / SOURCED</div><span className="answer-check">●</span></div>
            <div className="answer-copy">{citationSegments(answer.answer, answer.sources, (source) => void openEvidence(source))}</div>
            <div className="answer-metrics"><span><b>{answer.api_requests}</b> API requests</span><span><b>{answer.tool_calls.length}</b> tool calls</span><span><b>{answer.tokens.toLocaleString()}</b> tokens</span><span><b>{answer.seconds.toFixed(1)}s</b> elapsed</span></div>
            {answer.tool_calls.length > 0 && <div className="tool-trace"><div className="field-label">PYTHON TRACE</div>{answer.tool_calls.map((call, index) => <div className="trace-row" key={`${call.name}-${index}`}><span className="trace-dot" /><span className="trace-name">{call.name}</span><span className="trace-time">{call.seconds.toFixed(2)}s</span></div>)}</div>}
          </section>}
        </section>

        <section className="graph-column panel">
          <div className="graph-heading"><div><div className="eyebrow">02 / NEIGHBOURHOOD</div><h2>Evidence path</h2></div><div className="graph-counts">{graph ? <><span>{graph.elements.nodes.length} nodes</span><i /> <span>{graph.elements.edges.length} claims</span></> : <span>Waiting for a query</span>}</div></div>
          <div className="graph-tools"><label className="graph-search"><Icon name="search" /><input value={graphSearch} onChange={(event) => setGraphSearch(event.target.value)} placeholder="Find a node in this path" aria-label="Find a node in this graph" disabled={!graph?.elements.nodes.length} /></label><label className="filter-select"><span>TYPE</span><select value={entityFilter} onChange={(event) => setEntityFilter(event.target.value)} disabled={!entityTypes.length}><option value="all">All entities</option>{entityTypes.map((type) => <option key={type} value={type}>{type}</option>)}</select></label><button className="icon-button fit-button" title="Fit graph to view" onClick={() => cyRef.current?.fit(undefined, 40)} disabled={!graph?.elements.nodes.length}><Icon name="expand" /></button></div>
          <div className="graph-stage">
            {graph && graph.elements.nodes.length > 0 ? <div className="cy-wrap" ref={graphHost} aria-label="Interactive evidence graph" /> : <div className="graph-empty">{pending ? <><span className="graph-loader" /><span>Building the cited neighbourhood</span></> : graphError ? <><Icon name="nodes" /><strong>Graph path unavailable</strong><span>{graphError}</span></> : graph ? <><Icon name="nodes" /><strong>No graph claims found</strong><span>The answer has evidence, but those records do not currently map to graph claims.</span></> : <><div className="empty-orbit"><span /><span /><span /><span /></div><strong>The graph begins with a question.</strong><span>Only cited relationships will appear here.</span></>}</div>}
            {graph?.truncated && <div className="truncation-note">Showing {graph.claim_count} of {graph.total_matching_claims} sourced claims</div>}
          </div>
          <div className="graph-legend"><span><i className="legend-dot order" />Orders</span><span><i className="legend-dot vendor" />Suppliers</span><span><i className="legend-dot person" />People</span><span><i className="legend-dot product" />Products</span><span><i className="legend-line conflict" />Conflicting evidence</span><span className="legend-help">Select a node for details · select an edge for its source</span></div>
        </section>

        <aside className="evidence-column panel">
          <div className="evidence-heading"><div><div className="eyebrow">03 / PROVENANCE</div><h2>{selectedSource ? 'Source record' : 'Evidence'}</h2></div>{selectedSource && <button className="icon-button" aria-label="Close evidence detail" onClick={() => { setSelectedSource(null); setEvidenceError('') }}><Icon name="close" /></button>}</div>
          {selectedNode && <div className="focus-card"><div className="field-label">SELECTED NODE</div><strong>{String(selectedNode.label ?? selectedNode.canonical_key ?? 'Fact')}</strong><span>{String(selectedNode.entity_type ?? selectedNode.predicate ?? selectedNode.kind)}</span>{selectedNode.value !== undefined && <p>{String(selectedNode.value)}</p>}{nodeEvidenceBusy && <small>Loading linked evidence…</small>}{!nodeEvidenceBusy && nodeEvidence.length > 0 && <small>{nodeEvidence.length} linked source records loaded below</small>}{!nodeEvidenceBusy && nodeEvidence.length === 0 && <small>No linked source records found</small>}</div>}
          {selectedSource ? <div className="source-detail">
            <div className="source-path"><Icon name="file" /><div><strong>{selectedSource.relative_path}</strong><span>{selectedSource.locator}</span></div></div>
            <div className="source-meta"><span>{selectedSource.source_kind.replaceAll('_',' ')}</span>{selectedSource.observed_at && <span>Observed {selectedSource.observed_at}</span>}{selectedSource.speaker_or_author && <span>{selectedSource.speaker_or_author}</span>}</div>
            {selectedSource.raw_text && <pre className="source-body">{selectedSource.raw_text}</pre>}
            {selectedSource.raw_json !== null && selectedSource.raw_json !== undefined && typeof selectedSource.raw_json === 'object' && <div className="source-table">{Object.entries(selectedSource.raw_json as Record<string, unknown>).map(([key,value]) => <div className="source-field" key={key}><span>{key}</span><strong>{String(value ?? '—')}</strong></div>)}</div>}
            {selectedSource.document_chunks.map((chunk,index) => <div className="document-passage" key={`${chunk.page_start}-${index}`}><div className="passage-heading">{chunk.heading || 'Document passage'}{chunk.page_start && <span>PAGE {chunk.page_start}{chunk.page_end && chunk.page_end !== chunk.page_start ? `–${chunk.page_end}` : ''}</span>}</div><p>{chunk.text}</p></div>)}
            {selectedSource.claims.length > 0 && <div className="claim-list"><div className="field-label">CLAIMS FROM THIS RECORD</div>{selectedSource.claims.map((claim) => <div className="claim-chip" key={claim.claim_id}><span>{claim.predicate}</span>{claim.literal_value && <strong>{claim.literal_value}</strong>}<small>{claim.claim_origin.replaceAll('_',' ')} · {claim.evidence_role}</small>{claim.conflict_group_id && <em>Conflict preserved</em>}</div>)}</div>}
          </div> : <>
            {evidenceBusy && <div className="evidence-message"><span className="spinner dark" />Loading exact source record</div>}
            {evidenceError && <div className="inline-error">{evidenceError}</div>}
            {!answer && !evidenceBusy && <div className="evidence-empty"><Icon name="file" /><strong>No evidence selected</strong><span>Run a question, then open a citation to inspect its original row or passage.</span></div>}
            {answer && !evidenceBusy && <div className="source-list">
              <div className="source-list-head"><span>{nodeEvidence.length ? `${nodeEvidence.length} node evidence records` : `${sourceList.length} path evidence records`}</span><span>SELECT TO INSPECT</span></div>
              {(nodeEvidence.length ? nodeEvidence : sourceList).length ? (nodeEvidence.length ? nodeEvidence : sourceList).map((source) => <button className="source-row" key={`${source.source_record_id}-${source.locator}`} onClick={() => void openEvidence(source)}>
                <span className="source-row-icon"><Icon name="file" /></span><span className="source-row-main"><strong>{formatSourceName(source)}</strong><small>{source.locator}</small></span><span className="source-row-id">#{source.source_record_id}</span>
              </button>) : <div className="evidence-empty"><strong>No source records returned</strong><span>This answer did not include citations.</span></div>}
            </div>}
          </>}
          <div className="evidence-footer"><span className={`state-dot ${health === 'ready' ? '' : 'offline'}`} />SQLite source of truth</div>
        </aside>
      </main>
      <section className="evaluation-section panel" id="evaluation" aria-labelledby="evaluation-title">
        <div className="evaluation-head">
          <div><div className="eyebrow">04 / EVALUATION</div><h2 id="evaluation-title">Evidence retrieval, measured</h2>
            <p>Reproducible deterministic checks and source recall from the saved evaluation files.</p></div>
          <span className="eval-link">35 fixed cases · local data</span>
        </div>
        {!evaluation?.available ? <div className="eval-empty">{evaluation?.message || 'Loading saved evaluation results…'}</div> : <>
          <div className="evaluation-summary">
            <div className="eval-stat"><span className="field-label">DETERMINISTIC QUESTION SET</span><strong>{evaluation.deterministic?.passed ?? 0}<small> / {evaluation.deterministic?.total ?? 0}</small></strong><span>Python tool checks passed</span></div>
            <div className="eval-stat"><span className="field-label">PYTHON TEST SUITE</span><strong>{evaluation.python_tests ? String(evaluation.python_tests.passed) + '/' + evaluation.python_tests.total : 'Not recorded'}</strong><span>{evaluation.python_tests ? (evaluation.python_tests.failures + evaluation.python_tests.errors) + ' failures · ' + evaluation.python_tests.skipped + ' skipped' : 'Run pytest with the documented report command'}</span></div>
            <div className="eval-stat"><span className="field-label">LLM ANSWER ACCURACY</span><strong>Not scored</strong><span>Retrieval recall does not measure answer correctness.</span></div>
          </div>
          <div className="eval-build-status"><span className={evaluation.frontend_build_present ? 'state-dot' : 'state-dot offline'} />Frontend production bundle {evaluation.frontend_build_present ? 'is present' : 'is missing'} · npm run build</div>
          <div className="recall-comparison">
            <div className="recall-title"><div><span className="field-label">SOURCE RETRIEVAL RECALL</span><strong>Gold source files found</strong></div><span>Top 5 lexical records for plain-text baseline · {evaluation.retrieval_recall?.source_cases ?? 0} source-backed cases</span></div>
            <div className="recall-row"><span>Graph tools</span><div className="recall-track"><i style={{ width: ((evaluation.retrieval_recall?.graph ?? 0) * 100) + '%' }} /></div><strong>{((evaluation.retrieval_recall?.graph ?? 0) * 100).toFixed(1)}%</strong></div>
            <div className="recall-row baseline"><span>Plain-text search</span><div className="recall-track"><i style={{ width: ((evaluation.retrieval_recall?.plain_text ?? 0) * 100) + '%' }} /></div><strong>{((evaluation.retrieval_recall?.plain_text ?? 0) * 100).toFixed(1)}%</strong></div>
            <p className="recall-note">This is evidence-file recall, not LLM answer accuracy. These results come from the deterministic Python tools and a bag-of-terms baseline; model outputs are not included in this score.</p>
          </div>
          <details className="evaluation-cases">
            <summary>Inspect all {evaluation.deterministic?.total ?? 0} deterministic questions <span>{evaluation.deterministic?.failed ?? 0} failures</span></summary>
            <div className="eval-case-list">{evaluation.deterministic?.cases.map((item) => <div className="eval-case" key={item.id}>
              <span className={'eval-verdict ' + item.verdict}>{item.verdict === 'correct' ? 'PASS' : item.verdict.toUpperCase()}</span><span className="eval-case-id">{item.id}</span><span className="eval-case-question">{item.question}</span><span className="eval-case-recall">{item.gold_source_recall ? (item.gold_source_recall * 100).toFixed(0) + '% recall' : 'no gold source'}</span>
            </div>)}</div>
          </details>
          <div className="eval-runner"><span>Paired LLM runner · one case by default · same configured model, two calls, capped</span><code>python evals/compare_retrieval_llm.py --case KG-01 --max-api-requests 2</code></div>
        </>}
      </section>
      <footer className="statusbar"><span>DESTILA SUPPLY CHAIN / LOCAL EXPLORER</span><span>{healthMessage}</span></footer>
    </div>
  )
}
