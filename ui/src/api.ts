import type {
  ConnectionStatus,
  DiskInfo,
  EpisodeFile,
  Job,
  Movie,
  MovieLensStatus,
  ProbeResult,
  RulePreviewItem,
  SeriesDetail,
  SeriesSummary,
  Settings,
  Speed,
  SpeedRule,
  Stats,
} from './types'

async function req<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(init?.headers || {}) },
    ...init,
  })
  if (!res.ok) {
    let msg = `HTTP ${res.status}`
    try {
      const data = await res.json()
      msg = data.detail || data.error || msg
    } catch {
      /* ignore */
    }
    throw new Error(msg)
  }
  return res.json() as Promise<T>
}

export const api = {
  getStats: () => req<Stats>('/api/stats'),
  triggerSync: () => req<{ status: string; errors?: string[] }>('/api/sync', { method: 'POST' }),

  listMovies: (params: { search?: string; status?: string; speed?: string; sort?: string }) => {
    const qs = new URLSearchParams()
    if (params.search) qs.set('search', params.search)
    if (params.status) qs.set('status', params.status)
    if (params.speed) qs.set('speed', params.speed)
    if (params.sort) qs.set('sort', params.sort)
    return req<{ movies: Movie[] }>(`/api/movies?${qs.toString()}`)
  },
  getMovie: (tmdbId: number) =>
    req<{ movie: Movie; jobs: Job[]; probe: ProbeResult | null; cached_speeds?: Speed[] }>(
      `/api/movies/${tmdbId}`
    ),
  updateMovie: (tmdbId: number, patch: Record<string, unknown>) =>
    req<{ movie: Movie; swapped?: boolean; cached_speeds?: Speed[] }>(`/api/movies/${tmdbId}`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    }),
  deleteMovie: (tmdbId: number) =>
    req<{ deleted: boolean; tmdb_id: number; title: string }>(`/api/movies/${tmdbId}`, {
      method: 'DELETE',
    }),
  bulkMovies: (tmdbIds: number[], speed: Speed) =>
    req<{ updated: number }>('/api/movies/bulk', {
      method: 'POST',
      body: JSON.stringify({ tmdb_ids: tmdbIds, speed }),
    }),
  analyzeMovie: (tmdbId: number) =>
    req<{ status: string; movie: Movie; job: Job | null }>(`/api/movies/${tmdbId}/analyze`, {
      method: 'POST',
    }),
  analyzeMissingMovies: (force = false) =>
    req<{ queued: number }>('/api/movies/analyze-missing', {
      method: 'POST',
      body: JSON.stringify({ force }),
    }),
  reabridgeMovie: (tmdbId: number) =>
    req<{ movie: Movie; job: Job | null; cached_speeds?: Speed[] }>(
      `/api/movies/${tmdbId}/reabridge`,
      { method: 'POST' }
    ),
  refreshMovieMovieLens: (tmdbId: number) =>
    req<{ movie: Movie }>(`/api/movies/${tmdbId}/movielens`, { method: 'POST' }),
  captureStudioCard: (tmdbId: number) =>
    req<{ movie: Movie; studio_card_ts: number }>(`/api/movies/${tmdbId}/studio-card`, {
      method: 'POST',
      body: JSON.stringify({}),
    }),

  listSeries: (params: { search?: string; status?: string; speed?: string; sort?: string }) => {
    const qs = new URLSearchParams()
    if (params.search) qs.set('search', params.search)
    if (params.status) qs.set('status', params.status)
    if (params.speed) qs.set('speed', params.speed)
    if (params.sort) qs.set('sort', params.sort)
    return req<{ series: SeriesSummary[] }>(`/api/series?${qs.toString()}`)
  },
  getSeries: (tvdbId: number) => req<{ series: SeriesDetail }>(`/api/series/${tvdbId}`),
  refreshSeriesRatings: (tvdbId: number) =>
    req<{ series: SeriesDetail }>(`/api/series/${tvdbId}/ratings`, { method: 'POST' }),
  updateSeries: (tvdbId: number, patch: Record<string, unknown>) =>
    req<{ series: SeriesDetail }>(`/api/series/${tvdbId}`, { method: 'PATCH', body: JSON.stringify(patch) }),
  updateSeason: (tvdbId: number, seasonNumber: number, speed: Speed | 'inherit') =>
    req<{ series: SeriesDetail }>(`/api/series/${tvdbId}/seasons/${seasonNumber}`, {
      method: 'PATCH',
      body: JSON.stringify({ speed }),
    }),
  updateEpisode: (sourceFileId: number, patch: Record<string, unknown>) =>
    req<{ episode: EpisodeFile }>(`/api/episodes/${sourceFileId}`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    }),
  analyzeEpisode: (sourceFileId: number) =>
    req<{ status: string; episode: EpisodeFile; job: Job | null }>(
      `/api/episodes/${sourceFileId}/analyze`,
      { method: 'POST' }
    ),
  reabridgeEpisode: (sourceFileId: number) =>
    req<{ episode: EpisodeFile; job: Job | null }>(`/api/episodes/${sourceFileId}/reabridge`, {
      method: 'POST',
    }),

  listJobs: () => req<{ active: Job[]; queued: Job[]; history: Job[] }>('/api/jobs'),
  getJobLogs: (jobId: number) => req<{ job_id: number; lines: string[] }>(`/api/jobs/${jobId}/logs`),
  cancelJob: (jobId: number) => req<{ status: string }>(`/api/jobs/${jobId}/cancel`, { method: 'POST' }),
  prioritizeJob: (jobId: number) => req<{ job: Job }>(`/api/jobs/${jobId}/prioritize`, { method: 'POST' }),
  retryJob: (jobId: number) => req<{ job: Job | null }>(`/api/jobs/${jobId}/retry`, { method: 'POST' }),
  deleteJob: (jobId: number) => req<{ deleted: boolean }>(`/api/jobs/${jobId}`, { method: 'DELETE' }),
  clearHistory: () => req<{ status: string }>('/api/jobs/clear-history', { method: 'POST' }),

  getSettings: () =>
    req<{
      settings: Settings
      connections: Record<string, ConnectionStatus>
      disk: DiskInfo
      movielens: MovieLensStatus
    }>('/api/settings'),
  updateSettings: (patch: Partial<Settings>) =>
    req<{ settings: Settings }>('/api/settings', { method: 'PATCH', body: JSON.stringify(patch) }),
  syncMovieLens: (force = false) =>
    req<{ status: string }>('/api/movielens/sync', {
      method: 'POST',
      body: JSON.stringify({ force }),
    }),
  importMovieLensCookies: (content: string) =>
    req<{ movielens: MovieLensStatus }>('/api/movielens/cookies', {
      method: 'POST',
      body: JSON.stringify({ content }),
    }),
  previewRules: (speed_rules: SpeedRule[], default_movie_speed: Speed) =>
    req<{ items: RulePreviewItem[] }>('/api/rules/preview', {
      method: 'POST',
      body: JSON.stringify({ speed_rules, default_movie_speed }),
    }),
  applyRules: (scope: 'unabridged' | 'all' = 'unabridged') =>
    req<{ updated: number; queued: number }>('/api/rules/apply', {
      method: 'POST',
      body: JSON.stringify({ scope }),
    }),
}

export function fmtBytes(bytes: number | null | undefined): string {
  if (!bytes || bytes <= 0) return '—'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  let v = bytes
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i++
  }
  return `${v >= 100 ? v.toFixed(0) : v.toFixed(1)} ${units[i]}`
}

export function fmtMinutes(min: number | null | undefined): string {
  if (min == null || min <= 0) return '—'
  const rounded = Math.round(min)
  const h = Math.floor(rounded / 60)
  const m = rounded % 60
  return h > 0 ? `${h}h ${m.toString().padStart(2, '0')}m` : `${m}m`
}

export function fmtEta(sec: number | null | undefined): string {
  if (sec == null || sec < 0 || !Number.isFinite(sec)) return 'Estimating…'
  const s = Math.round(sec)
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const r = s % 60
  if (h > 0) return `${h}h ${m}m left`
  if (m > 0) return `${m}m ${r.toString().padStart(2, '0')}s left`
  return `${r}s left`
}

export function fmtElapsed(start: number | null, end: number | null): string {
  if (!start || !end || end < start) return '—'
  const s = Math.round(end - start)
  const m = Math.floor(s / 60)
  const r = s % 60
  return m > 0 ? `${m}m ${r}s` : `${r}s`
}

export function fmtTimeAgo(ts: number | null | undefined): string {
  if (!ts) return 'Never'
  const diff = Math.max(0, Math.floor(Date.now() / 1000 - ts))
  if (diff < 60) return 'Just now'
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`
  return `${Math.floor(diff / 86400)}d ago`
}

export function artworkUrl(kind: 'radarr' | 'sonarr', sourceId: number, cover: 'poster' | 'fanart'): string {
  return `/api/artwork/${kind}/${sourceId}/${cover}`
}

export function studioCardUrl(tmdbId: number, ts?: number | null, bust?: number): string {
  const qs = new URLSearchParams()
  if (ts != null) qs.set('ts', String(ts))
  if (bust) qs.set('v', String(bust))
  const s = qs.toString()
  return `/api/movies/${tmdbId}/studio-card${s ? `?${s}` : ''}`
}
