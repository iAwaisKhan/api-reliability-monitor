import { FormEvent, useEffect, useState } from 'react'

type Monitor = {
  id: string
  name: string
  url: string
  expected_status: number
  interval_seconds: number
  timeout_seconds: number
  enabled: boolean
  current_state: 'UNKNOWN' | 'UP' | 'DOWN'
  last_checked_at: string | null
  next_run_at: string | null
}

type User = { id: string; email: string }
type SystemHealth = { checker_stale: boolean; checker_last_seen_at: string | null }
type CheckResult = { id: string; checked_at: string; success: boolean; duration_ms: number | null; http_status: number | null; error_type: string | null; error_summary: string | null }
type CheckPage = { items: CheckResult[]; page: number; page_size: number; total: number }
type Metrics = { window: string; completed_checks: number; successful_checks: number; failure_count: number; uptime_percent: number | null; latency_p50_ms: number | null; latency_p95_ms: number | null; checker_stale: boolean }
type WindowSize = '24h' | '7d' | '30d'
type FormValues = {
  name: string
  url: string
  expected_status: number
  interval_seconds: number
  timeout_seconds: number
  enabled: boolean
}

const initialForm: FormValues = {
  name: '', url: '', expected_status: 200, interval_seconds: 60, timeout_seconds: 5, enabled: true,
}

async function api(path: string, options: RequestInit = {}) {
  const response = await fetch(path, {
    credentials: 'include',
    headers: { 'Content-Type': 'application/json', ...options.headers },
    ...options,
  })
  if (response.status === 204) return null
  const body = await response.json().catch(() => null)
  if (!response.ok) {
    const detail = body?.detail
    const message = typeof detail === 'string' ? detail : detail?.message ?? 'Request failed'
    throw new Error(message)
  }
  return body
}

function displayTime(value: string | null) {
  return value ? new Date(value).toLocaleString() : 'No checks yet'
}

export default function App() {
  const [user, setUser] = useState<User | null>(null)
  const [monitors, setMonitors] = useState<Monitor[]>([])
  const [systemHealth, setSystemHealth] = useState<SystemHealth | null>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [windowSize, setWindowSize] = useState<WindowSize>('24h')
  const [checkPage, setCheckPage] = useState<CheckPage | null>(null)
  const [metrics, setMetrics] = useState<Metrics | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [form, setForm] = useState<FormValues>(initialForm)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [showForm, setShowForm] = useState(false)

  async function refresh() {
    const me = await api('/api/me') as User
    const [list, health] = await Promise.all([api('/api/monitors'), api('/api/system/health')]) as [Monitor[], SystemHealth]
    setUser(me)
    setMonitors(list)
    setSystemHealth(health)
  }

  useEffect(() => {
    refresh().catch(() => setUser(null)).finally(() => setLoading(false))
  }, [])

  useEffect(() => {
    if (!user) return
    const timer = window.setInterval(() => refresh().catch(cause => setError((cause as Error).message)), 15000)
    return () => window.clearInterval(timer)
  }, [user])

  useEffect(() => {
    if (!user || !selectedId) return
    let cancelled = false
    Promise.all([
      api(`/api/monitors/${selectedId}/checks?window=${windowSize}&page_size=10`) as Promise<CheckPage>,
      api(`/api/monitors/${selectedId}/metrics?window=${windowSize}`) as Promise<Metrics>,
    ]).then(([checks, summary]) => {
      if (!cancelled) { setCheckPage(checks); setMetrics(summary) }
    }).catch(cause => { if (!cancelled) setError((cause as Error).message) })
    return () => { cancelled = true }
  }, [user, selectedId, windowSize, monitors])

  async function login(event: FormEvent) {
    event.preventDefault()
    setError('')
    setBusy(true)
    try {
      await api('/api/auth/login', { method: 'POST', body: JSON.stringify({ email, password }) })
      setPassword('')
      await refresh()
    } catch (cause) {
      setError((cause as Error).message)
    } finally { setBusy(false) }
  }

  async function logout() {
    setError('')
    try { await api('/api/auth/logout', { method: 'POST' }) }
    catch (cause) { setError((cause as Error).message); return }
    setUser(null)
    setMonitors([])
    setSelectedId(null)
  }

  function startCreate() {
    setEditingId(null)
    setForm(initialForm)
    setShowForm(true)
    setError('')
  }

  function startEdit(monitor: Monitor) {
    setEditingId(monitor.id)
    setForm({ name: monitor.name, url: monitor.url, expected_status: monitor.expected_status,
      interval_seconds: monitor.interval_seconds, timeout_seconds: monitor.timeout_seconds, enabled: monitor.enabled })
    setShowForm(true)
    setError('')
  }

  async function save(event: FormEvent) {
    event.preventDefault()
    setError('')
    setBusy(true)
    try {
      await api(editingId ? `/api/monitors/${editingId}` : '/api/monitors', {
        method: editingId ? 'PATCH' : 'POST', body: JSON.stringify(form),
      })
      await refresh()
      setShowForm(false)
      setEditingId(null)
    } catch (cause) { setError((cause as Error).message) }
    finally { setBusy(false) }
  }

  async function toggle(monitor: Monitor) {
    setError('')
    try {
      await api(`/api/monitors/${monitor.id}`, { method: 'PATCH', body: JSON.stringify({ enabled: !monitor.enabled }) })
      await refresh()
    } catch (cause) { setError((cause as Error).message) }
  }

  async function remove(monitor: Monitor) {
    if (!window.confirm(`Delete ${monitor.name} and all its history?`)) return
    setError('')
    try {
      await api(`/api/monitors/${monitor.id}`, { method: 'DELETE' })
      if (selectedId === monitor.id) setSelectedId(null)
      await refresh()
    } catch (cause) { setError((cause as Error).message) }
  }

  if (loading) return <main className="shell"><p>Loading…</p></main>
  if (!user) return <main className="login-shell"><section className="login-card">
    <p className="eyebrow">API Reliability Monitor</p>
    <h1>Sign in</h1>
    <p>Monitor your APIs from one dashboard.</p>
    <form onSubmit={login}>
      <label>Email<input type="email" value={email} onChange={event => setEmail(event.target.value)} required autoComplete="username" /></label>
      <label>Password<input type="password" value={password} onChange={event => setPassword(event.target.value)} required autoComplete="current-password" /></label>
      {error && <p className="error" role="alert">{error}</p>}
      <button disabled={busy} type="submit">{busy ? 'Signing in…' : 'Sign in'}</button>
    </form>
  </section></main>

  return <main className="shell">
    <header className="topbar"><div><p className="eyebrow">API Reliability Monitor</p><h1>Dashboard</h1></div>
      <div className="header-actions"><span>{user.email}</span><button className="ghost" onClick={logout}>Sign out</button></div></header>
    <section className="intro"><div><h2>Your monitors</h2><p>Scheduled checks run in the background. Status changes after three failures or two recovery successes.</p></div>
      <div className="actions"><button className="ghost" onClick={() => refresh().catch(cause => setError((cause as Error).message))}>Refresh</button><button onClick={startCreate}>Add monitor</button></div></section>
    {error && <p className="error" role="alert">{error}</p>}
    {systemHealth?.checker_stale && <p className="warning" role="status">Checker heartbeat is stale. Monitor states may be out of date.</p>}
    <section className="summary"><div><strong>{monitors.filter(x => x.enabled && x.current_state === 'UP').length}</strong><span>Up</span></div><div><strong>{monitors.filter(x => x.enabled && x.current_state === 'DOWN').length}</strong><span>Down</span></div><div><strong>{monitors.filter(x => x.enabled && x.current_state === 'UNKNOWN').length}</strong><span>Unknown</span></div><div><strong>{monitors.filter(x => !x.enabled).length}</strong><span>Paused</span></div></section>
    {showForm && <section className="panel"><div className="panel-head"><h2>{editingId ? 'Edit monitor' : 'Add monitor'}</h2><button className="ghost" onClick={() => setShowForm(false)}>Cancel</button></div>
      <form className="monitor-form" onSubmit={save}>
        <label>Name<input value={form.name} onChange={event => setForm({ ...form, name: event.target.value })} required maxLength={120} /></label>
        <label>URL<input value={form.url} onChange={event => setForm({ ...form, url: event.target.value })} required placeholder="https://example.org/health" /></label>
        <label>Expected HTTP status<input type="number" min="100" max="599" value={form.expected_status} onChange={event => setForm({ ...form, expected_status: Number(event.target.value) })} required /></label>
        <label>Interval in seconds<input type="number" min="60" max="3600" value={form.interval_seconds} onChange={event => setForm({ ...form, interval_seconds: Number(event.target.value) })} required /></label>
        <label>Timeout in seconds<input type="number" min="2" max="30" value={form.timeout_seconds} onChange={event => setForm({ ...form, timeout_seconds: Number(event.target.value) })} required /></label>
        <label className="check-label"><input type="checkbox" checked={form.enabled} onChange={event => setForm({ ...form, enabled: event.target.checked })} />Enabled</label>
        <button disabled={busy} type="submit">{busy ? 'Saving…' : 'Save monitor'}</button>
      </form></section>}
    {monitors.length === 0 ? <section className="empty"><h2>No monitors yet</h2><p>Add a public HTTPS endpoint, or use the local demo target in development.</p><button onClick={startCreate}>Add first monitor</button></section> :
      <section className="monitor-grid" aria-label="Monitors">{monitors.map(monitor => <article className="monitor-card" key={monitor.id}>
        <div className="card-head"><h2>{monitor.name}</h2><span className={`badge ${monitor.enabled ? monitor.current_state.toLowerCase() : 'paused'}`}>{monitor.enabled ? monitor.current_state : 'PAUSED'}</span></div>
        <p className="url">{monitor.url}</p><dl><div><dt>Expected</dt><dd>{monitor.expected_status}</dd></div><div><dt>Interval</dt><dd>{monitor.interval_seconds}s</dd></div><div><dt>Timeout</dt><dd>{monitor.timeout_seconds}s</dd></div></dl>
        <p className="last-check">Last check: {displayTime(monitor.last_checked_at)}</p>
        <div className="card-actions"><button className="ghost" onClick={() => { setSelectedId(monitor.id); setCheckPage(null); setMetrics(null) }}>View checks</button><button className="ghost" onClick={() => startEdit(monitor)}>Edit</button><button className="ghost" onClick={() => toggle(monitor)}>{monitor.enabled ? 'Pause' : 'Resume'}</button><button className="danger" onClick={() => remove(monitor)}>Delete</button></div>
      </article>)}</section>}
    {selectedId && <section className="panel check-detail"><div className="panel-head"><div><p className="eyebrow">Check history</p><h2>{monitors.find(x => x.id === selectedId)?.name ?? 'Monitor'}</h2></div><div className="actions"><label>Window<select value={windowSize} onChange={event => setWindowSize(event.target.value as WindowSize)}><option value="24h">24 hours</option><option value="7d">7 days</option><option value="30d">30 days</option></select></label><button className="ghost" onClick={() => setSelectedId(null)}>Close</button></div></div>
      {metrics && <div className="metric-row"><div><strong>{metrics.uptime_percent == null ? 'N/A' : `${metrics.uptime_percent}%`}</strong><span>Uptime</span></div><div><strong>{metrics.completed_checks}</strong><span>Completed</span></div><div><strong>{metrics.failure_count}</strong><span>Failed</span></div><div><strong>{metrics.latency_p95_ms == null ? 'N/A' : `${metrics.latency_p95_ms} ms`}</strong><span>p95 latency</span></div></div>}
      {checkPage && (checkPage.items.length ? <div className="table-wrap"><table><thead><tr><th>Time</th><th>Result</th><th>HTTP</th><th>Duration</th><th>Details</th></tr></thead><tbody>{checkPage.items.map(check => <tr key={check.id}><td>{displayTime(check.checked_at)}</td><td>{check.success ? 'Success' : 'Failure'}</td><td>{check.http_status ?? '—'}</td><td>{check.duration_ms == null ? '—' : `${check.duration_ms} ms`}</td><td>{check.error_summary ?? '—'}</td></tr>)}</tbody></table></div> : <p>No completed checks in this window yet.</p>)}
      {checkPage && checkPage.total > checkPage.items.length && <p className="muted">Showing latest {checkPage.items.length} of {checkPage.total} checks.</p>}
    </section>}
  </main>
}
