import { StrictMode, useCallback, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { formatDate, request, statusNames } from './api'
import { CsvIntake, SingleIntake, StatusPill } from './intake'
import LeadDetail from './lead-detail'
import { WebhookSettings } from './webhook'
import './index.css'

const pageSize = 25
const filters = ['', 'AUTO_QUALIFIED', 'NEEDS_REVIEW', 'APPROVED', 'REJECTED']

function LeadQueue({ revision, onOpen }) {
  const [filter, setFilter] = useState('')
  const [page, setPage] = useState(0)
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const [exporting, setExporting] = useState(false)
  const [exportError, setExportError] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    const params = new URLSearchParams({ limit: pageSize, offset: page * pageSize })
    if (filter) params.set('status', filter)
    setLoading(true)
    setError('')
    request(`/api/leads?${params}`, { signal: controller.signal }).then(result => {
      if (controller.signal.aborted) return
      if (page && page * pageSize >= result.total) setPage(Math.max(0, Math.ceil(result.total / pageSize) - 1))
      setData(result)
      setLoading(false)
    }).catch(problem => {
      if (!controller.signal.aborted) { setError(problem.message); setLoading(false) }
    })
    return () => controller.abort()
  }, [filter, page, retry, revision])

  async function download() {
    setExporting(true)
    setExportError('')
    try {
      const suffix = filter ? `?status=${encodeURIComponent(filter)}` : ''
      const blob = await request(`/api/leads/export${suffix}`, undefined, 'blob')
      const downloadUrl = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = downloadUrl
      link.download = `lead-intake-${filter ? filter.toLowerCase().replaceAll('_', '-') : 'all'}.csv`
      link.click()
      setTimeout(() => URL.revokeObjectURL(downloadUrl), 1000)
    } catch (problem) {
      setExportError(problem.message)
    } finally {
      setExporting(false)
    }
  }

  const firstRow = page * pageSize + 1
  return (
    <section id="lead-queue" className="panel min-w-0" aria-labelledby="queue-heading">
      <div className="flex flex-wrap items-start justify-between gap-4 px-5 pt-5 sm:px-6 sm:pt-6">
        <div><h2 id="queue-heading">Lead queue</h2><p className="muted mt-1.5">Open a lead to inspect its routing and trace.</p></div>
        <button className="button secondary" onClick={download} disabled={exporting || loading || !data?.total || Boolean(error)}>
          {exporting ? 'Exporting…' : 'Export to CSV'}
        </button>
      </div>
      {exportError && <p className="error mx-5 mt-3 sm:mx-6" role="alert">{exportError}</p>}
      <div className="flex flex-wrap gap-2 px-5 py-5 sm:px-6" aria-label="Filter leads" role="group">
        {filters.map(value => <button className="filter" key={value} aria-pressed={value === filter} onClick={() => {
          if (value !== filter) { setLoading(true); setFilter(value); setPage(0); setExportError('') }
        }}>{statusNames[value] || 'All'}</button>)}
      </div>
      {loading ? <p className="queue-state" role="status">Loading leads…</p> : error ? <div className="queue-state">
        <p role="alert" className="error">{error}</p><button className="text-button mt-2" onClick={() => setRetry(value => value + 1)}>Retry loading leads</button>
      </div> : !data?.leads.length ? <div className="queue-state">
        <p className="font-semibold text-[var(--ink)]">{filter ? 'No leads match this filter.' : 'No leads yet.'}</p>
        <p className="mt-1">{filter ? 'Choose another status to see more leads.' : 'Submit a message or upload a CSV to get started.'}</p>
      </div> : <>
        <div className="overflow-x-auto">
          <table className="queue-table">
            <thead><tr><th scope="col">Lead</th><th scope="col" className="hidden sm:table-cell">Source</th>
              <th scope="col">Status</th><th scope="col" className="hidden sm:table-cell">Received</th></tr></thead>
            <tbody>
              {data.leads.map(lead => (
                <tr key={lead.lead_id}>
                  <td className="max-w-[10rem] sm:min-w-48 sm:max-w-72">
                    <button className="lead-link" onClick={() => onOpen(lead.lead_id)}>
                      {lead.company_name || lead.contact_name || lead.summary || 'Unprocessed lead'}
                    </button>
                    <span className="muted block truncate text-sm">{lead.email || lead.lead_id.slice(0, 8)}</span>
                  </td>
                  <td className="hidden capitalize sm:table-cell">{lead.source}</td>
                  <td><StatusPill status={lead.status} /></td>
                  <td className="muted hidden whitespace-nowrap text-sm sm:table-cell"><time dateTime={lead.created_at}>{formatDate(lead.created_at)}</time></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-4 sm:px-6">
          <p className="muted text-sm">{firstRow}–{firstRow + data.leads.length - 1} of {data.total} leads</p>
          {data.total > pageSize && <div className="flex gap-2" aria-label="Lead pages">
            <button className="button secondary" disabled={page === 0} onClick={() => setPage(value => value - 1)}>Previous</button>
            <button className="button secondary" disabled={(page + 1) * pageSize >= data.total} onClick={() => setPage(value => value + 1)}>Next</button>
          </div>}
        </div>
      </>}
    </section>
  )
}

function App() {
  const [selected, setSelected] = useState(null)
  const [revision, setRevision] = useState(0)
  const refresh = useCallback(() => setRevision(value => value + 1), [])

  return (
    <>
      <header className="topbar">
        <div className="mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-3 px-5 py-4 sm:px-8">
          <a className="brand" href="#dashboard"><span aria-hidden="true" className="brand-mark"><i /><i /><i /></span>Lead Intake</a>
          <nav aria-label="Dashboard sections" className="flex gap-5 text-sm font-semibold">
            <a href="#intake">Intake</a><a href="#lead-queue">Lead queue</a><a href="#webhook-settings">Webhook</a>
          </nav>
        </div>
      </header>
      <main id="dashboard" className="mx-auto max-w-[1440px] px-5 pb-12 pt-8 sm:px-8 sm:pt-10">
        <div className="mb-7">
          <h1>Lead dashboard</h1>
          <p className="muted mt-2">Submit inbound messages, review routing, and export leads.</p>
        </div>
        <div className="grid items-start gap-5 lg:grid-cols-[minmax(290px,340px)_minmax(0,1fr)] lg:gap-6">
          <div className="space-y-5">
            <SingleIntake onChange={refresh} onOpen={setSelected} />
            <CsvIntake onChange={refresh} onOpen={setSelected} />
            <WebhookSettings />
          </div>
          <LeadQueue revision={revision} onOpen={setSelected} />
        </div>
      </main>
      {selected && <LeadDetail key={selected} id={selected} onClose={() => setSelected(null)} onChange={refresh} />}
    </>
  )
}

createRoot(document.getElementById('root')).render(<StrictMode><App /></StrictMode>)
