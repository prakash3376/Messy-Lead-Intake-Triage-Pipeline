import { StrictMode, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'

const apiBaseUrl = import.meta.env.VITE_API_BASE_URL?.trim().replace(/\/+$/, '')

function App() {
  const [status, setStatus] = useState(
    apiBaseUrl ? 'Checking API connectivity…' : 'Set VITE_API_BASE_URL to connect the API.',
  )

  useEffect(() => {
    if (!apiBaseUrl) return

    const controller = new AbortController()

    async function checkHealth() {
      try {
        const response = await fetch(`${apiBaseUrl}/api/health`, {
          signal: controller.signal,
          cache: 'no-store',
        })
        if (!response.ok || (await response.json()).status !== 'ok') {
          throw new Error('Unexpected health response')
        }
        setStatus('API connected')
      } catch {
        if (!controller.signal.aborted) setStatus('API unavailable. Reload the page to retry.')
      }
    }

    checkHealth()
    return () => controller.abort()
  }, [])

  return (
    <main className="mx-auto max-w-3xl px-6 py-20 sm:py-28">
      <h1 className="text-4xl font-semibold tracking-tight text-slate-950 sm:text-5xl">
        Messy Lead Intake &amp; Triage Pipeline
      </h1>
      <p role="status" className="mt-8 border-t border-slate-200 pt-5 text-lg text-slate-700">
        {status}
      </p>
    </main>
  )
}

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
