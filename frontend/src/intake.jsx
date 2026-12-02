import { useEffect, useState } from 'react'
import { jsonRequest, request, statusNames } from './api'

const samples = [
  { name: 'Sales inquiry', source: 'email', text: 'Hi, I’m Alex from Example Labs. We’re looking for a demo of your intake tools this month. Budget is $4,000. Please reply to alex@example.com.' },
  { name: 'Support request', source: 'dm', text: 'Hi, our example account is showing duplicate invoices. Could someone help us check the billing history?' },
  { name: 'Spam', source: 'form', text: 'BUY CHEAP FOLLOWERS NOW! Get 5,000 subscribers today.' },
]

export function StatusPill({ status }) {
  return <span className="status-pill" data-status={status}>{statusNames[status] || status}</span>
}

export function SingleIntake({ onChange, onOpen }) {
  const [source, setSource] = useState('email')
  const [rawText, setRawText] = useState('')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState(null)
  const [error, setError] = useState('')

  async function submit(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    setResult(null)
    try {
      const body = await request('/api/ingest', jsonRequest('POST', { source, raw_text: rawText }))
      setResult(body)
      setRawText('')
      onChange()
    } catch (problem) {
      if (problem.body?.lead_id) {
        setResult(problem.body)
        onChange()
      } else {
        setError(problem.message)
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="panel p-5 sm:p-6" aria-labelledby="single-heading" id="intake">
      <h2 id="single-heading">Single lead</h2>
      <p className="muted mt-1.5">Paste a message to extract and route it.</p>
      <form className="mt-5 space-y-4" onSubmit={submit}>
        <div>
          <label htmlFor="lead-source">Source</label>
          <select id="lead-source" className="field" value={source} onChange={event => setSource(event.target.value)} disabled={busy}>
            <option value="email">Email</option><option value="form">Form</option>
            <option value="dm">DM</option><option value="transcript">Transcript</option>
          </select>
        </div>
        <div>
          <label htmlFor="lead-text">Lead text</label>
          <textarea id="lead-text" className="field min-h-32 resize-y" placeholder="Paste the original message here…" required
            maxLength={32768} value={rawText} onChange={event => setRawText(event.target.value)} disabled={busy} />
        </div>
        <div className="flex flex-wrap gap-2" aria-label="Sample leads">
          {samples.map(sample => (
            <button className="sample" type="button" key={sample.name} disabled={busy} onClick={() => {
              setSource(sample.source)
              setRawText(sample.text)
              setError('')
              setResult(null)
            }}>{sample.name}</button>
          ))}
        </div>
        <button className="button primary w-full" disabled={busy || !rawText.trim()}>
          {busy ? 'Submitting…' : 'Submit lead'}
        </button>
      </form>
      {error && <p className="error mt-3" role="alert">{error}</p>}
      {result && (
        <div className="mt-4 flex flex-wrap items-center gap-2 text-sm" role="status">
          <StatusPill status={result.status} />
          <button type="button" className="text-button" onClick={() => onOpen(result.lead_id)}>View lead</button>
          {result.error && <p className="muted w-full">{result.error}</p>}
        </div>
      )}
    </section>
  )
}

export function CsvIntake({ onChange, onOpen }) {
  const [file, setFile] = useState(null)
  const [uploading, setUploading] = useState(false)
  const [path, setPath] = useState('')
  const [batch, setBatch] = useState(null)
  const [error, setError] = useState('')
  const [pollError, setPollError] = useState('')
  const [retry, setRetry] = useState(0)

  useEffect(() => {
    if (!path) return
    const controller = new AbortController()
    let timer
    let lastProcessed = 0
    async function poll() {
      try {
        const data = await request(path, { signal: controller.signal })
        if (controller.signal.aborted) return
        setBatch(data)
        setPollError('')
        if (data.processed_rows > lastProcessed) onChange()
        lastProcessed = data.processed_rows
        if (data.status !== 'COMPLETED') timer = setTimeout(poll, 1500)
      } catch (problem) {
        if (!controller.signal.aborted) setPollError(problem.message)
      }
    }
    poll()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [path, retry, onChange])

  async function upload(event) {
    event.preventDefault()
    if (!file) return
    setError('')
    setUploading(true)
    try {
      const formData = new FormData()
      formData.append('file', file)
      const created = await request('/api/batches', { method: 'POST', body: formData })
      setBatch(null)
      setPollError('')
      setPath(created.status_url)
    } catch (problem) {
      setError(problem.message)
    } finally {
      setUploading(false)
    }
  }

  return (
    <section className="panel p-5 sm:p-6" aria-labelledby="csv-heading">
      <h2 id="csv-heading">CSV upload</h2>
      <p className="muted mt-1.5">Up to 100 rows and 128 KiB.</p>
      <form onSubmit={upload} className="mt-4 space-y-3">
        <label htmlFor="csv-file">CSV file</label>
        <input id="csv-file" type="file" accept=".csv,text/csv" className="file-field" disabled={uploading}
          onChange={event => setFile(event.target.files[0] || null)} />
        <p className="muted text-sm">Columns are source, raw_text, and optional external_id.</p>
        <button className="button secondary w-full" disabled={!file || uploading}>{uploading ? 'Uploading…' : 'Upload CSV'}</button>
      </form>
      {error && <p role="alert" className="error mt-3">{error}</p>}
      {pollError && <div className="mt-4"><p className="error" role="alert">{pollError}</p>
        <button className="text-button mt-2" onClick={() => setRetry(value => value + 1)}>Retry status check</button></div>}
      {path && !batch && !pollError && <p role="status" className="muted mt-4">Loading batch progress…</p>}
      {batch && (
        <div className="mt-5 border-t border-[var(--line)] pt-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p role="status" className="text-sm font-semibold">{batch.processed_rows} of {batch.total_rows} rows processed</p>
            <StatusPill status={batch.status} />
          </div>
          <progress aria-label="Batch progress" className="mt-2 w-full" value={batch.processed_rows} max={batch.total_rows} />
          {batch.warning && <p className="error mt-2">{batch.warning}</p>}
          <ul aria-label="CSV row outcomes" className="mt-2 max-h-64 divide-y divide-[var(--line)] overflow-y-auto">
            {batch.rows.map(row => (
              <li key={row.row_number} className="py-2 text-sm">
                <div className="flex items-center justify-between gap-2"><span>Line {row.row_number}</span><StatusPill status={row.status} /></div>
                {row.error && <p className="error mt-1">{row.error}</p>}
                {row.lead_id && <button className="text-button mt-1" onClick={() => onOpen(row.lead_id)}>View lead from line {row.row_number}</button>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  )
}
