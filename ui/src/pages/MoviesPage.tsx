import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertTriangle,
  CheckSquare,
  Clock,
  Film,
  HardDrive,
  LayoutGrid,
  List,
  Loader2,
  Search,
  Sparkles,
  Square,
  Zap,
} from 'lucide-react'
import { api, artworkUrl, fmtBytes, fmtMinutes } from '../api'
import type { Job, Movie, Speed, Stats } from '../types'
import { MovieDrawer } from '../components/MovieDrawer'
import { PosterImage } from '../components/PosterImage'
import { RatingBadges } from '../components/RatingBadges'
import { SpeedBadge, SpeedPills } from '../components/SpeedSelector'

interface Props {
  stats: Stats | null
  activeJobs: Job[]
  queuedJobs: Job[]
  refreshTick: number
  selectedTmdb: number | null
  onSelectTmdb: (tmdbId: number) => void
  onCloseMovie: () => void
  toast: (msg: string, kind?: 'ok' | 'err') => void
  onLibraryMutated: () => void
}

export function MoviesPage({
  stats,
  activeJobs,
  queuedJobs,
  refreshTick,
  selectedTmdb,
  onSelectTmdb,
  onCloseMovie,
  toast,
  onLibraryMutated,
}: Props) {
  const [movies, setMovies] = useState<Movie[]>([])
  const [loading, setLoading] = useState(true)
  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState('all')
  const [speedFilter, setSpeedFilter] = useState('all')
  const [genreFilter, setGenreFilter] = useState('all')
  const [sort, setSort] = useState(() => localStorage.getItem('abridgerr_movie_sort') || 'digital_release_desc')
  const [view, setView] = useState<'grid' | 'table'>(
    () => (localStorage.getItem('abridgerr_movie_view') as 'grid' | 'table') || 'grid'
  )
  const [bulkMode, setBulkMode] = useState(false)
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set())
  const searchRef = useRef<HTMLInputElement>(null)

  const load = useCallback(async () => {
    try {
      const res = await api.listMovies({
        search,
        status: statusFilter,
        speed: speedFilter,
        sort,
      })
      setMovies(res.movies)
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    } finally {
      setLoading(false)
    }
  }, [search, statusFilter, speedFilter, sort, toast])

  useEffect(() => {
    const t = setTimeout(load, search ? 150 : 0)
    return () => clearTimeout(t)
  }, [load, refreshTick, search])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === '/' && document.activeElement?.tagName !== 'INPUT') {
        e.preventDefault()
        searchRef.current?.focus()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const quickSpeed = async (tmdbId: number, sp: Speed) => {
    try {
      await api.updateMovie(tmdbId, { speed: sp })
      toast(
        sp === 'off'
          ? 'Skipped movie'
          : sp === 'original'
            ? 'Switched to Original (1× hardlink)'
            : `Queued at ${sp}`
      )
      load()
      onLibraryMutated()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    }
  }

  const toggleSelect = (id: number) => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const applyBulk = async (sp: Speed) => {
    if (selectedIds.size === 0) return
    try {
      await api.bulkMovies(Array.from(selectedIds), sp)
      toast(`Updated ${selectedIds.size} movie(s) to ${sp}`)
      setSelectedIds(new Set())
      setBulkMode(false)
      load()
      onLibraryMutated()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    }
  }

  const allGenres = useMemo(() => {
    const set = new Set<string>()
    for (const m of movies) {
      for (const g of m.genres || []) set.add(g)
    }
    return Array.from(set).sort((a, b) => a.localeCompare(b))
  }, [movies])

  const visibleMovies = useMemo(
    () =>
      genreFilter === 'all'
        ? movies
        : movies.filter((m) => (m.genres || []).includes(genreFilter)),
    [movies, genreFilter]
  )

  return (
    <div className="space-y-6">
      {/* Stats Hero Strip */}
      {stats && (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <div className="relative overflow-hidden rounded-2xl border border-[#2FBF71]/25 bg-gradient-to-br from-[#2FBF71]/12 via-[#10151e] to-[#10151e] p-4">
            <div className="flex items-center justify-between text-xs font-medium text-[#5eeaa0]">
              <span>Watch Time Saved</span>
              <Sparkles className="h-4 w-4" />
            </div>
            <div className="mt-2 flex items-baseline gap-1.5">
              <span className="font-mono text-2xl font-bold text-white">{stats.hours_saved}h</span>
              <span className="text-xs text-slate-400">({Math.round(stats.minutes_saved)} min)</span>
            </div>
          </div>

          <div className="rounded-2xl border border-white/[0.07] bg-[#10151e]/90 p-4">
            <div className="flex items-center justify-between text-xs font-medium text-slate-400">
              <span>Movies Abridged</span>
              <Film className="h-4 w-4 text-slate-500" />
            </div>
            <div className="mt-2 flex items-baseline gap-2">
              <span className="font-mono text-2xl font-bold text-white">{stats.movies_abridged}</span>
              <span className="text-xs text-slate-500">of {stats.movies_total}</span>
            </div>
          </div>

          <div className="rounded-2xl border border-white/[0.07] bg-[#10151e]/90 p-4">
            <div className="flex items-center justify-between text-xs font-medium text-slate-400">
              <span>Abridged Storage</span>
              <HardDrive className="h-4 w-4 text-slate-500" />
            </div>
            <div className="mt-2 flex items-baseline gap-2">
              <span className="font-mono text-2xl font-bold text-white">
                {fmtBytes(stats.output_bytes)}
              </span>
              {stats.source_bytes_abridged > 0 && (
                <span className="text-xs text-[#5eeaa0]">
                  -{Math.max(0, Math.round((1 - stats.output_bytes / stats.source_bytes_abridged) * 100))}%
                </span>
              )}
            </div>
          </div>

          <div className="rounded-2xl border border-white/[0.07] bg-[#10151e]/90 p-4">
            <div className="flex items-center justify-between text-xs font-medium text-slate-400">
              <span>Encode Queue</span>
              <Zap className="h-4 w-4 text-amber-400" />
            </div>
            <div className="mt-2 flex items-baseline gap-2">
              <span className="font-mono text-2xl font-bold text-white">
                {stats.encoding_count + stats.queue_count}
              </span>
              <span className="text-xs text-slate-400">
                {stats.encoding_count > 0 ? 'encoding now' : 'idle'}
                {stats.failed_count > 0 && (
                  <span className="ml-1.5 text-rose-400">· {stats.failed_count} failed</span>
                )}
              </span>
            </div>
          </div>
        </div>
      )}

      {/* Search & Filters Toolbar */}
      <div className="flex flex-wrap items-center gap-3">
        <div className="relative min-w-[220px] flex-1">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500" />
          <input
            ref={searchRef}
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search movies or genres… (press /)"
            className="w-full rounded-xl border border-white/10 bg-[#10151e] py-2 pl-9 pr-3 text-sm text-white placeholder-slate-500 focus:border-[#2FBF71] focus:outline-none"
          />
        </div>

        <div className="flex items-center gap-1 rounded-xl border border-white/10 bg-[#10151e] p-1 text-xs">
          {[
            ['all', 'All'],
            ['abridged', 'Abridged'],
            ['active', 'Queued'],
            ['failed', 'Failed'],
            ['skipped', 'Off'],
          ].map(([k, label]) => (
            <button
              key={k}
              type="button"
              onClick={() => setStatusFilter(k)}
              className={`rounded-lg px-2.5 py-1 font-medium transition ${
                statusFilter === k
                  ? 'bg-[#2FBF71]/20 text-[#5eeaa0]'
                  : 'text-slate-400 hover:text-slate-200'
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        <select
          value={speedFilter}
          onChange={(e) => setSpeedFilter(e.target.value)}
          className="rounded-xl border border-white/10 bg-[#10151e] px-3 py-2 text-xs text-slate-200 focus:border-[#2FBF71] focus:outline-none"
        >
          <option value="all">All speeds</option>
          <option value="heavy">Heavy</option>
          <option value="medium">Medium</option>
          <option value="light">Light</option>
          <option value="original">Original (1×)</option>
          <option value="off">Off</option>
        </select>

        {allGenres.length > 0 && (
          <select
            value={genreFilter}
            onChange={(e) => setGenreFilter(e.target.value)}
            className="rounded-xl border border-white/10 bg-[#10151e] px-3 py-2 text-xs text-slate-200 focus:border-[#2FBF71] focus:outline-none"
          >
            <option value="all">All genres</option>
            {allGenres.map((g) => (
              <option key={g} value={g}>
                {g}
              </option>
            ))}
          </select>
        )}

        <select
          value={sort}
          onChange={(e) => {
            setSort(e.target.value)
            localStorage.setItem('abridgerr_movie_sort', e.target.value)
          }}
          className="rounded-xl border border-white/10 bg-[#10151e] px-3 py-2 text-xs text-slate-200 focus:border-[#2FBF71] focus:outline-none"
        >
          <option value="digital_release_desc">Digital release (newest)</option>
          <option value="digital_release_asc">Digital release (oldest)</option>
          <option value="ml_desc">MovieLens (highest)</option>
          <option value="ml_asc">MovieLens (lowest)</option>
          <option value="imdb_desc">IMDb (highest)</option>
          <option value="rt_desc">Rotten Tomatoes (highest)</option>
          <option value="added_desc">Recently added</option>
          <option value="runtime_desc">Longest runtime</option>
          <option value="savings_desc">Most time saved</option>
          <option value="year_desc">Newest year</option>
          <option value="title">Title A–Z</option>
        </select>

        <button
          type="button"
          onClick={() => {
            setBulkMode((v) => !v)
            setSelectedIds(new Set())
          }}
          className={`rounded-xl border px-3 py-2 text-xs font-medium transition ${
            bulkMode
              ? 'border-[#2FBF71]/60 bg-[#2FBF71]/15 text-[#5eeaa0]'
              : 'border-white/10 bg-[#10151e] text-slate-300 hover:border-white/25'
          }`}
        >
          Bulk Edit
        </button>

        <div className="flex rounded-xl border border-white/10 bg-[#10151e] p-1">
          <button
            type="button"
            onClick={() => {
              setView('grid')
              localStorage.setItem('abridgerr_movie_view', 'grid')
            }}
            className={`rounded-lg p-1.5 ${
              view === 'grid' ? 'bg-white/10 text-white' : 'text-slate-400 hover:text-slate-200'
            }`}
            title="Poster grid"
          >
            <LayoutGrid className="h-4 w-4" />
          </button>
          <button
            type="button"
            onClick={() => {
              setView('table')
              localStorage.setItem('abridgerr_movie_view', 'table')
            }}
            className={`rounded-lg p-1.5 ${
              view === 'table' ? 'bg-white/10 text-white' : 'text-slate-400 hover:text-slate-200'
            }`}
            title="Table view"
          >
            <List className="h-4 w-4" />
          </button>
        </div>
      </div>

      {/* Bulk Action Bar */}
      {bulkMode && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#2FBF71]/35 bg-[#2FBF71]/10 px-4 py-2.5 text-xs">
          <div className="flex items-center gap-3">
            <span className="font-semibold text-white">{selectedIds.size} selected</span>
            <button
              type="button"
              onClick={() => setSelectedIds(new Set(visibleMovies.map((m) => m.tmdb_id)))}
              className="text-[#5eeaa0] hover:underline"
            >
              Select all ({visibleMovies.length})
            </button>
            <button
              type="button"
              onClick={() => setSelectedIds(new Set())}
              className="text-slate-400 hover:text-white"
            >
              Clear
            </button>
          </div>
          <div className="flex items-center gap-2">
            <span className="text-slate-300">Set speed:</span>
            {(['off', 'original', 'light', 'medium', 'heavy'] as Speed[]).map((sp) => (
              <button
                key={sp}
                type="button"
                disabled={selectedIds.size === 0}
                onClick={() => applyBulk(sp)}
                className="rounded-lg border border-white/15 bg-[#0c1017] px-2.5 py-1 font-medium capitalize text-white hover:border-[#2FBF71] disabled:opacity-40"
              >
                {sp}
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Movie Listing */}
      {loading ? (
        <div className="flex h-64 items-center justify-center">
          <Loader2 className="h-7 w-7 animate-spin text-[#2FBF71]" />
        </div>
      ) : visibleMovies.length === 0 ? (
        <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-white/10 py-20 text-center">
          <Film className="h-10 w-10 text-slate-600" />
          <p className="mt-3 text-sm font-medium text-slate-300">No movies match your filters</p>
          <p className="mt-1 text-xs text-slate-500">
            Movies appear here automatically once your main Radarr has a downloaded file.
          </p>
        </div>
      ) : view === 'grid' ? (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6">
          {visibleMovies.map((m) => {
            const checked = selectedIds.has(m.tmdb_id)
            return (
              <div
                key={m.tmdb_id}
                onClick={() => (bulkMode ? toggleSelect(m.tmdb_id) : onSelectTmdb(m.tmdb_id))}
                className={`group relative cursor-pointer overflow-hidden rounded-2xl border bg-[#10151e] transition-all duration-200 hover:-translate-y-0.5 hover:shadow-xl ${
                  checked
                    ? 'border-[#2FBF71] ring-2 ring-[#2FBF71]/40'
                    : m.speed === 'off'
                      ? 'border-white/[0.05] opacity-70 hover:opacity-100'
                      : 'border-white/[0.08] hover:border-white/25'
                }`}
              >
                <div className="relative aspect-[2/3] w-full overflow-hidden">
                  <PosterImage
                    src={artworkUrl('radarr', m.source_id, 'poster')}
                    alt={m.title}
                    className="h-full w-full transition-transform duration-300 group-hover:scale-[1.03]"
                  />
                  <div className="pointer-events-none absolute inset-x-0 top-0 h-14 bg-gradient-to-b from-black/60 to-transparent" />
                  <div className="pointer-events-none absolute inset-x-0 bottom-0 h-32 bg-gradient-to-t from-[#080b10] via-[#080b10]/85 to-transparent" />

                  {/* Top-left bulk checkbox or active state */}
                  <div className="absolute left-2.5 top-2.5 flex items-center gap-1.5">
                    {bulkMode ? (
                      checked ? (
                        <CheckSquare className="h-5 w-5 rounded bg-[#0c1017]/90 text-[#2FBF71] shadow" />
                      ) : (
                        <Square className="h-5 w-5 rounded bg-[#0c1017]/90 text-slate-300 shadow" />
                      )
                    ) : m.status === 'encoding' ? (
                      <span className="inline-flex items-center gap-1 rounded-full border border-sky-400/60 bg-[#080b10]/85 px-2 py-0.5 text-[10px] font-semibold text-sky-200 shadow-lg backdrop-blur-md">
                        <Loader2 className="h-3 w-3 animate-spin" />
                        Encoding
                      </span>
                    ) : m.status === 'queued' ? (
                      <span className="rounded-full border border-amber-400/60 bg-[#080b10]/85 px-2 py-0.5 text-[10px] font-semibold text-amber-200 shadow-lg backdrop-blur-md">
                        Queued
                      </span>
                    ) : m.status === 'failed' ? (
                      <span className="inline-flex items-center gap-1 rounded-full border border-rose-500/60 bg-[#080b10]/85 px-2 py-0.5 text-[10px] font-semibold text-rose-200 shadow-lg backdrop-blur-md">
                        <AlertTriangle className="h-3 w-3" />
                        Failed
                      </span>
                    ) : null}
                  </div>

                  {/* Top-right speed badge */}
                  <div className="absolute right-2.5 top-2.5">
                    <SpeedBadge speed={m.speed} compact overlay />
                  </div>

                  {/* Bottom overlay: clickable rating links + runtime */}
                  <div className="absolute bottom-2 left-2 right-2 space-y-1.5">
                    <RatingBadges
                      title={m.title}
                      imdbId={m.imdb_id}
                      imdbRating={m.imdb_rating}
                      imdbVotes={m.imdb_votes}
                      rtCritics={m.rt_critics}
                      rtAudience={m.rt_audience}
                      rtCertified={m.rt_certified}
                      rtUrl={m.rt_url}
                      mlMovieId={m.ml_movie_id}
                      mlPrediction={m.ml_prediction}
                      mlUserRating={m.ml_user_rating}
                      mlNumRatings={m.ml_num_ratings}
                      variant="poster"
                    />
                    {m.runtime_min > 0 && (
                      <div className="flex items-center justify-between px-0.5 font-mono text-[11px]">
                        <span className="text-slate-300">
                          {m.status === 'completed' && m.saved_min != null ? (
                            <>
                              <span className="text-slate-500 line-through">
                                {fmtMinutes(m.runtime_min)}
                              </span>{' '}
                              <span className="font-semibold text-[#5eeaa0]">
                                {fmtMinutes(m.runtime_min - m.saved_min)}
                              </span>
                            </>
                          ) : (
                            fmtMinutes(m.runtime_min)
                          )}
                        </span>
                        {m.status === 'completed' && m.saved_min != null && m.saved_min > 0 && (
                          <span className="rounded bg-[#2FBF71]/20 px-1.5 py-0.5 text-[10px] font-semibold text-[#5eeaa0]">
                            -{Math.round((m.saved_min / m.runtime_min) * 100)}%
                          </span>
                        )}
                      </div>
                    )}
                  </div>
                </div>

                <div className="p-3">
                  <div className="truncate text-sm font-semibold text-slate-100 group-hover:text-white">
                    {m.title}
                  </div>
                  <div className="mt-0.5 flex items-center justify-between text-[11px] text-slate-500">
                    <span>
                      {sort.startsWith('digital_release') && m.digital_release
                        ? m.digital_release.slice(0, 10)
                        : m.year || ''}
                    </span>
                    <span className="truncate font-mono">{m.source_quality}</span>
                  </div>
                  {m.genres && m.genres.length > 0 && (
                    <div className="mt-1.5 flex flex-wrap gap-1 overflow-hidden">
                      {m.genres.slice(0, 3).map((g) => (
                        <span
                          key={g}
                          className="rounded-md border border-white/[0.07] bg-white/[0.04] px-1.5 py-0.5 text-[10px] leading-none text-slate-300"
                        >
                          {g}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      ) : (
        /* Dense Power-User Table View */
        <div className="overflow-x-auto rounded-2xl border border-white/[0.08] bg-[#10151e]/90">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-white/[0.07] text-[11px] uppercase tracking-wider text-slate-500">
                {bulkMode && <th className="w-10 px-3 py-3" />}
                <th className="px-4 py-3">Movie</th>
                <th className="px-3 py-3">Ratings</th>
                <th className="px-3 py-3">Digital Release</th>
                <th className="px-3 py-3">Runtime</th>
                <th className="px-3 py-3">Savings</th>
                <th className="px-3 py-3">Size</th>
                <th className="px-3 py-3">Status</th>
                <th className="px-4 py-3 text-right">Speed</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-white/[0.05]">
              {visibleMovies.map((m) => (
                <tr
                  key={m.tmdb_id}
                  onClick={() => (bulkMode ? toggleSelect(m.tmdb_id) : onSelectTmdb(m.tmdb_id))}
                  className="cursor-pointer transition hover:bg-white/[0.03]"
                >
                  {bulkMode && (
                    <td className="px-3 py-2.5">
                      {selectedIds.has(m.tmdb_id) ? (
                        <CheckSquare className="h-4 w-4 text-[#2FBF71]" />
                      ) : (
                        <Square className="h-4 w-4 text-slate-500" />
                      )}
                    </td>
                  )}
                  <td className="px-4 py-2.5">
                    <div className="flex items-center gap-3">
                      <PosterImage
                        src={artworkUrl('radarr', m.source_id, 'poster')}
                        alt={m.title}
                        className="h-11 w-8 shrink-0 rounded-md"
                      />
                      <div className="min-w-0">
                        <div className="truncate font-medium text-slate-100">{m.title}</div>
                        <div className="text-xs text-slate-500">
                          {m.year} {m.source_quality ? `· ${m.source_quality}` : ''}
                          {m.genres && m.genres.length > 0 ? ` · ${m.genres.slice(0, 3).join(', ')}` : ''}
                        </div>
                      </div>
                    </div>
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5">
                    <RatingBadges
                      title={m.title}
                      imdbId={m.imdb_id}
                      imdbRating={m.imdb_rating}
                      imdbVotes={m.imdb_votes}
                      rtCritics={m.rt_critics}
                      rtAudience={m.rt_audience}
                      rtCertified={m.rt_certified}
                      rtUrl={m.rt_url}
                      mlMovieId={m.ml_movie_id}
                      mlPrediction={m.ml_prediction}
                      mlUserRating={m.ml_user_rating}
                      mlNumRatings={m.ml_num_ratings}
                      variant="table"
                    />
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5 font-mono text-xs text-slate-400">
                    {m.digital_release ? m.digital_release.slice(0, 10) : '—'}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5 font-mono text-xs text-slate-300">
                    <span className="inline-flex items-center gap-1">
                      <Clock className="h-3 w-3 text-slate-500" />
                      {fmtMinutes(m.runtime_min)}
                    </span>
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5 font-mono text-xs">
                    {m.status === 'completed' && m.saved_min != null ? (
                      <span className="text-[#5eeaa0]">
                        -{fmtMinutes(m.saved_min)} (
                        {Math.round((m.saved_min / Math.max(m.runtime_min, 1)) * 100)}%)
                      </span>
                    ) : (
                      <span className="text-slate-600">—</span>
                    )}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5 font-mono text-xs text-slate-400">
                    {m.output_size > 0 ? fmtBytes(m.output_size) : fmtBytes(m.source_size)}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2.5 text-xs">
                    <span
                      className={
                        m.status === 'completed'
                          ? 'text-[#5eeaa0]'
                          : m.status === 'failed'
                            ? 'text-rose-400'
                            : m.status === 'encoding'
                              ? 'text-sky-300'
                              : m.status === 'queued'
                                ? 'text-amber-300'
                                : 'text-slate-500'
                      }
                    >
                      {m.status}
                    </span>
                  </td>
                  <td className="whitespace-nowrap px-4 py-2.5 text-right">
                    <SpeedPills
                      value={m.speed}
                      compact
                      onChange={(sp) => quickSpeed(m.tmdb_id, sp as Speed)}
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <MovieDrawer
        tmdbId={selectedTmdb}
        activeJobs={activeJobs}
        queuedJobs={queuedJobs}
        refreshTick={refreshTick}
        onClose={onCloseMovie}
        onChanged={() => {
          load()
          onLibraryMutated()
        }}
        toast={toast}
      />
    </div>
  )
}
