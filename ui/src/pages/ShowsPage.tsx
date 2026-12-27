import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle,
  ArrowLeft,
  ChevronDown,
  ChevronRight,
  Clock,
  Loader2,
  RefreshCw,
  Search,
  Sparkles,
  Tv,
} from 'lucide-react'
import { api, artworkUrl, fmtBytes, fmtMinutes } from '../api'
import type { EpisodeFile, SeriesDetail, SeriesSummary, Speed } from '../types'
import { PosterImage } from '../components/PosterImage'
import { RatingBadges } from '../components/RatingBadges'
import { SpeedBadge, SpeedPills } from '../components/SpeedSelector'
import { TimelineBar } from '../components/TimelineBar'

interface Props {
  refreshTick: number
  activeTvdb: number | null
  onSelectTvdb: (tvdbId: number) => void
  onCloseShow: () => void
  toast: (msg: string, kind?: 'ok' | 'err') => void
  onLibraryMutated: () => void
}

export function ShowsPage({
  refreshTick,
  activeTvdb,
  onSelectTvdb,
  onCloseShow,
  toast,
  onLibraryMutated,
}: Props) {
  const [seriesList, setSeriesList] = useState<SeriesSummary[]>([])
  const [loading, setLoading] = useState(true)
  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState('all')
  const [genreFilter, setGenreFilter] = useState('all')
  const [sort, setSort] = useState('title')
  const [detail, setDetail] = useState<SeriesDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [openSeasons, setOpenSeasons] = useState<Set<number>>(new Set())
  const [analyzingEp, setAnalyzingEp] = useState<number | null>(null)
  const [expandedEp, setExpandedEp] = useState<number | null>(null)
  const [confirmReabridgeEp, setConfirmReabridgeEp] = useState<EpisodeFile | null>(null)
  const [reabridgingEp, setReabridgingEp] = useState(false)

  const loadList = useCallback(async () => {
    try {
      const res = await api.listSeries({ search, status: statusFilter, sort })
      setSeriesList(res.series)
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    } finally {
      setLoading(false)
    }
  }, [search, statusFilter, sort, toast])

  const loadDetail = useCallback(
    async (tvdbId: number) => {
      setDetailLoading(true)
      try {
        const res = await api.getSeries(tvdbId)
        setDetail(res.series)
        setOpenSeasons((prev) => {
          if (prev.size > 0) return prev
          const latest = res.series.seasons[res.series.seasons.length - 1]
          return latest ? new Set([latest.season_number]) : new Set()
        })
      } catch (e: unknown) {
        toast((e as Error).message, 'err')
      } finally {
        setDetailLoading(false)
      }
    },
    [toast]
  )

  useEffect(() => {
    const t = setTimeout(loadList, search ? 150 : 0)
    return () => clearTimeout(t)
  }, [loadList, refreshTick, search])

  useEffect(() => {
    if (activeTvdb != null) {
      loadDetail(activeTvdb)
    } else {
      setDetail(null)
    }
  }, [activeTvdb, refreshTick, loadDetail])

  const openShow = (tvdbId: number) => {
    setOpenSeasons(new Set())
    setExpandedEp(null)
    onSelectTvdb(tvdbId)
  }

  const toggleSeason = (num: number) => {
    setOpenSeasons((prev) => {
      const next = new Set(prev)
      if (next.has(num)) next.delete(num)
      else next.add(num)
      return next
    })
  }

  const updateSeries = async (patch: Record<string, unknown>, msg: string) => {
    if (!detail) return
    try {
      const res = await api.updateSeries(detail.tvdb_id, patch)
      setDetail(res.series)
      toast(msg)
      loadList()
      onLibraryMutated()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    }
  }

  const updateSeason = async (seasonNum: number, speed: Speed | 'inherit') => {
    if (!detail) return
    try {
      const res = await api.updateSeason(detail.tvdb_id, seasonNum, speed)
      setDetail(res.series)
      toast(`Season ${seasonNum} set to ${speed}`)
      loadList()
      onLibraryMutated()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    }
  }

  const updateEpisode = async (ep: EpisodeFile, speed: Speed | 'inherit') => {
    try {
      await api.updateEpisode(ep.source_file_id, { speed })
      if (detail) await loadDetail(detail.tvdb_id)
      toast(`Episode updated (${speed})`)
      onLibraryMutated()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    }
  }

  const reabridgeEp = async (ep: EpisodeFile) => {
    setReabridgingEp(true)
    try {
      await api.reabridgeEpisode(ep.source_file_id)
      if (detail) await loadDetail(detail.tvdb_id)
      setConfirmReabridgeEp(null)
      toast('Deleted cached versions & queued episode re-abridge')
      onLibraryMutated()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    } finally {
      setReabridgingEp(false)
    }
  }

  const analyzeEp = async (ep: EpisodeFile) => {
    setAnalyzingEp(ep.source_file_id)
    try {
      await api.analyzeEpisode(ep.source_file_id)
      setExpandedEp(ep.source_file_id)
      toast('Queued episode analysis (see Activity)')
      onLibraryMutated()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    } finally {
      setAnalyzingEp(null)
    }
  }

  const allGenres = useMemo(() => {
    const set = new Set<string>()
    for (const s of seriesList) {
      for (const g of s.genres || []) set.add(g)
    }
    return Array.from(set).sort((a, b) => a.localeCompare(b))
  }, [seriesList])

  const visibleSeries = useMemo(
    () =>
      genreFilter === 'all'
        ? seriesList
        : seriesList.filter((s) => (s.genres || []).includes(genreFilter)),
    [seriesList, genreFilter]
  )

  // --- Show Detail View ---
  if (activeTvdb != null) {
    return (
      <div className="space-y-6">
        <button
          type="button"
          onClick={() => {
            setDetail(null)
            onCloseShow()
          }}
          className="inline-flex items-center gap-2 rounded-xl border border-white/10 bg-[#10151e] px-3.5 py-2 text-xs font-medium text-slate-200 transition hover:border-white/25 hover:text-white"
        >
          <ArrowLeft className="h-4 w-4" />
          Back to TV Shows
        </button>

        {detailLoading && !detail ? (
          <div className="flex h-64 items-center justify-center">
            <Loader2 className="h-7 w-7 animate-spin text-[#2FBF71]" />
          </div>
        ) : detail ? (
          <>
            {/* Fanart Hero */}
            <div className="relative overflow-hidden rounded-2xl border border-white/10 bg-[#10151e]">
              <div className="relative h-48 overflow-hidden bg-slate-900 sm:h-56">
                <img
                  src={artworkUrl('sonarr', detail.source_id, 'fanart')}
                  alt=""
                  onError={(e) => {
                    ;(e.currentTarget as HTMLImageElement).style.display = 'none'
                  }}
                  className="h-full w-full object-cover opacity-40"
                />
                <div className="absolute inset-0 bg-gradient-to-t from-[#10151e] via-[#10151e]/60 to-transparent" />
              </div>
              <div className="-mt-24 relative flex flex-col gap-5 px-6 pb-6 sm:flex-row sm:items-end">
                <PosterImage
                  src={artworkUrl('sonarr', detail.source_id, 'poster')}
                  alt={detail.title}
                  kind="show"
                  className="h-40 w-28 shrink-0 rounded-xl border border-white/15 shadow-2xl"
                />
                <div className="min-w-0 flex-1 space-y-2">
                  <div className="flex flex-wrap items-center gap-2.5">
                    <h1 className="text-2xl font-bold tracking-tight text-white">{detail.title}</h1>
                    <SpeedBadge speed={detail.speed} />
                  </div>
                  <div className="flex flex-wrap items-center gap-3 text-xs text-slate-400">
                    {detail.year > 0 && <span>{detail.year}</span>}
                    {detail.network && <span>· {detail.network}</span>}
                    <span>
                      · {detail.abridged_count} / {detail.episode_count} episodes abridged
                    </span>
                    {detail.saved_min > 0 && (
                      <span className="font-mono text-[#5eeaa0]">
                        · saves {fmtMinutes(detail.saved_min)}
                      </span>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <RatingBadges
                      title={detail.title}
                      imdbId={detail.imdb_id}
                      imdbRating={detail.imdb_rating}
                      imdbVotes={detail.imdb_votes}
                      rtCritics={detail.rt_critics}
                      rtAudience={detail.rt_audience}
                      rtCertified={detail.rt_certified}
                      rtUrl={detail.rt_url}
                      variant="drawer"
                    />
                    {detail.genres && detail.genres.length > 0 && (
                      <div className="flex flex-wrap gap-1.5">
                        {detail.genres.map((g) => (
                          <span
                            key={g}
                            className="rounded-full border border-white/10 bg-white/[0.04] px-2 py-0.5 text-[11px] font-medium text-slate-300"
                          >
                            {g}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                  {detail.overview && (
                    <p className="line-clamp-2 max-w-3xl text-xs leading-relaxed text-slate-400">
                      {detail.overview}
                    </p>
                  )}
                </div>

                {/* Series-level controls */}
                <div className="flex shrink-0 flex-col items-start gap-2.5 sm:items-end">
                  <SpeedPills
                    value={detail.speed}
                    onChange={(sp) => updateSeries({ speed: sp }, `Show speed set to ${sp}`)}
                  />
                  <label className="flex cursor-pointer items-center gap-2 text-xs text-slate-300">
                    <input
                      type="checkbox"
                      checked={detail.auto_abridge}
                      onChange={(e) =>
                        updateSeries(
                          { auto_abridge: e.target.checked },
                          e.target.checked ? 'Auto-abridge enabled' : 'Auto-abridge paused'
                        )
                      }
                      className="h-3.5 w-3.5 accent-[#2FBF71]"
                    />
                    Auto-abridge new episodes
                  </label>
                </div>
              </div>
            </div>

            {/* Season Accordions */}
            <div className="space-y-3">
              {detail.seasons.map((season) => {
                const isOpen = openSeasons.has(season.season_number)
                return (
                  <div
                    key={season.season_number}
                    className="overflow-hidden rounded-2xl border border-white/[0.08] bg-[#10151e]/90"
                  >
                    <div
                      onClick={() => toggleSeason(season.season_number)}
                      className="flex cursor-pointer flex-wrap items-center justify-between gap-3 px-4 py-3.5 transition hover:bg-white/[0.03]"
                    >
                      <div className="flex items-center gap-3">
                        {isOpen ? (
                          <ChevronDown className="h-4 w-4 text-slate-400" />
                        ) : (
                          <ChevronRight className="h-4 w-4 text-slate-400" />
                        )}
                        <span className="text-sm font-semibold text-white">
                          {season.season_number === 0 ? 'Specials' : `Season ${season.season_number}`}
                        </span>
                        <span className="rounded-full bg-white/[0.06] px-2 py-0.5 font-mono text-[11px] text-slate-300">
                          {season.abridged_count}/{season.episode_count}
                        </span>
                        {season.saved_min > 0 && (
                          <span className="font-mono text-xs text-[#5eeaa0]">
                            -{fmtMinutes(season.saved_min)}
                          </span>
                        )}
                        {season.queued_count > 0 && (
                          <span className="text-xs text-amber-300">{season.queued_count} queued</span>
                        )}
                        {season.failed_count > 0 && (
                          <span className="text-xs text-rose-400">{season.failed_count} failed</span>
                        )}
                      </div>

                      <div className="flex items-center gap-2">
                        <span className="hidden text-[11px] text-slate-500 sm:inline">
                          Season speed:
                        </span>
                        <SpeedPills
                          value={season.speed_override ?? 'inherit'}
                          allowInherit
                          compact
                          onChange={(sp) => updateSeason(season.season_number, sp)}
                        />
                      </div>
                    </div>

                    {isOpen && (
                      <div className="divide-y divide-white/[0.05] border-t border-white/[0.07]">
                        {season.episodes.map((ep) => {
                          const epLabel =
                            ep.episode_numbers.length > 0
                              ? ep.episode_numbers
                                  .map((n) => `E${String(n).padStart(2, '0')}`)
                                  .join('')
                              : 'E??'
                          const isExp = expandedEp === ep.source_file_id
                          return (
                            <div key={ep.source_file_id} className="bg-[#0b0f16]/60">
                              <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5 text-xs">
                                <div
                                  className="flex min-w-0 flex-1 cursor-pointer items-center gap-3"
                                  onClick={() =>
                                    setExpandedEp(isExp ? null : ep.source_file_id)
                                  }
                                >
                                  <span className="w-12 shrink-0 font-mono font-semibold text-slate-400">
                                    {epLabel}
                                  </span>
                                  <div className="min-w-0 flex-1">
                                    <div className="truncate font-medium text-slate-100">
                                      {ep.episode_title || ep.source_rel_path}
                                    </div>
                                    <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
                                      {ep.source_quality && (
                                        <span className="font-mono">{ep.source_quality}</span>
                                      )}
                                      <span>· {fmtBytes(ep.output_size || ep.source_size)}</span>
                                      {ep.runtime_min > 0 && (
                                        <span className="inline-flex items-center gap-1 font-mono">
                                          <Clock className="h-3 w-3" />
                                          {ep.status === 'completed' && ep.saved_min != null ? (
                                            <>
                                              {fmtMinutes(ep.runtime_min)} →{' '}
                                              <span className="text-[#5eeaa0]">
                                                {fmtMinutes(ep.runtime_min - ep.saved_min)}
                                              </span>
                                            </>
                                          ) : (
                                            fmtMinutes(ep.runtime_min)
                                          )}
                                        </span>
                                      )}
                                    </div>
                                  </div>
                                </div>

                                <div className="flex items-center gap-2">
                                  <span
                                    className={`text-[11px] font-medium ${
                                      ep.status === 'completed'
                                        ? 'text-[#5eeaa0]'
                                        : ep.status === 'failed'
                                          ? 'text-rose-400'
                                          : ep.status === 'encoding'
                                            ? 'text-sky-300'
                                            : ep.status === 'queued'
                                              ? 'text-amber-300'
                                              : 'text-slate-500'
                                    }`}
                                  >
                                    {ep.status === 'failed' && (
                                      <AlertTriangle className="mr-1 inline h-3 w-3" />
                                    )}
                                    {ep.status}
                                  </span>

                                  <SpeedPills
                                    value={ep.speed_override ?? 'inherit'}
                                    allowInherit
                                    compact
                                    onChange={(sp) => updateEpisode(ep, sp)}
                                  />

                                  <button
                                    type="button"
                                    title="Analyze subtitles & timeline"
                                    disabled={analyzingEp === ep.source_file_id}
                                    onClick={() => analyzeEp(ep)}
                                    className="rounded-lg border border-white/10 bg-white/[0.03] p-1.5 text-slate-300 hover:border-[#2FBF71]/50 hover:text-[#5eeaa0] disabled:opacity-50"
                                  >
                                    {analyzingEp === ep.source_file_id ? (
                                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                                    ) : (
                                      <Sparkles className="h-3.5 w-3.5" />
                                    )}
                                  </button>

                                  <button
                                    type="button"
                                    title="Re-abridge episode"
                                    onClick={() => setConfirmReabridgeEp(ep)}
                                    className="rounded-lg border border-white/10 bg-white/[0.03] p-1.5 text-slate-300 hover:border-white/25 hover:text-white"
                                  >
                                    <RefreshCw className="h-3.5 w-3.5" />
                                  </button>
                                </div>
                              </div>

                              {isExp && (
                                <div className="space-y-3 border-t border-white/[0.04] px-4 py-3 text-xs">
                                  {ep.last_error && (
                                    <div className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-2.5 font-mono text-[11px] text-rose-200">
                                      {ep.last_error}
                                    </div>
                                  )}
                                  {ep.timeline && ep.timeline.length > 0 && (
                                    <TimelineBar
                                      bins={ep.timeline}
                                      dialogPct={ep.dialog_pct}
                                      durationMin={ep.runtime_min}
                                    />
                                  )}
                                  <div className="space-y-1.5 font-mono text-[11px] leading-relaxed text-slate-500">
                                    <div className="flex items-start gap-2">
                                      <span className="shrink-0">SRC</span>
                                      <span className="min-w-0 break-all text-slate-400">{ep.source_path}</span>
                                    </div>
                                    {ep.output_path && (
                                      <div className="flex items-start gap-2 text-[#5eeaa0]/80">
                                        <span className="shrink-0 text-slate-500">OUT</span>
                                        <span className="min-w-0 break-all">{ep.output_path}</span>
                                      </div>
                                    )}
                                  </div>
                                </div>
                              )}
                            </div>
                          )
                        })}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          </>
        ) : null}
        {/* Episode Re-abridge Confirmation Dialog */}
        {confirmReabridgeEp && (
          <div
            className="fixed inset-0 z-[60] flex items-center justify-center bg-black/80 p-4 backdrop-blur-sm"
            onClick={() => !reabridgingEp && setConfirmReabridgeEp(null)}
          >
            <div
              className="w-full max-w-md space-y-4 rounded-2xl border border-amber-500/30 bg-[#0c1017] p-5 shadow-2xl"
              onClick={(e) => e.stopPropagation()}
            >
              <div className="flex items-start gap-3">
                <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-amber-500/30 bg-amber-500/15 text-amber-400">
                  <RefreshCw className="h-5 w-5" />
                </div>
                <div className="min-w-0 flex-1">
                  <h3 className="text-base font-semibold text-white">
                    Re-abridge S{String(confirmReabridgeEp.season_number).padStart(2, '0')}
                    {confirmReabridgeEp.episode_numbers
                      .map((n) => `E${String(n).padStart(2, '0')}`)
                      .join('')}
                    ?
                  </h3>
                  <p className="mt-1 text-xs leading-relaxed text-slate-400">
                    {confirmReabridgeEp.episode_title
                      ? `${confirmReabridgeEp.episode_title} — this`
                      : 'This'}{' '}
                    will delete any cached speed versions for this episode and queue a fresh
                    encode at{' '}
                    <span className="font-semibold capitalize text-white">
                      {confirmReabridgeEp.effective_speed}
                    </span>{' '}
                    speed.
                  </p>
                </div>
              </div>
              <div className="flex items-center justify-end gap-2 pt-1">
                <button
                  type="button"
                  disabled={reabridgingEp}
                  onClick={() => setConfirmReabridgeEp(null)}
                  className="rounded-lg border border-white/10 bg-white/[0.04] px-3.5 py-2 text-xs font-medium text-slate-300 transition hover:bg-white/10 hover:text-white disabled:opacity-50"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  disabled={reabridgingEp}
                  onClick={() => reabridgeEp(confirmReabridgeEp)}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-amber-500 px-4 py-2 text-xs font-semibold text-slate-950 shadow-lg shadow-amber-950/50 transition hover:bg-amber-400 disabled:opacity-50"
                >
                  {reabridgingEp ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <RefreshCw className="h-3.5 w-3.5" />
                  )}
                  {reabridgingEp ? 'Queueing…' : 'Re-abridge'}
                </button>
              </div>
            </div>
          </div>
        )}
      </div>
    )
  }

  // --- Series Grid View ---
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-3">
        <div className="relative min-w-[220px] flex-1">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-500" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search TV shows or genres…"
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
          onChange={(e) => setSort(e.target.value)}
          className="rounded-xl border border-white/10 bg-[#10151e] px-3 py-2 text-xs text-slate-200 focus:border-[#2FBF71] focus:outline-none"
        >
          <option value="title">Title A–Z</option>
          <option value="imdb_desc">IMDb (highest)</option>
          <option value="rt_desc">Rotten Tomatoes (highest)</option>
          <option value="episodes_desc">Most episodes</option>
          <option value="savings_desc">Most time saved</option>
          <option value="year_desc">Newest year</option>
        </select>
      </div>

      {loading ? (
        <div className="flex h-64 items-center justify-center">
          <Loader2 className="h-7 w-7 animate-spin text-[#2FBF71]" />
        </div>
      ) : visibleSeries.length === 0 ? (
        <div className="flex flex-col items-center justify-center rounded-2xl border border-dashed border-white/10 py-20 text-center">
          <Tv className="h-10 w-10 text-slate-600" />
          <p className="mt-3 text-sm font-medium text-slate-300">No TV shows found</p>
          <p className="mt-1 text-xs text-slate-500">
            Shows appear here once your main Sonarr has downloaded episode files.
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-4 xl:grid-cols-5">
          {visibleSeries.map((s) => {
            const pct = s.episode_count > 0 ? Math.round((s.abridged_count / s.episode_count) * 100) : 0
            return (
              <div
                key={s.tvdb_id}
                onClick={() => openShow(s.tvdb_id)}
                className={`group cursor-pointer overflow-hidden rounded-2xl border bg-[#10151e] transition-all duration-200 hover:-translate-y-0.5 hover:shadow-xl ${
                  s.speed === 'off'
                    ? 'border-white/[0.05] opacity-70 hover:opacity-100'
                    : 'border-white/[0.08] hover:border-white/25'
                }`}
              >
                <div className="relative aspect-[2/3] w-full overflow-hidden">
                  <PosterImage
                    src={artworkUrl('sonarr', s.source_id, 'poster')}
                    alt={s.title}
                    kind="show"
                    className="h-full w-full transition-transform duration-300 group-hover:scale-[1.03]"
                  />
                  <div className="pointer-events-none absolute inset-x-0 top-0 h-14 bg-gradient-to-b from-black/60 to-transparent" />
                  <div className="pointer-events-none absolute inset-x-0 bottom-0 h-32 bg-gradient-to-t from-[#080b10] via-[#080b10]/85 to-transparent" />
                  <div className="absolute right-2.5 top-2.5">
                    <SpeedBadge speed={s.speed} compact overlay />
                  </div>
                  <div className="absolute bottom-2.5 left-2 right-2 space-y-1.5">
                    <RatingBadges
                      title={s.title}
                      imdbId={s.imdb_id}
                      imdbRating={s.imdb_rating}
                      imdbVotes={s.imdb_votes}
                      rtCritics={s.rt_critics}
                      rtAudience={s.rt_audience}
                      rtCertified={s.rt_certified}
                      rtUrl={s.rt_url}
                      variant="poster"
                    />
                    <div className="px-0.5">
                      <div className="mb-1 flex items-center justify-between font-mono text-[11px] text-slate-200">
                        <span>
                          {s.abridged_count}/{s.episode_count} eps
                        </span>
                        {s.saved_min > 0 && (
                          <span className="text-[#5eeaa0]">-{fmtMinutes(s.saved_min)}</span>
                        )}
                      </div>
                      <div className="h-1.5 w-full overflow-hidden rounded-full bg-white/15">
                        <div
                          className="h-full rounded-full bg-[#2FBF71] transition-all"
                          style={{ width: `${pct}%` }}
                        />
                      </div>
                    </div>
                  </div>
                </div>
                <div className="p-3">
                  <div className="truncate text-sm font-semibold text-slate-100 group-hover:text-white">
                    {s.title}
                  </div>
                  <div className="mt-0.5 flex items-center justify-between text-[11px] text-slate-500">
                    <span>
                      {s.year || ''} · {s.season_count} season{s.season_count === 1 ? '' : 's'}
                    </span>
                    {s.failed_count > 0 && (
                      <span className="text-rose-400">{s.failed_count} err</span>
                    )}
                  </div>
                  {s.genres && s.genres.length > 0 && (
                    <div className="mt-1.5 flex flex-wrap gap-1 overflow-hidden">
                      {s.genres.slice(0, 3).map((g) => (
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
      )}
    </div>
  )
}
