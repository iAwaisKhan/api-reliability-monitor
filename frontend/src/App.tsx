import { FormEvent, useEffect, useRef, useState } from 'react'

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
type SystemHealth = { checker_stale: boolean; checker_last_seen_at: string | null; overdue_checks: number; dispatcher_stale: boolean; dispatcher_last_seen_at: string | null }
type CheckResult = { id: string; checked_at: string; success: boolean; duration_ms: number | null; http_status: number | null; error_type: string | null; error_summary: string | null }
type CheckPage = { items: CheckResult[]; page: number; page_size: number; total: number }
type Notification = { id: string; event_type: string; delivery_state: string; attempts: number; next_attempt_at: string | null; sent_at: string | null; error_summary: string | null }
type Incident = { id: string; state: string; started_at: string; detected_at: string; recovered_at: string | null; recovery_confirmed_at: string | null; duration_ms: number | null; closure_reason: string | null; notifications: Notification[] }
type IncidentPage = { items: Incident[]; page: number; page_size: number; total: number }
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

class ApiError extends Error {
  constructor(message: string, readonly status: number) { super(message) }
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
    throw new ApiError(message, response.status)
  }
  return body
}

function displayTime(value: string | null) {
  return value ? new Date(value).toLocaleString() : 'No checks yet'
}

function LatencyChart({ checks }: { checks: CheckResult[] }) {
  const samples = checks.filter(check => check.success && check.duration_ms !== null)
    .map(check => ({ time: new Date(check.checked_at).getTime(), duration: check.duration_ms as number }))
    .sort((a, b) => a.time - b.time)
  if (!samples.length) return <p className="muted">No successful latency samples in these recent checks.</p>

  const width = 680
  const height = 190
  const left = 48
  const right = width - 15
  const top = 16
  const bottom = height - 28
  const maxDuration = Math.max(1, ...samples.map(sample => sample.duration))
  const minTime = samples[0].time
  const maxTime = samples[samples.length - 1].time
  const x = (time: number, index: number) => maxTime === minTime
    ? left + (right - left) * (samples.length === 1 ? 0.5 : index / (samples.length - 1))
    : left + (right - left) * (time - minTime) / (maxTime - minTime)
  const y = (duration: number) => bottom - (bottom - top) * duration / maxDuration
  const points = samples.map((sample, index) => `${x(sample.time, index)},${y(sample.duration)}`).join(' ')

  return <div className="latency-chart" role="region" aria-label="Latency chart, scroll horizontally for all samples" tabIndex={0}>
    <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label={`Latency over time for the latest ${samples.length} successful checks; maximum ${maxDuration} milliseconds`}>
      <line x1={left} y1={top} x2={left} y2={bottom} className="chart-axis" />
      <line x1={left} y1={bottom} x2={right} y2={bottom} className="chart-axis" />
      <line x1={left} y1={(top + bottom) / 2} x2={right} y2={(top + bottom) / 2} className="chart-grid" />
      <text x={left - 6} y={top + 4} textAnchor="end">{maxDuration} ms</text>
      <text x={left - 6} y={bottom + 4} textAnchor="end">0</text>
      <text x={left} y={height - 6}>{new Date(minTime).toLocaleString()}</text>
      <text x={right} y={height - 6} textAnchor="end">{new Date(maxTime).toLocaleString()}</text>
      {samples.length > 1 && <polyline points={points} className="chart-line" />}
      {samples.map((sample, index) => <circle key={`${sample.time}-${index}`} cx={x(sample.time, index)} cy={y(sample.duration)} r="3.5" className="chart-dot"><title>{`${new Date(sample.time).toLocaleString()}: ${sample.duration} ms`}</title></circle>)}
    </svg>
    <p className="scroll-hint">Swipe horizontally to see the full chart.</p>
    <p className="muted">Latest {samples.length} successful samples shown; metrics above use every completed check in the selected window.</p>
  </div>
}

export default function App() {
  const [user, setUser] = useState<User | null>(null)
  const [monitors, setMonitors] = useState<Monitor[]>([])
  const [systemHealth, setSystemHealth] = useState<SystemHealth | null>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [windowSize, setWindowSize] = useState<WindowSize>('24h')
  const [checkPage, setCheckPage] = useState<CheckPage | null>(null)
  const [incidentPage, setIncidentPage] = useState<IncidentPage | null>(null)
  const [metrics, setMetrics] = useState<Metrics | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [refreshError, setRefreshError] = useState('')
  const [dataUnavailable, setDataUnavailable] = useState(false)
  const [lastUpdatedAt, setLastUpdatedAt] = useState<Date | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailRefreshKey, setDetailRefreshKey] = useState(0)
  const [notice, setNotice] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [form, setForm] = useState<FormValues>(initialForm)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [showForm, setShowForm] = useState(false)
  const detailRef = useRef<HTMLElement | null>(null)

  async function refresh() {
    try {
      const me = await api('/api/me') as User
      const [list, health] = await Promise.all([api('/api/monitors'), api('/api/system/health')]) as [Monitor[], SystemHealth]
      setUser(me)
      setMonitors(list)
      setSystemHealth(health)
      setLastUpdatedAt(new Date())
      setDataUnavailable(false)
      setRefreshError('')
    } catch (cause) {
      if (cause instanceof ApiError && cause.status === 401) {
        setUser(null)
        setMonitors([])
        setSystemHealth(null)
        setDataUnavailable(false)
        setRefreshError('')
        return
      }
      setDataUnavailable(true)
      throw cause
    }
  }

  useEffect(() => {
    refresh().catch(cause => setRefreshError((cause as Error).message)).finally(() => setLoading(false))
  }, [])

  useEffect(() => {
    if (!user) return
    const timer = window.setInterval(() => refresh().catch(cause => setRefreshError((cause as Error).message)), 15000)
    return () => window.clearInterval(timer)
  }, [user])

  useEffect(() => {
    if (!user || !selectedId) return
    let cancelled = false
    setDetailLoading(true)
    Promise.all([
      api(`/api/monitors/${selectedId}/checks?window=${windowSize}&page_size=100`) as Promise<CheckPage>,
      api(`/api/monitors/${selectedId}/metrics?window=${windowSize}`) as Promise<Metrics>,
      api(`/api/monitors/${selectedId}/incidents?page_size=10`) as Promise<IncidentPage>,
    ]).then(([checks, summary, incidents]) => {
      if (!cancelled) { setCheckPage(checks); setMetrics(summary); setIncidentPage(incidents) }
    }).catch(cause => { if (!cancelled) setError((cause as Error).message) })
      .finally(() => { if (!cancelled) setDetailLoading(false) })
    return () => { cancelled = true }
  }, [user?.id, selectedId, windowSize, detailRefreshKey])

  useEffect(() => {
    if (!user || !selectedId) return
    const timer = window.setInterval(() => setDetailRefreshKey(key => key + 1), 30000)
    return () => window.clearInterval(timer)
  }, [user?.id, selectedId])

  useEffect(() => {
    if (selectedId) detailRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [selectedId])

  useEffect(() => {
    if (!notice) return
    const timer = window.setTimeout(() => setNotice(''), 6000)
    return () => window.clearTimeout(timer)
  }, [notice])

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
    setIncidentPage(null)
    setRefreshError('')
    setDataUnavailable(false)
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

  async function checkNow(monitor: Monitor) {
    setError('')
    setNotice('')
    try {
      await api(`/api/monitors/${monitor.id}/check-now`, { method: 'POST' })
      setNotice(`Check queued for ${monitor.name}. Results will appear shortly.`)
      await refresh()
      if (selectedId === monitor.id) setDetailRefreshKey(key => key + 1)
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

  if (loading) return <main className="loading-shell"><p>Loading dashboard…</p></main>
  if (!user) return <main className="login-shell"><section className="login-card">
    <p className="eyebrow">API Reliability Monitor</p>
    <h1>Sign in</h1>
    <p>Monitor your APIs from one dashboard.</p>
    <form onSubmit={login}>
      <label>Email<input type="email" value={email} onChange={event => setEmail(event.target.value)} required autoComplete="username" /></label>
      <label>Password<input type="password" value={password} onChange={event => setPassword(event.target.value)} required autoComplete="current-password" /></label>
      {refreshError && <p className="error" role="alert">The API is unavailable. Check that the local stack is running.</p>}
      {error && <p className="error" role="alert">{error}</p>}
      <button disabled={busy} type="submit">{busy ? 'Signing in…' : 'Sign in'}</button>
    </form>
  </section></main>

  return <main className="shell">
    <header className="topbar"><div className="brand"><div><p className="eyebrow">API Reliability Monitor</p><h1>Dashboard</h1></div></div>
      <div className="header-actions"><span>{user.email}</span><button className="ghost" onClick={logout}>Sign out</button></div></header>
    <section className="intro"><div><h2>Your monitors</h2><p>Live status for your endpoints</p></div>
      <div className="actions"><button className="ghost" onClick={() => refresh().catch(cause => setRefreshError((cause as Error).message))}>Refresh</button><button onClick={startCreate}>Add monitor</button></div></section>
    {error && <p className="error" role="alert">{error}</p>}
    {dataUnavailable && <p className="warning" role="status">Dashboard data is unavailable. {lastUpdatedAt ? `Last confirmed update: ${lastUpdatedAt.toLocaleString()}.` : 'No confirmed update yet.'} The statuses below are last known values.</p>}
    {refreshError && !dataUnavailable && <p className="error" role="alert">{refreshError}</p>}
    {notice && <p className="notice" role="status">{notice}</p>}
    {systemHealth?.checker_stale && <p className="warning" role="status">Checker heartbeat is stale. Monitor states may be out of date.</p>}
    {systemHealth && systemHealth.overdue_checks > 0 && <p className="warning" role="status">{systemHealth.overdue_checks} monitor{systemHealth.overdue_checks === 1 ? '' : 's'} overdue for a check. Monitoring may be delayed.</p>}
    {systemHealth?.dispatcher_stale && <p className="warning" role="status">Email dispatcher heartbeat is stale. Incident alerts may be delayed.</p>}
    <section className="summary" aria-label="Monitor status summary"><div className="summary-up"><span>Up</span><strong>{monitors.filter(x => x.enabled && x.current_state === 'UP').length}</strong></div><div className="summary-down"><span>Down</span><strong>{monitors.filter(x => x.enabled && x.current_state === 'DOWN').length}</strong></div><div className="summary-unknown"><span>Unknown</span><strong>{monitors.filter(x => x.enabled && x.current_state === 'UNKNOWN').length}</strong></div><div className="summary-paused"><span>Paused</span><strong>{monitors.filter(x => !x.enabled).length}</strong></div></section>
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
        <div className="monitor-identity"><div className="card-head"><h2>{monitor.name}</h2><span className={`badge ${monitor.enabled ? monitor.current_state.toLowerCase() : 'paused'}`}>{monitor.enabled ? monitor.current_state : 'PAUSED'}</span></div><p className="url">{monitor.url}</p><p className="last-check">Last check: {displayTime(monitor.last_checked_at)}</p></div>
        <dl><div><dt>Expected</dt><dd>{monitor.expected_status}</dd></div><div><dt>Interval</dt><dd>{monitor.interval_seconds}s</dd></div><div><dt>Timeout</dt><dd>{monitor.timeout_seconds}s</dd></div></dl>
        <div className="card-actions"><button className="ghost" onClick={() => { setSelectedId(monitor.id); setCheckPage(null); setMetrics(null); setIncidentPage(null) }}>Details</button><button className="ghost" onClick={() => checkNow(monitor)} disabled={!monitor.enabled}>Check now</button><details className="card-menu"><summary aria-label={`More options for ${monitor.name}`}>More</summary><div className="menu-panel"><button onClick={() => startEdit(monitor)}>Edit</button><button onClick={() => toggle(monitor)}>{monitor.enabled ? 'Pause' : 'Resume'}</button><button className="danger" onClick={() => remove(monitor)}>Delete</button></div></details></div>
      </article>)}</section>}
    {selectedId && <section ref={detailRef} className="panel check-detail"><div className="panel-head"><div><p className="eyebrow">Monitor details</p><h2>{monitors.find(x => x.id === selectedId)?.name ?? 'Monitor'}</h2></div><div className="actions detail-actions"><label>Window<select value={windowSize} onChange={event => { setWindowSize(event.target.value as WindowSize); setCheckPage(null); setMetrics(null); setIncidentPage(null); setError('') }}><option value="24h">24 hours</option><option value="7d">7 days</option><option value="30d">30 days</option></select></label><button className="ghost" onClick={() => setSelectedId(null)}>Close</button></div></div>
      {detailLoading && !metrics && <p className="muted" role="status">Loading this history window…</p>}
      {metrics && <div className="metric-row"><div><strong>{metrics.uptime_percent == null ? 'N/A' : `${metrics.uptime_percent}%`}</strong><span>Uptime</span></div><div><strong>{metrics.completed_checks}</strong><span>Completed</span></div><div><strong>{metrics.failure_count}</strong><span>Failed</span></div><div><strong>{metrics.latency_p50_ms == null ? 'N/A' : `${metrics.latency_p50_ms} ms`}</strong><span>p50 latency</span></div><div><strong>{metrics.latency_p95_ms == null ? 'N/A' : `${metrics.latency_p95_ms} ms`}</strong><span>p95 latency</span></div></div>}
      <h3>Latency chart</h3>
      {checkPage && <LatencyChart checks={checkPage.items} />}
      <h3>Recent checks</h3>
      <p className="scroll-hint">Swipe the table horizontally to see all columns.</p>
      {checkPage && (checkPage.items.length ? <div className="table-wrap" role="region" aria-label="Recent checks, scroll horizontally for all columns" tabIndex={0}><table><thead><tr><th>Time</th><th>Result</th><th>HTTP</th><th>Duration</th><th>Details</th></tr></thead><tbody>{checkPage.items.slice(0, 10).map(check => <tr key={check.id}><td>{displayTime(check.checked_at)}</td><td>{check.success ? 'Success' : 'Failure'}</td><td>{check.http_status ?? '—'}</td><td>{check.duration_ms == null ? '—' : `${check.duration_ms} ms`}</td><td>{check.error_summary ?? '—'}</td></tr>)}</tbody></table></div> : <p>No completed checks in this window yet.</p>)}
      {checkPage && checkPage.total > 10 && <p className="muted">Showing latest 10 of {checkPage.total} checks in the table.</p>}
      <h3>Recent incidents</h3>
      <p className="scroll-hint">Swipe the table horizontally to see all columns.</p>
      {incidentPage && (incidentPage.items.length ? <div className="table-wrap" role="region" aria-label="Recent incidents, scroll horizontally for all columns" tabIndex={0}><table><thead><tr><th>Detected</th><th>State</th><th>Started</th><th>Recovered</th><th>Duration</th><th>Alerts</th></tr></thead><tbody>{incidentPage.items.map(incident => <tr key={incident.id}><td>{displayTime(incident.detected_at)}</td><td>{incident.state}</td><td>{displayTime(incident.started_at)}</td><td>{incident.recovered_at ? displayTime(incident.recovered_at) : '—'}</td><td>{incident.duration_ms == null ? '—' : `${Math.round(incident.duration_ms / 1000)} s`}</td><td>{incident.notifications.map(event => <span className="alert-status" key={event.id} title={event.error_summary ?? undefined}>{event.event_type}: {event.delivery_state}{event.delivery_state === 'FAILED' ? ` (retry ${event.attempts})` : ''}</span>)}</td></tr>)}</tbody></table></div> : <p>No incidents yet.</p>)}
      {incidentPage && incidentPage.total > incidentPage.items.length && <p className="muted">Showing latest {incidentPage.items.length} of {incidentPage.total} incidents.</p>}
    </section>}
  </main>
}
