const baseUrl = import.meta.env.VITE_API_BASE_URL?.trim().replace(/\/+$/, '')

export async function request(path, options, format = 'json') {
  if (!baseUrl) throw new Error('Set VITE_API_BASE_URL to connect the API.')
  const response = await fetch(`${baseUrl}${path}`, { cache: 'no-store', ...options })
  if (response.ok) return format === 'blob' ? response.blob() : response.json()
  const body = await response.json().catch(() => null)
  const detail = body?.detail
  const validation = Array.isArray(detail)
    ? detail.map(({ loc, msg }) => `${loc.at(-1)} · ${msg}`).join(' ')
    : detail
  const error = new Error(body?.error || validation || `Request failed (${response.status}).`)
  error.body = body
  throw error
}

export function jsonRequest(method, body) {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }
}

export const statusNames = {
  AUTO_QUALIFIED: 'Auto-Qualified', NEEDS_REVIEW: 'Needs Review', APPROVED: 'Approved', REJECTED: 'Rejected',
  PENDING: 'Pending', PROCESSING: 'Processing', QUEUED: 'Queued', COMPLETED: 'Completed', INVALID: 'Invalid', FAILED: 'Failed',
  SENDING: 'Sending', DELIVERED: 'Delivered', NOT_CONFIGURED: 'Not configured',
}

export function formatDate(value) {
  return new Date(value).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}
