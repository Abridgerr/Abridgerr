import { useCallback, useEffect, useState } from 'react'
import {
  Activity,
  Film,
  Loader2,
  Menu,
  RefreshCw,
  Settings as SettingsIcon,
  Tv,
  X,
} from 'lucide-react'
import { api, fmtEta, fmtTimeAgo } from './api'
import type { Job, Stats } from './types'
import { ActivityPage } from './pages/ActivityPage'
import { MoviesPage } from './pages/MoviesPage'
import { SettingsPage } from './pages/SettingsPage'
import { ShowsPage } from './pages/ShowsPage'

type Tab = 'movies' | 'shows' | 'activity' | 'settings'

interface RouteState {
  tab: Tab
  movieId: number | null
  showId: number | null
}

function parseRoute(pathname: string): RouteState {
  const movieMatch = pathname.match(/^\/movies\/(\d+)\/?$/)
  if (movieMatch) {
    return { tab: 'movies', movieId: Number(movieMatch[1]), showId: null }
  }
  const showMatch = pathname.match(/^\/shows\/(\d+)\/?$/)
  if (showMatch) {
    return { tab: 'shows', movieId: null, showId: Number(showMatch[1]) }
  }
  if (/^\/shows\/?$/.test(pathname)) {
    return { tab: 'shows', movieId: null, showId: null }
  }
  if (/^\/activity\/?$/.test(pathname)) {
    return { tab: 'activity', movieId: null, showId: null }
  }
  if (/^\/settings\/?$/.test(pathname)) {
    return { tab: 'settings', movieId: null, showId: null }
  }
  return { tab: 'movies', movieId: null, showId: null }
}

function tabToPath(tab: Tab): string {
  return tab === 'movies' ? '/' : `/${tab}`
}

interface Toast {
  id: number
  msg: string
  kind: 'ok' | 'err'
}

export default function App() {
  const [route, setRoute] = useState<RouteState>(() => parseRoute(window.location.pathname))
  const tab = route.tab
  const [mobileMenu, setMobileMenu] = useState(false)
  const [stats, setStats] = useState<Stats | null>(null)
  const [activeJobs, setActiveJobs] = useState<Job[]>([])
  const [queuedJobs, setQueuedJobs] = useState<Job[]>([])
  const [historyJobs, setHistoryJobs] = useState<Job[]>([])
  const [liveLogs, setLiveLogs] = useState<Record<number, string[]>>({})
  const [refreshTick, setRefreshTick] = useState(0)
  const [syncing, setSyncing] = useState(false)
  const [toasts, setToasts] = useState<Toast[]>([])

  const navigate = useCallback((path: string, state: Record<string, unknown> | null = null) => {
    if (window.location.pathname !== path) {
      window.history.pushState(state, '', path)
    }
    setRoute(parseRoute(path))
  }, [])

  const setTab = useCallback(
    (nextTab: Tab) => {
      navigate(tabToPath(nextTab))
    },
    [navigate]
  )

  const openMovie = useCallback(
    (tmdbId: number) => {
      navigate(`/movies/${tmdbId}`, { abridgerrFrom: '/' })
    },
    [navigate]
  )

  const closeMovie = useCallback(() => {
    if (window.history.state?.abridgerrFrom === '/') {
      window.history.back()
    } else {
      navigate('/')
    }
  }, [navigate])

  const openShow = useCallback(
    (tvdbId: number) => {
      navigate(`/shows/${tvdbId}`, { abridgerrFrom: '/shows' })
    },
    [navigate]
  )

  const closeShow = useCallback(() => {
    if (window.history.state?.abridgerrFrom === '/shows') {
      window.history.back()
    } else {
      navigate('/shows')
    }
  }, [navigate])

  useEffect(() => {
    const onPopState = () => {
      setRoute(parseRoute(window.location.pathname))
    }
    window.addEventListener('popstate', onPopState)
    return () => window.removeEventListener('popstate', onPopState)
  }, [])

  const toast = useCallback((msg: string, kind: 'ok' | 'err' = 'ok') => {
    const id = Date.now() + Math.random()
    setToasts((prev) => [...prev.slice(-3), { id, msg, kind }])
    setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id))
    }, 3500)
  }, [])

  const loadOverview = useCallback(async () => {
    try {
      const [s, j] = await Promise.all([api.getStats(), api.listJobs()])
      setStats(s)
      setSyncing(s.syncing)
      setActiveJobs(j.active)
      setQueuedJobs(j.queued)
      setHistoryJobs(j.history)
      if (j.active[0]) {
        const logs = await api.getJobLogs(j.active[0].id)
        setLiveLogs((prev) => ({ ...prev, [j.active[0].id]: logs.lines }))
      }
    } catch {
      /* ignore transient errors */
    }
  }, [])

  useEffect(() => {
    loadOverview()
  }, [loadOverview])

  // Real-time SSE connection
  useEffect(() => {
    const es = new EventSource('/api/events')
    es.addEventListener('job_progress', (e) => {
      try {
        const d = JSON.parse((e as MessageEvent).data)
        setActiveJobs((prev) =>
          prev.map((j) =>
            j.id === d.job_id
              ? {
                  ...j,
                  phase: d.phase,
                  percentage: d.percentage,
                  segments_done: d.segments_done,
                  segments_total: d.segments_total,
                  eta_seconds: d.eta_seconds,
                }
              : j
          )
        )
      } catch {
        /* ignore */
      }
    })
    es.addEventListener('job_log', (e) => {
      try {
        const d = JSON.parse((e as MessageEvent).data)
        setLiveLogs((prev) => {
          const cur = prev[d.job_id] || []
          const next = cur.length >= 400 ? [...cur.slice(-399), d.line] : [...cur, d.line]
          return { ...prev, [d.job_id]: next }
        })
      } catch {
        /* ignore */
      }
    })
    es.addEventListener('jobs_updated', () => {
      loadOverview()
      setRefreshTick((t) => t + 1)
    })
    es.addEventListener('library_updated', () => {
      loadOverview()
      setRefreshTick((t) => t + 1)
    })
    es.addEventListener('sync', (e) => {
      try {
        const d = JSON.parse((e as MessageEvent).data)
        setSyncing(Boolean(d.syncing))
        if (!d.syncing) {
          loadOverview()
          setRefreshTick((t) => t + 1)
        }
      } catch {
        /* ignore */
      }
    })
    return () => es.close()
  }, [loadOverview])

  const triggerSync = async () => {
    setSyncing(true)
    try {
      await api.triggerSync()
      toast('Library synced')
      loadOverview()
      setRefreshTick((t) => t + 1)
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    } finally {
      setSyncing(false)
    }
  }

  const activeJob = activeJobs[0] || null
  const queueTotal = activeJobs.length + queuedJobs.length

  const navItems: { id: Tab; label: string; icon: typeof Film; badge?: number }[] = [
    ...(stats?.radarr_enabled !== false
      ? [{ id: 'movies' as Tab, label: 'Movies', icon: Film, badge: stats?.movies_total }]
      : []),
    ...(stats?.sonarr_enabled !== false
      ? [{ id: 'shows' as Tab, label: 'TV Shows', icon: Tv, badge: stats?.series_total }]
      : []),
    { id: 'activity', label: 'Activity', icon: Activity, badge: queueTotal || undefined },
    { id: 'settings', label: 'Settings', icon: SettingsIcon },
  ]

  const sidebarContent = (
    <div className="flex h-full flex-col justify-between p-4">
      <div className="space-y-6">
        {/* Brand Logo */}
        <div className="flex items-center justify-between px-2 pt-1">
          <img
            src="/assets-brand/abridgerr-logo-dark-bg.svg"
            alt="Abridgerr"
            className="h-7 w-auto"
          />
          <button
            type="button"
            onClick={() => setMobileMenu(false)}
            className="rounded-lg p-1 text-slate-400 hover:text-white lg:hidden"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        {/* Navigation */}
        <nav className="space-y-1">
          {navItems.map((item) => {
            const Icon = item.icon
            const active = tab === item.id
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => {
                  setTab(item.id)
                  setMobileMenu(false)
                }}
                className={`flex w-full items-center justify-between rounded-xl px-3 py-2.5 text-sm font-medium transition ${
                  active
                    ? 'bg-[#2FBF71]/15 text-[#5eeaa0] shadow-[inset_0_0_0_1px_rgba(47,191,113,0.3)]'
                    : 'text-slate-400 hover:bg-white/[0.04] hover:text-slate-100'
                }`}
              >
                <span className="flex items-center gap-3">
                  <Icon className="h-4 w-4" />
                  {item.label}
                </span>
                {item.badge != null && (
                  <span
                    className={`rounded-full px-2 py-0.5 font-mono text-[11px] ${
                      item.id === 'activity' && queueTotal > 0
                        ? 'bg-[#2FBF71]/25 text-[#5eeaa0]'
                        : 'bg-white/[0.06] text-slate-400'
                    }`}
                  >
                    {item.badge}
                  </span>
                )}
              </button>
            )
          })}
        </nav>
      </div>

      {/* Sidebar Footer: Live Mini-Encode Card + Sync Button */}
      <div className="space-y-3">
        {activeJob && (
          <button
            type="button"
            onClick={() => {
              setTab('activity')
              setMobileMenu(false)
            }}
            className={`w-full rounded-xl border p-3 text-left transition ${
              activeJob.job_type === 'analyze'
                ? 'border-sky-400/30 bg-sky-500/10 hover:bg-sky-500/15'
                : 'border-[#2FBF71]/30 bg-[#2FBF71]/10 hover:bg-[#2FBF71]/15'
            }`}
          >
            <div
              className={`flex items-center justify-between text-[11px] font-semibold ${
                activeJob.job_type === 'analyze' ? 'text-sky-300' : 'text-[#5eeaa0]'
              }`}
            >
              <span className="inline-flex items-center gap-1.5">
                <Loader2 className="h-3 w-3 animate-spin" />
                {activeJob.job_type === 'analyze' ? 'Analyzing' : 'Encoding'}
              </span>
              <span className="font-mono">{Math.round(activeJob.percentage)}%</span>
            </div>
            <div className="mt-1 truncate text-xs font-medium text-white">{activeJob.title}</div>
            <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-black/40">
              <div
                className={`h-full rounded-full transition-all ${
                  activeJob.job_type === 'analyze' ? 'bg-sky-400' : 'bg-[#2FBF71]'
                }`}
                style={{ width: `${Math.max(4, activeJob.percentage)}%` }}
              />
            </div>
            <div className="mt-1 font-mono text-[10px] text-slate-400">
              {activeJob.job_type === 'analyze'
                ? activeJob.phase.replace(/_/g, ' ')
                : fmtEta(activeJob.eta_seconds)}
            </div>
          </button>
        )}

        <button
          type="button"
          disabled={syncing}
          onClick={triggerSync}
          className="flex w-full items-center justify-center gap-2 rounded-xl border border-white/10 bg-white/[0.03] px-3 py-2 text-xs font-medium text-slate-300 transition hover:border-white/25 hover:bg-white/[0.06] hover:text-white disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${syncing ? 'animate-spin text-[#2FBF71]' : ''}`} />
          {syncing ? 'Syncing…' : 'Sync Libraries'}
        </button>

        {stats && (
          <div className="flex items-center justify-between px-1 font-mono text-[10px] text-slate-500">
            <span>Synced {fmtTimeAgo(stats.last_sync_at)}</span>
            <span className="uppercase">
              {stats.encoder} · {stats.video_codec}
            </span>
          </div>
        )}
      </div>
    </div>
  )

  return (
    <div className="flex min-h-screen">
      {/* Desktop Sidebar */}
      <aside className="sticky top-0 hidden h-screen w-64 shrink-0 border-r border-white/[0.07] bg-[#0a0e14]/90 backdrop-blur lg:block">
        {sidebarContent}
      </aside>

      {/* Mobile Drawer */}
      {mobileMenu && (
        <div
          className="fixed inset-0 z-50 flex bg-black/70 backdrop-blur-sm lg:hidden"
          onClick={() => setMobileMenu(false)}
        >
          <div
            className="h-full w-64 border-r border-white/10 bg-[#0a0e14]"
            onClick={(e) => e.stopPropagation()}
          >
            {sidebarContent}
          </div>
        </div>
      )}

      {/* Main Content */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* Mobile Header */}
        <header className="sticky top-0 z-30 flex items-center justify-between border-b border-white/[0.07] bg-[#080b10]/90 px-4 py-3 backdrop-blur lg:hidden">
          <button
            type="button"
            onClick={() => setMobileMenu(true)}
            className="rounded-lg p-1.5 text-slate-300 hover:bg-white/10"
          >
            <Menu className="h-5 w-5" />
          </button>
          <img
            src="/assets-brand/abridgerr-logo-dark-bg.svg"
            alt="Abridgerr"
            className="h-6 w-auto"
          />
          <button
            type="button"
            disabled={syncing}
            onClick={triggerSync}
            className="rounded-lg p-1.5 text-slate-300 hover:bg-white/10"
          >
            <RefreshCw className={`h-4 w-4 ${syncing ? 'animate-spin text-[#2FBF71]' : ''}`} />
          </button>
        </header>

        <main className="mx-auto w-full max-w-[1600px] flex-1 p-4 sm:p-6 lg:p-8">
          {tab === 'movies' && (
            <MoviesPage
              stats={stats}
              activeJobs={activeJobs}
              queuedJobs={queuedJobs}
              refreshTick={refreshTick}
              selectedTmdb={route.movieId}
              onSelectTmdb={openMovie}
              onCloseMovie={closeMovie}
              toast={toast}
              onLibraryMutated={loadOverview}
            />
          )}
          {tab === 'shows' && (
            <ShowsPage
              refreshTick={refreshTick}
              activeTvdb={route.showId}
              onSelectTvdb={openShow}
              onCloseShow={closeShow}
              toast={toast}
              onLibraryMutated={loadOverview}
            />
          )}
          {tab === 'activity' && (
            <ActivityPage
              activeJobs={activeJobs}
              queuedJobs={queuedJobs}
              historyJobs={historyJobs}
              liveLogs={liveLogs}
              onRefresh={loadOverview}
              toast={toast}
            />
          )}
          {tab === 'settings' && <SettingsPage toast={toast} onSaved={loadOverview} />}
        </main>
      </div>

      {/* Toast Stack */}
      <div className="pointer-events-none fixed bottom-4 right-4 z-50 flex flex-col gap-2">
        {toasts.map((t) => (
          <div
            key={t.id}
            className={`pointer-events-auto rounded-xl border px-4 py-2.5 text-xs font-medium shadow-xl backdrop-blur ${
              t.kind === 'err'
                ? 'border-rose-500/40 bg-rose-950/90 text-rose-200'
                : 'border-[#2FBF71]/40 bg-[#0d1c14]/95 text-[#5eeaa0]'
            }`}
          >
            {t.msg}
          </div>
        ))}
      </div>
    </div>
  )
}
