import { useEffect, useRef, useState } from 'react'
import { formatDate, jsonRequest, request } from './api'
import { StatusPill } from './intake'
import { WebhookDeliveries } from './webhook'

const optionalFields = {
  contact_name: 'Contact name', email: 'Email address', company_name: 'Company name',
  company_domain: 'Company domain', budget: 'Budget',
}

function reviewDraft(extracted) {
  return {
    ...Object.fromEntries(Object.keys(optionalFields).map(key => [key, extracted[key] ?? ''])),
    intent: extracted.intent, urgency: extracted.urgency, summary: extracted.summary,
    confidence_score: String(extracted.confidence_score),
  }
}

function ReviewEditor({ lead, onChange }) {
  const initial = reviewDraft(lead.extracted)
  const [draft, setDraft] = useState(initial)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const dirty = Object.keys(initial).some(key => draft[key] !== initial[key])

  function field(key) {
    return { value: draft[key], onChange: event => setDraft(current => ({ ...current, [key]: event.target.value })) }
  }

  async function update(operation) {
    setBusy(operation)
    setError('')
    try {
      const editing = operation === 'save'
      const payload = editing ? {
        ...draft, confidence_score: Number(draft.confidence_score),
        ...Object.fromEntries(Object.keys(optionalFields).map(key => [key, draft[key].trim() || null])),
      } : { action: operation }
      const result = await request(`/api/leads/${lead.lead_id}/${editing ? 'extracted' : 'review'}`,
        jsonRequest(editing ? 'PATCH' : 'POST', payload))
      if (editing) setDraft(reviewDraft(result.extracted))
      onChange(result, editing ? 'Edits saved.' : operation === 'APPROVE' ? 'Lead approved.' : 'Lead rejected.')
    } catch (problem) {
      setError(problem.message)
    } finally {
      setBusy('')
    }
  }

  return (
    <section className="rounded-2xl border border-[var(--line)] bg-[var(--canvas)] p-4 sm:p-5" aria-labelledby="review-heading">
      <h3 id="review-heading">Review lead</h3>
      <form className="mt-4" onSubmit={event => { event.preventDefault(); update('save') }}>
        <fieldset disabled={Boolean(busy)} className="grid gap-3 sm:grid-cols-2">
          {Object.entries(optionalFields).map(([key, label]) => (
            <label key={key}>{label}
              <input className="field" type={key === 'email' ? 'email' : 'text'} maxLength={255} {...field(key)} />
            </label>
          ))}
          <label>Confidence score<input className="field" type="number" min="0" max="1" step="any" required {...field('confidence_score')} /></label>
          <div><label htmlFor="review-intent">Intent</label><select id="review-intent" className="field" {...field('intent')}>
            {['SALES', 'PARTNERSHIP', 'SUPPORT', 'SPAM', 'UNKNOWN'].map(value => <option key={value}>{value}</option>)}
          </select></div>
          <div><label htmlFor="review-urgency">Urgency</label><select id="review-urgency" className="field" {...field('urgency')}>
            {['HIGH', 'MEDIUM', 'LOW'].map(value => <option key={value}>{value}</option>)}
          </select></div>
          <div className="sm:col-span-2"><label htmlFor="review-summary">Summary</label>
            <textarea id="review-summary" className="field min-h-20 resize-y" required maxLength={2000} {...field('summary')} />
          </div>
        </fieldset>
        <div className="mt-4 flex flex-wrap items-center gap-2">
          <button className="button secondary" disabled={!dirty || Boolean(busy)}>{busy === 'save' ? 'Saving…' : 'Save edits'}</button>
          {dirty && <button type="button" className="text-button" disabled={Boolean(busy)} onClick={() => { setDraft(initial); setError('') }}>Discard edits</button>}
        </div>
      </form>
      <div className="mt-4 border-t border-[var(--line)] pt-4">
        {dirty && <p className="muted mb-2 text-sm">Save or discard edits before deciding.</p>}
        <div className="flex gap-2">
          <button className="button primary" disabled={dirty || Boolean(busy)} onClick={() => update('APPROVE')}>{busy === 'APPROVE' ? 'Approving…' : 'Approve'}</button>
          <button className="button danger" disabled={dirty || Boolean(busy)} onClick={() => update('REJECT')}>{busy === 'REJECT' ? 'Rejecting…' : 'Reject'}</button>
        </div>
      </div>
      {error && <p className="error mt-3" role="alert">{error}</p>}
    </section>
  )
}

const eventNames = {
  INTAKE_ACCEPTED: 'Lead received', DUPLICATE_RECEIVED: 'Duplicate received', PROCESSING_STARTED: 'Processing started',
  PROCESSING_DEFERRED: 'Processing deferred', EXTRACTION_SUCCEEDED: 'Extraction succeeded', EXTRACTION_FAILED: 'Extraction failed',
  ENRICHMENT_COMPLETED: 'Enrichment completed', ENRICHMENT_SKIPPED: 'Enrichment skipped', ROUTED: 'Routing decision',
  REVIEW_EDITED: 'Extraction edited', REVIEW_APPROVED: 'Review approved', REVIEW_REJECTED: 'Review rejected',
  WEBHOOK_QUEUED: 'Webhook queued', WEBHOOK_NOT_CONFIGURED: 'Webhook skipped: destination missing',
  WEBHOOK_ATTEMPT_STARTED: 'Webhook attempt started', WEBHOOK_DELIVERED: 'Webhook delivered',
  WEBHOOK_FAILED: 'Webhook failed', WEBHOOK_RETRY_QUEUED: 'Webhook retry queued',
}

function JsonBlock({ value }) {
  return <pre className="code-block">{JSON.stringify(value, null, 2)}</pre>
}

function Trace({ events }) {
  return (
    <section aria-labelledby="trace-heading">
      <h3 id="trace-heading">Audit trace</h3>
      {events.length === 0 && <p className="muted mt-2">No trace events yet.</p>}
      <ol className="mt-3 border-l border-[var(--line)] pl-4">
        {events.map(event => (
          <li className="trace-event pb-4" key={event.id}>
            <p className="font-semibold">{eventNames[event.event_type] || event.event_type}</p>
            <time className="muted text-sm" dateTime={event.created_at}>{formatDate(event.created_at)}</time>
            {event.details && <details className="mt-1"><summary>Event details</summary><JsonBlock value={event.details} /></details>}
          </li>
        ))}
      </ol>
    </section>
  )
}

function Enrichment({ value }) {
  return (
    <section aria-labelledby="enrichment-heading">
      <h3 id="enrichment-heading">Enrichment</h3>
      {!value ? <p className="muted mt-2">Enrichment is pending.</p> : <>
        <dl className="mt-3 grid grid-cols-2 gap-3 rounded-xl border border-[var(--line)] p-4">
          <div><dt>Email MX</dt><dd>{value.domain_valid ? 'Verified' : 'Unverified'}</dd></div>
          <div><dt>Free email provider</dt><dd>{value.is_free_email ? 'Detected' : 'None detected'}</dd></div>
          <div><dt>Website</dt><dd>{value.website_live ? 'Live' : 'Unverified'}{value.website_status_code ? ` · HTTP ${value.website_status_code}` : ''}</dd></div>
          <div><dt>Website title</dt><dd>{value.website_title || 'Unavailable'}</dd></div>
        </dl>
        {value.enrichment_errors.length > 0
          ? <ul className="mt-2 list-inside list-disc text-sm text-[#a72c42]" aria-label="Enrichment errors">{value.enrichment_errors.map((error, index) => <li key={index}>{error}</li>)}</ul>
          : <p className="muted mt-2 text-sm">No enrichment errors.</p>}
      </>}
    </section>
  )
}

export default function LeadDetail({ id, onClose, onChange }) {
  const dialog = useRef(null)
  const [lead, setLead] = useState(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [revision, setRevision] = useState(0)
  const delivering = lead?.webhook_deliveries.some(delivery => ['QUEUED', 'SENDING'].includes(delivery.status)) ?? false

  useEffect(() => { if (!dialog.current.open) dialog.current.showModal() }, [])
  useEffect(() => {
    const controller = new AbortController()
    setError('')
    request(`/api/leads/${id}`, { signal: controller.signal }).then(setLead).catch(problem => {
      if (!controller.signal.aborted) setError(problem.message)
    })
    return () => controller.abort()
  }, [id, revision])
  useEffect(() => {
    if (!delivering) return
    const controller = new AbortController()
    let timer
    async function poll() {
      try {
        const updated = await request(`/api/leads/${id}`, { signal: controller.signal })
        if (!controller.signal.aborted) {
          setLead(updated)
          setError('')
        }
      } catch (problem) {
        if (!controller.signal.aborted) setError(problem.message)
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(poll, 1300)
      }
    }
    timer = setTimeout(poll, 900)
    return () => { controller.abort(); clearTimeout(timer) }
  }, [id, delivering])

  return (
    <dialog className="lead-drawer" ref={dialog} aria-labelledby="detail-heading" onClose={onClose}>
      <header className="drawer-header">
        <div><h2 id="detail-heading">Lead details</h2>{lead && <div className="mt-2 flex flex-wrap items-center gap-2">
          <StatusPill status={lead.status} /><span className="muted text-sm capitalize">{lead.source} · {formatDate(lead.created_at)}</span>
        </div>}</div>
        <button className="button secondary" autoFocus onClick={() => dialog.current.close()}>Close</button>
      </header>
      <div className="space-y-6 p-5 sm:p-6">
        {error && <div><p role="alert" className="error">{error}</p><button className="text-button mt-2" onClick={() => setRevision(value => value + 1)}>Retry</button></div>}
        {!lead && !error && <p role="status" className="muted">Loading lead details…</p>}
        {lead && <>
          {notice && <p className="notice" role="status">{notice}</p>}
          <section aria-labelledby="routing-heading"><h3 id="routing-heading">Routing reason</h3>
            <p className="muted mt-2">{lead.routing_reason || 'Routing is pending.'}</p>
            {lead.review_reason && <p className="mt-2 font-semibold">{lead.review_reason}</p>}
          </section>
          {lead.status === 'NEEDS_REVIEW' && lead.extracted && <ReviewEditor lead={lead} onChange={(updated, message) => {
            setLead(updated); setNotice(message); onChange()
          }} />}
          <section aria-labelledby="raw-heading"><h3 id="raw-heading">Raw text</h3><pre className="code-block">{lead.raw_text}</pre></section>
          <details open><summary>Extracted JSON</summary>
            {lead.extracted ? <JsonBlock value={lead.extracted} /> : <p className="muted mt-2">Extraction is pending.</p>}
          </details>
          <Enrichment value={lead.enrichment} />
          <WebhookDeliveries lead={lead} onRetry={updated => {
            setLead(current => ({
              ...current, webhook_deliveries: current.webhook_deliveries.map(delivery =>
                delivery.delivery_id === updated.delivery_id ? updated : delivery),
            }))
            setRevision(value => value + 1)
          }} />
          <Trace events={lead.trace} />
        </>}
      </div>
    </dialog>
  )
}
