const BASE = (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/$/, '') ?? ''

export function apiUrl(path: string): string {
  return `${BASE}${path}`
}

export function getToken(): string | null {
  return localStorage.getItem('starr_token')
}

export function setSession(token: string | null, user?: unknown) {
  if (token) {
    localStorage.setItem('starr_token', token)
    localStorage.setItem('starr_user', JSON.stringify(user))
  } else {
    localStorage.removeItem('starr_token')
    localStorage.removeItem('starr_user')
  }
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export async function api<T = unknown>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  const token = getToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  if (init.body && !(init.body instanceof FormData)) headers.set('Content-Type', 'application/json')
  const res = await fetch(apiUrl(path), { ...init, headers })
  if (res.status === 401 && !path.startsWith('/api/auth/login')) {
    setSession(null)
    window.location.href = '/login'
  }
  if (!res.ok) {
    let msg = res.statusText
    try {
      const body = await res.json()
      msg = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail ?? body)
    } catch {
      /* not json */
    }
    throw new ApiError(res.status, msg)
  }
  const ct = res.headers.get('content-type') || ''
  return (ct.includes('application/json') ? res.json() : res.text()) as Promise<T>
}

export const inr = (n: number | null | undefined) =>
  n === null || n === undefined ? '—' : '₹' + Number(n).toLocaleString('en-IN', { maximumFractionDigits: 2 })

export const when = (s: string | null | undefined) => (s ? new Date(s).toLocaleString('en-IN') : '—')
