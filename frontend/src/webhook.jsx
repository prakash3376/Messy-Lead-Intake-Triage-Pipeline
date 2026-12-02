import { useEffect, useState } from 'react'
import { formatDate, jsonRequest, request } from './api'
import { StatusPill } from './intake'

export function WebhookSettings() {
  const [setting, setSetting] = useState(null)
  const [url, setUrl] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    setError('')
    request('/api/settings/webhook', { signal: controller.signal }).then(result => {
      if (!controller.signal.aborted) setSetting(result)
    }).catch(problem => {
      if (!controller.signal.aborted) setError(problem.message)
    })
    return () => controller.abort()
  }, [revision])

  async function save(destination) {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const result = await request('/api/settings/webhook', jsonRequest('PATCH', { destination }))
      setSetting(result)
      setUrl('')
      setNotice(result.configured ? 'Destination saved.' : 'Destination cleared.')
    } catch (problem) {
      setError(problem.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="panel p-5 sm:p-6" aria-labelledby="webhook-settings-heading" id="webhook-settings">
      <h2 id="webhook-settings-heading">Webhook destination</h2>
      <p className="muted mt-1.5 text-sm">Applies to newly qualified or approved leads.</p>
      {setting ? (
        <p className="mt-3 break-all text-sm font-semibold">{setting.configured ? `Configured for ${setting.hostname}` : 'No destination configured.'}</p>
      ) : !error && <p role="status" className="muted mt-3 text-sm">Loading destination…</p>}
      {error && <div className="mt-3"><p className="error" role="alert">{error}</p>
        {!setting && <button className="text-button mt-2" onClick={() => setRevision(value => value + 1)}>Retry loading destination</button>}
      </div>}
      {setting && <form className="mt-4" onSubmit={event => { event.preventDefault(); save(url.trim()) }}>
        <label htmlFor="webhook-url">HTTPS destination URL</label>
        <input id="webhook-url" className="field" type="password" autoComplete="off" maxLength={2048}
          value={url} onChange={event => setUrl(event.target.value)} placeholder={setting.configured ? 'Enter a replacement URL' : 'https://…'} disabled={busy} />
        <div className="mt-3 flex flex-wrap gap-2">
          <button className="button secondary" disabled={busy || !url.trim()}>{busy ? 'Saving…' : 'Save destination'}</button>
          {setting.configured && <button className="button danger" type="button" disabled={busy} onClick={() => save(null)}>Clear</button>}
        </div>
      </form>}
      {notice && <p className="notice mt-3" role="status">{notice}</p>}
    </section>
  )
}

export function WebhookDeliveries({ lead, onRetry }) {
  const [retrying, setRetrying] = useState('')
  const [error, setError] = useState('')

  async function retry(delivery) {
    setRetrying(delivery.delivery_id)
    setError('')
    try {
      const result = await request(`/api/leads/${lead.lead_id}/webhook/${delivery.delivery_id}/retry`,
        jsonRequest('POST', { attempt_count: delivery.attempt_count }))
      onRetry(result)
    } catch (problem) {
      setError(problem.message)
    } finally {
      setRetrying('')
    }
  }

  return (
    <section aria-labelledby="webhook-heading">
      <h3 id="webhook-heading">Webhook deliveries</h3>
      {lead.webhook_deliveries.length === 0 && <p className="muted mt-2">No webhook delivery for this lead.</p>}
      {lead.webhook_deliveries.map(delivery => (
        <div key={delivery.delivery_id} className="mt-3 rounded-xl border border-[var(--line)] p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="break-all font-semibold">{delivery.hostname || 'No destination configured'}</span>
            <StatusPill status={delivery.status} />
          </div>
          <dl className="mt-3 grid grid-cols-2 gap-3 text-sm">
            <div><dt>Attempts</dt><dd>{delivery.attempt_count}</dd></div>
            <div><dt>HTTP status</dt><dd>{delivery.http_status ?? 'Unavailable'}</dd></div>
            <div><dt>Created</dt><dd><time dateTime={delivery.created_at}>{formatDate(delivery.created_at)}</time></dd></div>
            {delivery.last_attempt_at && <div><dt>Last attempt</dt><dd><time dateTime={delivery.last_attempt_at}>{formatDate(delivery.last_attempt_at)}</time></dd></div>}
            {delivery.last_attempt_at && delivery.finished_at && <div><dt>Finished</dt><dd><time dateTime={delivery.finished_at}>{formatDate(delivery.finished_at)}</time></dd></div>}
          </dl>
          {delivery.error && <p className="error mt-2">{delivery.error}</p>}
          {delivery.status === 'FAILED' && <button className="button secondary mt-3" disabled={Boolean(retrying)}
            onClick={() => retry(delivery)}>{retrying === delivery.delivery_id ? 'Queueing retry…' : 'Retry Webhook'}</button>}
        </div>
      ))}
      {error && <p className="error mt-2" role="alert">{error}</p>}
    </section>
  )
}
