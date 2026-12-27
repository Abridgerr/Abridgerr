import { useEffect, useRef, useState } from 'react'
import {
  AlertTriangle,
  ArrowUp,
  CheckCircle2,
  Clock,
  Cpu,
  Film,
  HardDrive,
  Languages,
  Loader2,
  Play,
  RefreshCw,
  SlidersHorizontal,
  Sparkles,
  Subtitles,
  Trash2,
  Volume2,
  X,
  XCircle,
  Zap,
} from 'lucide-react'
import { api, artworkUrl, fmtBytes, fmtElapsed, fmtEta, fmtMinutes, studioCardUrl } from '../api'
import type { Job, Movie, ProbeResult, Speed } from '../types'
import { PosterImage } from './PosterImage'
import { RatingBadges } from './RatingBadges'
import { SpeedCards } from './SpeedSelector'
import { TimelineBar } from './TimelineBar'

const ENCODE_STEPS = [
  { key: 'probing', label: 'Probe' },
  { key: 'subtitles', label: 'Subtitles' },
  { key: 'encoding', label: 'Encode' },
  { key: 'fitting_audio', label: 'Audio' },
  { key: 'concatenating', label: 'Mux' },
]

function encodeStepIdx(phase: string): number {
  if (phase === 'probing') return 0
  if (['counting_subs', 'extracting_subs', 'ocring_subs'].includes(phase)) return 1
  if (phase === 'encoding') return 2
  if (phase === 'fitting_audio') return 3
  if (['remapping_subs', 'concatenating', 'muxing', 'completed'].includes(phase)) return 4
  return 0
}

interface Props {
  tmdbId: number | null
  activeJobs?: Job[]
  queuedJobs?: Job[]
  refreshTick?: number
  onClose: () => void
  onChanged: () => void
  toast: (msg: string, kind?: 'ok' | 'err') => void
}

export function MovieDrawer({
  tmdbId,
  activeJobs = [],
  queuedJobs = [],
  refreshTick = 0,
  onClose,
  onChanged,
  toast,
}: Props) {
  const [movie, setMovie] = useState<Movie | null>(null)
  const [jobs, setJobs] = useState<Job[]>([])
  const [probe, setProbe] = useState<ProbeResult | null>(null)
  const [cachedSpeeds, setCachedSpeeds] = useState<Speed[]>([])
  const [loading, setLoading] = useState(false)
  const [analyzing, setAnalyzing] = useState(false)
  const [refreshingMl, setRefreshingMl] = useState(false)
  const [saving, setSaving] = useState(false)
  const [langInput, setLangInput] = useState('')
  const [pendingSpeed, setPendingSpeed] = useState<Speed | null>(null)
  const [studioLoading, setStudioLoading] = useState(false)
  const [studioLoaded, setStudioLoaded] = useState(false)
  const [studioError, setStudioError] = useState(false)
  const [studioBust, setStudioBust] = useState(0)
  const [studioLightbox, setStudioLightbox] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [confirmReabridge, setConfirmReabridge] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const deletingRef = useRef(false)
  const autoCapturedRef = useRef<number | null>(null)

  useEffect(() => {
    setPendingSpeed(null)
    setStudioLoading(false)
    setStudioLoaded(false)
    setStudioError(false)
    setStudioBust(0)
    setStudioLightbox(false)
    setConfirmDelete(false)
    setConfirmReabridge(false)
    setDeleting(false)
    deletingRef.current = false
    autoCapturedRef.current = null
    if (tmdbId == null) {
      setMovie(null)
      setJobs([])
      setProbe(null)
      setCachedSpeeds([])
    }
  }, [tmdbId])

  useEffect(() => {
    if (tmdbId == null || deletingRef.current) return
    let active = true
    if (!movie || movie.tmdb_id !== tmdbId) setLoading(true)
    api
      .getMovie(tmdbId)
      .then((res) => {
        if (!active || deletingRef.current) return
        setMovie(res.movie)
        setJobs(res.jobs)
        setProbe(res.probe)
        setCachedSpeeds(res.cached_speeds || [])
        setLangInput(res.movie.lang_override || '')
      })
      .catch((e) => {
        if (!active || deletingRef.current) return
        toast(e.message, 'err')
      })
      .finally(() => active && setLoading(false))
    return () => {
      active = false
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tmdbId, refreshTick, toast])

  useEffect(() => {
    if (tmdbId != null && movie && movie.tmdb_id === tmdbId) {
      document.title = `${movie.title} — Abridgerr`
      return () => {
        document.title = 'Abridgerr'
      }
    }
    document.title = 'Abridgerr'
  }, [tmdbId, movie])

  useEffect(() => {
    if (tmdbId == null) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' || e.key === 'BrowserBack') {
        e.preventDefault()
        if (confirmDelete) {
          if (!deleting) setConfirmDelete(false)
        } else if (confirmReabridge) {
          if (!saving) setConfirmReabridge(false)
        } else if (studioLightbox) {
          setStudioLightbox(false)
        } else {
          onClose()
        }
        return
      }
      if (e.key === 'Backspace' && !e.metaKey && !e.ctrlKey && !e.altKey) {
        const el = document.activeElement as HTMLElement | null
        const tag = el?.tagName
        if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el?.isContentEditable) {
          return
        }
        e.preventDefault()
        if (confirmDelete) {
          if (!deleting) setConfirmDelete(false)
        } else if (confirmReabridge) {
          if (!saving) setConfirmReabridge(false)
        } else if (studioLightbox) {
          setStudioLightbox(false)
        } else {
          onClose()
        }
      }
    }
    window.addEventListener('keydown', onKey)

    const prevOverflow = document.body.style.overflow
    const prevPaddingRight = document.body.style.paddingRight
    const scrollbarWidth = window.innerWidth - document.documentElement.clientWidth
    document.body.style.overflow = 'hidden'
    if (scrollbarWidth > 0) {
      document.body.style.paddingRight = `${scrollbarWidth}px`
    }

    return () => {
      window.removeEventListener('keydown', onKey)
      document.body.style.overflow = prevOverflow
      document.body.style.paddingRight = prevPaddingRight
    }
  }, [tmdbId, onClose, studioLightbox, confirmDelete, deleting, confirmReabridge, saving])

  // Lazily capture opening studio card on first drawer view if not captured yet
  useEffect(() => {
    if (!movie || tmdbId == null || movie.tmdb_id !== tmdbId) return
    if (movie.studio_card_ts != null || !movie.source_present) return
    if (autoCapturedRef.current === tmdbId) return
    autoCapturedRef.current = tmdbId
    let active = true
    setStudioLoading(true)
    setStudioError(false)
    api
      .captureStudioCard(tmdbId)
      .then((res) => {
        if (!active) return
        setMovie(res.movie)
        setStudioBust((b) => b + 1)
      })
      .catch(() => {
        if (active) setStudioError(true)
      })
      .finally(() => active && setStudioLoading(false))
    return () => {
      active = false
    }
  }, [movie, tmdbId])

  if (tmdbId == null) return null

  const patchMovie = async (patch: Record<string, unknown>, msg?: string) => {
    setSaving(true)
    try {
      const res = await api.updateMovie(tmdbId, patch)
      setMovie(res.movie)
      if (res.cached_speeds) setCachedSpeeds(res.cached_speeds)
      if (msg) toast(res.swapped ? `Switched instantly to ${res.movie.speed}` : msg)
      onChanged()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    } finally {
      setSaving(false)
    }
  }

  const handleAnalyze = async () => {
    setAnalyzing(true)
    try {
      const res = await api.analyzeMovie(tmdbId)
      if (res.job) {
        setJobs((prev) => [res.job!, ...prev.filter((j) => j.id !== res.job!.id)])
      }
      toast('Queued analysis task (see Activity)')
      onChanged()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    } finally {
      setAnalyzing(false)
    }
  }

  const activeEncode = activeJobs.find(
    (j) => j.media_type === 'movie' && j.media_key === String(tmdbId) && j.job_type !== 'analyze'
  )
  const queuedEncodeIdx = queuedJobs.findIndex(
    (j) => j.media_type === 'movie' && j.media_key === String(tmdbId) && j.job_type !== 'analyze'
  )
  const queuedEncode = queuedEncodeIdx >= 0 ? queuedJobs[queuedEncodeIdx] : null
  const activeAnalyze = activeJobs.find(
    (j) => j.media_type === 'movie' && j.media_key === String(tmdbId) && j.job_type === 'analyze'
  )

  const analyzePending =
    Boolean(activeAnalyze) ||
    queuedJobs.some(
      (j) => j.media_type === 'movie' && j.media_key === String(tmdbId) && j.job_type === 'analyze'
    ) ||
    jobs.some((j) => j.job_type === 'analyze' && (j.status === 'queued' || j.status === 'encoding'))

  const handleCancelJob = async (jobId: number) => {
    try {
      await api.cancelJob(jobId)
      toast('Job cancelled')
      onChanged()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    }
  }

  const handlePrioritizeJob = async (jobId: number) => {
    try {
      await api.prioritizeJob(jobId)
      toast('Moved to top of queue')
      onChanged()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    }
  }

  const handleReabridge = async () => {
    setSaving(true)
    try {
      const res = await api.reabridgeMovie(tmdbId)
      setMovie(res.movie)
      setCachedSpeeds(res.cached_speeds || [])
      setConfirmReabridge(false)
      toast('Deleted cached versions & queued fresh re-abridge')
      onChanged()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    } finally {
      setSaving(false)
    }
  }

  const handleRefreshMl = async () => {
    setRefreshingMl(true)
    try {
      const res = await api.refreshMovieMovieLens(tmdbId)
      setMovie(res.movie)
      toast('Refreshed ratings')
      onChanged()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    } finally {
      setRefreshingMl(false)
    }
  }

  const handleCaptureStudio = async () => {
    setStudioLoading(true)
    setStudioLoaded(false)
    setStudioError(false)
    try {
      const res = await api.captureStudioCard(tmdbId)
      setMovie(res.movie)
      setStudioBust((b) => b + 1)
    } catch (e: unknown) {
      setStudioError(true)
      toast((e as Error).message, 'err')
    } finally {
      setStudioLoading(false)
    }
  }

  const handleDeleteMovie = async () => {
    deletingRef.current = true
    setDeleting(true)
    try {
      const res = await api.deleteMovie(tmdbId)
      setConfirmDelete(false)
      toast(`Deleted & blocked "${res.title}" in Radarr`)
      onClose()
      onChanged()
    } catch (e: unknown) {
      deletingRef.current = false
      toast((e as Error).message, 'err')
    } finally {
      setDeleting(false)
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end overscroll-none bg-black/70 backdrop-blur-sm"
      onClick={onClose}
    >
      <div
        className="relative flex h-full w-full max-w-2xl flex-col overflow-hidden border-l border-white/10 bg-[#0c1017] shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <button
          type="button"
          onClick={onClose}
          className="absolute right-4 top-4 z-20 rounded-full border border-white/15 bg-black/60 p-2 text-slate-300 backdrop-blur hover:bg-black/80 hover:text-white"
        >
          <X className="h-4 w-4" />
        </button>

        <div className="flex min-h-0 flex-1 flex-col overflow-y-auto overscroll-contain">
        {loading || !movie || movie.tmdb_id !== tmdbId ? (
          <div className="flex flex-1 items-center justify-center">
            <Loader2 className="h-7 w-7 animate-spin text-[#2FBF71]" />
          </div>
        ) : (
          <div key={movie.tmdb_id} className="flex flex-col">
            {/* Cinematic Fanart Backdrop Hero */}
            <div className="relative h-56 shrink-0 overflow-hidden bg-slate-900">
              <img
                key={`fanart-${movie.tmdb_id}`}
                src={artworkUrl('radarr', movie.source_id, 'fanart')}
                alt=""
                onError={(e) => {
                  ;(e.currentTarget as HTMLImageElement).style.display = 'none'
                }}
                className="h-full w-full object-cover opacity-45"
              />
              <div className="absolute inset-0 bg-gradient-to-t from-[#0c1017] via-[#0c1017]/65 to-transparent" />
              <div className="absolute bottom-4 left-6 right-14 flex items-end gap-4">
                <PosterImage
                  key={`poster-${movie.tmdb_id}`}
                  src={artworkUrl('radarr', movie.source_id, 'poster')}
                  alt={movie.title}
                  className="h-32 w-22 shrink-0 rounded-xl border border-white/15 shadow-xl"
                />
                <div className="min-w-0 flex-1 pb-0.5">
                  <h2 className="truncate text-2xl font-bold tracking-tight text-white">
                    {movie.title}
                  </h2>
                  <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-slate-300">
                    {movie.year > 0 && <span>{movie.year}</span>}
                    {movie.digital_release && (
                      <span className="font-mono text-[11px] text-slate-400">
                        Digital {movie.digital_release.slice(0, 10)}
                      </span>
                    )}
                    {movie.runtime_min > 0 && (
                      <span className="inline-flex items-center gap-1">
                        <Clock className="h-3 w-3 text-slate-400" />
                        {fmtMinutes(movie.runtime_min)}
                      </span>
                    )}
                    {movie.source_quality && (
                      <span className="rounded bg-white/10 px-1.5 py-0.5 font-mono text-[10px] text-slate-200">
                        {movie.source_quality}
                      </span>
                    )}
                    {movie.original_language && (
                      <span className="rounded bg-white/10 px-1.5 py-0.5 font-mono text-[10px] uppercase text-slate-300">
                        {movie.original_language}
                      </span>
                    )}
                  </div>
                </div>
              </div>
            </div>

            <div className="space-y-6 p-6">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <RatingBadges
                    title={movie.title}
                    imdbId={movie.imdb_id}
                    imdbRating={movie.imdb_rating}
                    imdbVotes={movie.imdb_votes}
                    rtCritics={movie.rt_critics}
                    rtAudience={movie.rt_audience}
                    rtCertified={movie.rt_certified}
                    rtUrl={movie.rt_url}
                    mlMovieId={movie.ml_movie_id}
                    mlPrediction={movie.ml_prediction}
                    mlUserRating={movie.ml_user_rating}
                    mlNumRatings={movie.ml_num_ratings}
                    variant="drawer"
                  />
                  <button
                    type="button"
                    disabled={refreshingMl}
                    onClick={handleRefreshMl}
                    title="Refresh MovieLens & Rotten Tomatoes ratings"
                    className="rounded-full border border-white/10 bg-white/5 p-1.5 text-slate-400 transition hover:border-[#2FBF71]/50 hover:text-white disabled:opacity-40"
                  >
                    <RefreshCw className={`h-3 w-3 ${refreshingMl ? 'animate-spin' : ''}`} />
                  </button>
                </div>
                {movie.genres && movie.genres.length > 0 && (
                  <div className="flex flex-wrap gap-1.5">
                    {movie.genres.map((g) => (
                      <span
                        key={g}
                        className="rounded-full border border-white/10 bg-white/[0.04] px-2.5 py-0.5 text-xs font-medium text-slate-300"
                      >
                        {g}
                      </span>
                    ))}
                  </div>
                )}
              </div>

              {/* Overview + Opening Studio Logo Card */}
              {(movie.overview || movie.studio || movie.source_present || movie.studio_card_ts != null) && (
                <div className="flex flex-col gap-4 sm:flex-row sm:items-start">
                  <div className="min-w-0 flex-1 space-y-2">
                    {movie.overview && (
                      <p className="text-sm leading-relaxed text-slate-400">{movie.overview}</p>
                    )}
                    {movie.studio && (
                      <div className="text-[11px] text-slate-500">
                        Metadata studio: <span className="text-slate-400">{movie.studio}</span>
                      </div>
                    )}
                  </div>

                  {(movie.studio_card_ts != null || movie.source_present) && (
                    <div className="w-full shrink-0 sm:w-52">
                      <div className="relative aspect-video overflow-hidden rounded-xl border border-white/10 bg-black shadow-lg">
                        {movie.studio_card_ts != null && !studioError ? (
                          <>
                            {!studioLoaded && (
                              <div className="absolute inset-0 animate-pulse bg-gradient-to-br from-slate-800/60 to-black" />
                            )}
                            <img
                              key={`studio-${movie.tmdb_id}-${studioBust}`}
                              src={studioCardUrl(movie.tmdb_id, movie.studio_card_ts, studioBust)}
                              alt="Opening studio logo"
                              onClick={() => setStudioLightbox(true)}
                              onLoad={() => setStudioLoaded(true)}
                              onError={() => setStudioError(true)}
                              className={`h-full w-full cursor-zoom-in object-contain transition-opacity duration-200 ${
                                studioLoaded ? 'opacity-100' : 'opacity-0'
                              }`}
                            />
                          </>
                        ) : studioLoading ? (
                          <div className="flex h-full w-full flex-col items-center justify-center gap-1.5 bg-white/[0.02] text-[11px] text-slate-500">
                            <Loader2 className="h-4 w-4 animate-spin text-[#2FBF71]" />
                            <span>Detecting studio…</span>
                          </div>
                        ) : (
                          <button
                            type="button"
                            onClick={() => handleCaptureStudio()}
                            className="flex h-full w-full flex-col items-center justify-center gap-1.5 bg-white/[0.02] text-[11px] text-slate-400 transition hover:bg-white/[0.05] hover:text-white"
                          >
                            <Film className="h-4 w-4 text-slate-500" />
                            <span>Capture studio logo</span>
                          </button>
                        )}
                      </div>
                    </div>
                  )}
                </div>
              )}

              {/* Live Encoding Progress Card */}
              {activeEncode && (
                <div className="space-y-3 rounded-xl border border-[#2FBF71]/40 bg-gradient-to-br from-[#101c16] via-[#0e151d] to-[#0e151d] p-4 shadow-[0_0_30px_-12px_rgba(47,191,113,0.45)]">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2 text-xs">
                      <span className="inline-flex items-center gap-1.5 rounded-full bg-[#2FBF71]/20 px-2.5 py-0.5 font-semibold text-[#5eeaa0]">
                        <Loader2 className="h-3 w-3 animate-spin" />
                        Encoding ({activeEncode.speed.toUpperCase()})
                      </span>
                      {activeEncode.encoder_used && (
                        <span className="inline-flex items-center gap-1 rounded-full border border-white/10 bg-white/5 px-2 py-0.5 font-mono text-[10px] uppercase text-slate-300">
                          <Cpu className="h-3 w-3" />
                          {activeEncode.encoder_used}
                        </span>
                      )}
                    </div>
                    <button
                      type="button"
                      onClick={() => handleCancelJob(activeEncode.id)}
                      className="inline-flex items-center gap-1 rounded-lg border border-rose-500/30 bg-rose-500/10 px-2 py-1 text-[11px] font-medium text-rose-200 transition hover:bg-rose-500/20"
                    >
                      <XCircle className="h-3 w-3" />
                      Cancel
                    </button>
                  </div>

                  {/* Phase Stepper */}
                  <div className="grid grid-cols-5 gap-1.5">
                    {ENCODE_STEPS.map((st, idx) => {
                      const cur = encodeStepIdx(activeEncode.phase)
                      const done = idx < cur
                      const current = idx === cur
                      return (
                        <div key={st.key} className="space-y-1">
                          <div
                            className={`h-1.5 rounded-full transition-all ${
                              done
                                ? 'bg-[#2FBF71]'
                                : current
                                  ? 'bg-sky-400 animate-pulse'
                                  : 'bg-white/10'
                            }`}
                          />
                          <div
                            className={`text-[10px] font-medium ${
                              current ? 'text-white' : done ? 'text-[#5eeaa0]' : 'text-slate-500'
                            }`}
                          >
                            {st.label}
                          </div>
                        </div>
                      )
                    })}
                  </div>

                  {/* Segments, ETA & Progress Bar */}
                  <div>
                    <div className="mb-1.5 flex items-center justify-between font-mono text-xs">
                      <span className="text-slate-300">
                        {activeEncode.segments_total > 0
                          ? `Segment ${activeEncode.segments_done} / ${activeEncode.segments_total}`
                          : activeEncode.phase.replace(/_/g, ' ')}
                      </span>
                      <div className="flex items-center gap-3">
                        <span className="text-slate-400">{fmtEta(activeEncode.eta_seconds)}</span>
                        <span className="font-bold text-[#5eeaa0]">
                          {activeEncode.percentage.toFixed(1)}%
                        </span>
                      </div>
                    </div>
                    <div className="relative h-2 w-full overflow-hidden rounded-full bg-black/50">
                      <div
                        className="relative h-full rounded-full bg-gradient-to-r from-[#2FBF71] to-emerald-300 transition-all duration-300"
                        style={{ width: `${Math.min(100, Math.max(2, activeEncode.percentage))}%` }}
                      >
                        <div className="animate-shimmer absolute inset-0 w-1/2 bg-gradient-to-r from-transparent via-white/30 to-transparent" />
                      </div>
                    </div>
                  </div>
                </div>
              )}

              {/* Queued Encode Banner */}
              {!activeEncode && queuedEncode && (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-400/35 bg-amber-500/10 px-4 py-3 text-xs">
                  <div className="flex items-center gap-2 text-amber-200">
                    <Clock className="h-4 w-4 shrink-0 text-amber-300" />
                    <span>
                      Queued for <span className="font-semibold uppercase">{queuedEncode.speed}</span>{' '}
                      encode
                    </span>
                    <span className="font-mono text-amber-300/80">
                      · #{queuedEncodeIdx + 1} in queue
                    </span>
                  </div>
                  <div className="flex items-center gap-1.5">
                    {queuedEncodeIdx > 0 && (
                      <button
                        type="button"
                        onClick={() => handlePrioritizeJob(queuedEncode.id)}
                        className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-[11px] text-slate-200 hover:border-[#2FBF71]/50 hover:text-[#5eeaa0]"
                      >
                        <ArrowUp className="h-3 w-3" />
                        Prioritize
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => handleCancelJob(queuedEncode.id)}
                      className="inline-flex items-center gap-1 rounded-lg border border-rose-500/30 bg-rose-500/10 px-2 py-1 text-[11px] text-rose-200 hover:bg-rose-500/20"
                    >
                      <XCircle className="h-3 w-3" />
                      Cancel
                    </button>
                  </div>
                </div>
              )}

              {/* Active Analysis Banner */}
              {activeAnalyze && (
                <div className="space-y-2 rounded-xl border border-sky-400/35 bg-sky-500/10 px-4 py-3 text-xs">
                  <div className="flex items-center justify-between">
                    <span className="inline-flex items-center gap-1.5 font-semibold text-sky-200">
                      <Loader2 className="h-3.5 w-3.5 animate-spin text-sky-300" />
                      Analyzing ({activeAnalyze.phase.replace(/_/g, ' ')})
                    </span>
                    <span className="font-mono font-semibold text-sky-200">
                      {activeAnalyze.percentage.toFixed(0)}%
                    </span>
                  </div>
                  <div className="h-1.5 w-full overflow-hidden rounded-full bg-black/40">
                    <div
                      className="h-full rounded-full bg-sky-400 transition-all duration-300"
                      style={{ width: `${Math.min(100, Math.max(4, activeAnalyze.percentage))}%` }}
                    />
                  </div>
                </div>
              )}

              {/* Current Status Banner */}
              {movie.status === 'failed' && movie.last_error && (
                <div className="flex items-start gap-3 rounded-xl border border-rose-500/30 bg-rose-500/10 p-3.5 text-sm text-rose-200">
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
                  <div className="min-w-0 flex-1">
                    <div className="font-semibold">Last encode failed</div>
                    <p className="mt-0.5 break-words font-mono text-xs text-rose-200/80">
                      {movie.last_error}
                    </p>
                  </div>
                </div>
              )}

              {movie.status === 'completed' && (
                <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#2FBF71]/25 bg-[#2FBF71]/[0.07] px-4 py-3 text-xs">
                  <div className="flex items-center gap-2.5 text-[#5eeaa0]">
                    <CheckCircle2 className="h-4 w-4 shrink-0" />
                    <span className="font-semibold">
                      Abridged ({movie.output_speed.toUpperCase()})
                    </span>
                    {movie.saved_min != null && movie.saved_min > 0 && (
                      <span className="text-slate-300">
                        · {fmtMinutes(movie.runtime_min)} →{' '}
                        {fmtMinutes(movie.runtime_min - movie.saved_min)} (saves{' '}
                        {fmtMinutes(movie.saved_min)})
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5 font-mono text-slate-400">
                    <HardDrive className="h-3.5 w-3.5" />
                    {fmtBytes(movie.source_size)} → {fmtBytes(movie.output_size)}
                  </div>
                </div>
              )}

              {/* 4-Way Speed Selector */}
              <div>
                <div className="mb-2.5 flex items-center justify-between">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                    Speed Profile
                  </h3>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={analyzing || analyzePending}
                      onClick={handleAnalyze}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/[0.04] px-2.5 py-1 text-xs font-medium text-slate-200 transition hover:border-[#2FBF71]/50 hover:bg-[#2FBF71]/10 hover:text-white disabled:opacity-50"
                    >
                      {analyzing || analyzePending ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin text-sky-400" />
                      ) : (
                        <Sparkles className="h-3.5 w-3.5 text-[#2FBF71]" />
                      )}
                      {analyzePending
                        ? 'Analyzing in queue…'
                        : probe
                          ? 'Re-analyze'
                          : 'Analyze Tracks & Preview'}
                    </button>
                    {movie.speed !== 'off' && movie.speed !== 'original' && (
                      <button
                        type="button"
                        disabled={saving || deleting}
                        onClick={() => setConfirmReabridge(true)}
                        title="Re-encode from scratch and delete all cached speed versions"
                        className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/[0.04] px-2.5 py-1 text-xs font-medium text-slate-200 transition hover:border-white/25 hover:bg-white/10 disabled:opacity-50"
                      >
                        <RefreshCw className="h-3.5 w-3.5" />
                        Re-abridge
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={saving || deleting}
                      onClick={() => setConfirmDelete(true)}
                      title="Delete movie & files in Radarr and block future imports"
                      className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/25 bg-rose-500/[0.08] px-2.5 py-1 text-xs font-medium text-rose-300 transition hover:border-rose-500/50 hover:bg-rose-500/20 hover:text-rose-100 disabled:opacity-50"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                      Delete
                    </button>
                  </div>
                </div>
                <SpeedCards
                  value={pendingSpeed ?? movie.speed}
                  savedValue={movie.speed}
                  cachedSpeeds={cachedSpeeds}
                  runtimeMin={movie.runtime_min}
                  runtimes={movie.runtimes || probe?.runtimes || null}
                  disabled={saving}
                  onChange={(sp: Speed) => setPendingSpeed(sp === movie.speed ? null : sp)}
                />
                {pendingSpeed != null && pendingSpeed !== movie.speed && (() => {
                  const isOriginal = pendingSpeed === 'original'
                  const isCachedSwap = pendingSpeed !== 'off' && !isOriginal && cachedSpeeds.includes(pendingSpeed)
                  const isInstant = isOriginal || isCachedSwap
                  return (
                  <div className="mt-3 flex flex-wrap items-center justify-between gap-2.5 rounded-xl border border-white/10 bg-white/[0.03] px-3.5 py-2.5 text-xs sm:flex-nowrap">
                    <span className="min-w-0 flex-1 text-slate-300">
                      {pendingSpeed === 'off' ? (
                        <>
                          Switch to <span className="font-semibold text-white">Off</span>{' '}
                          <span className="text-slate-400">(removes output &amp; cached copies)</span>
                        </>
                      ) : isOriginal ? (
                        <>
                          Switch to <span className="font-semibold text-amber-200">Original (1×)</span>{' '}
                          <span className="text-slate-400">(instant hardlink, keeps cache)</span>
                        </>
                      ) : isCachedSwap ? (
                        <>
                          Switch to cached{' '}
                          <span className="font-semibold capitalize text-white">{pendingSpeed}</span>{' '}
                          <span className="text-slate-400">(instant swap, no re-encode)</span>
                        </>
                      ) : (
                        <>
                          Change speed to{' '}
                          <span className="font-semibold capitalize text-white">{pendingSpeed}</span>
                        </>
                      )}
                    </span>
                    <div className="ml-auto flex shrink-0 items-center gap-2">
                      <button
                        type="button"
                        disabled={saving}
                        onClick={() => setPendingSpeed(null)}
                        className="rounded-lg border border-white/10 bg-white/[0.04] px-2.5 py-1.5 font-medium text-slate-300 transition hover:bg-white/10 hover:text-white disabled:opacity-50"
                      >
                        Cancel
                      </button>
                      <button
                        type="button"
                        disabled={saving}
                        onClick={async () => {
                          const target = pendingSpeed
                          await patchMovie(
                            { speed: target },
                            target === 'off'
                              ? 'Removed output & skipped movie'
                              : target === 'original'
                                ? 'Switched to Original (1× hardlink)'
                                : `Queued ${target} encode`
                          )
                          setPendingSpeed(null)
                        }}
                        className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-semibold transition disabled:opacity-50 ${
                          pendingSpeed === 'off'
                            ? 'bg-rose-500/20 text-rose-200 ring-1 ring-rose-500/40 hover:bg-rose-500/30'
                            : isOriginal
                              ? 'bg-amber-500 text-slate-950 shadow-[0_0_20px_-4px_rgba(245,158,11,0.6)] hover:bg-amber-400'
                              : 'bg-[#2FBF71] text-[#06130c] shadow-[0_0_20px_-4px_rgba(47,191,113,0.6)] hover:bg-[#3ad17f]'
                        }`}
                      >
                        {saving ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : pendingSpeed === 'off' ? (
                          <Trash2 className="h-3.5 w-3.5" />
                        ) : isInstant ? (
                          <Zap className="h-3.5 w-3.5 fill-current" />
                        ) : (
                          <Play className="h-3.5 w-3.5 fill-current" />
                        )}
                        {pendingSpeed === 'off'
                          ? 'Apply Off'
                          : isInstant
                            ? 'Switch Instantly'
                            : 'Start Encoding'}
                      </button>
                    </div>
                  </div>
                  )
                })()}
              </div>

              {/* Dialog vs Fast-Forward Timeline & Sequence Busyness Charts */}
              {((movie.timeline && movie.timeline.length > 0) || probe?.activity) && (
                <TimelineBar
                  bins={movie.timeline || probe?.timeline || []}
                  dialogPct={movie.dialog_pct ?? probe?.dialog_pct ?? null}
                  durationMin={movie.runtime_min}
                  activity={probe?.activity ?? null}
                />
              )}

              {probe?.note && (
                <div className="rounded-lg border border-white/10 bg-white/[0.03] px-3 py-2 text-xs text-slate-400">
                  {probe.note}
                </div>
              )}

              {/* Track & Language Overrides */}
              <div className="rounded-xl border border-white/[0.08] bg-white/[0.02] p-4">
                <div className="mb-3 flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
                  <SlidersHorizontal className="h-3.5 w-3.5" />
                  Tracks & Subtitle Overrides
                </div>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  {/* Language override */}
                  <div>
                    <label className="mb-1 flex items-center gap-1.5 text-xs text-slate-400">
                      <Languages className="h-3.5 w-3.5" />
                      Language Override (ISO code)
                    </label>
                    <div className="flex gap-1.5">
                      <input
                        type="text"
                        value={langInput}
                        onChange={(e) => setLangInput(e.target.value)}
                        placeholder={movie.original_language || 'e.g. eng, spa'}
                        className="w-full rounded-lg border border-white/10 bg-[#080b10] px-2.5 py-1.5 font-mono text-xs text-white placeholder-slate-600 focus:border-[#2FBF71] focus:outline-none"
                      />
                      <button
                        type="button"
                        disabled={saving}
                        onClick={() =>
                          patchMovie(
                            { lang_override: langInput.trim() || null },
                            'Updated language override'
                          )
                        }
                        className="rounded-lg border border-white/10 bg-white/5 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-white/10"
                      >
                        Save
                      </button>
                    </div>
                  </div>

                  {/* Subtitle mode */}
                  <div className="flex flex-col justify-center gap-2 pt-1">
                    <label className="flex cursor-pointer items-center justify-between text-xs text-slate-300">
                      <span>Embed soft subtitles</span>
                      <input
                        type="checkbox"
                        checked={movie.embed_subs ?? true}
                        onChange={(e) =>
                          patchMovie({ embed_subs: e.target.checked }, 'Updated subtitle embedding')
                        }
                        className="h-4 w-4 accent-[#2FBF71]"
                      />
                    </label>
                    <label className="flex cursor-pointer items-center justify-between text-xs text-slate-300">
                      <span>Burn subtitles into video</span>
                      <input
                        type="checkbox"
                        checked={movie.burn_subs ?? false}
                        onChange={(e) =>
                          patchMovie({ burn_subs: e.target.checked }, 'Updated burn-in setting')
                        }
                        className="h-4 w-4 accent-[#2FBF71]"
                      />
                    </label>
                  </div>

                  {/* Probed Audio Track Dropdown */}
                  {probe && probe.audio_tracks.length > 0 && (
                    <div>
                      <label className="mb-1 flex items-center gap-1.5 text-xs text-slate-400">
                        <Volume2 className="h-3.5 w-3.5" />
                        Audio Track
                      </label>
                      <select
                        value={movie.audio_track ?? ''}
                        onChange={(e) =>
                          patchMovie(
                            { audio_track: e.target.value === '' ? null : Number(e.target.value) },
                            'Updated audio track'
                          )
                        }
                        className="w-full rounded-lg border border-white/10 bg-[#080b10] px-2.5 py-1.5 text-xs text-white focus:border-[#2FBF71] focus:outline-none"
                      >
                        <option value="">Auto (match language)</option>
                        {probe.audio_tracks.map((t, idx) => (
                          <option key={t.abs_index} value={idx}>
                            [{idx}] {t.lang.toUpperCase()} · {t.codec_name} {t.channels}ch
                            {t.title ? ` — ${t.title}` : ''}
                          </option>
                        ))}
                      </select>
                    </div>
                  )}

                  {/* Probed Subtitle Track Dropdown */}
                  {probe && probe.subtitle_tracks.length > 0 && (
                    <div>
                      <label className="mb-1 flex items-center gap-1.5 text-xs text-slate-400">
                        <Subtitles className="h-3.5 w-3.5" />
                        Subtitle Track
                      </label>
                      <select
                        value={movie.sub_track ?? ''}
                        onChange={(e) =>
                          patchMovie(
                            { sub_track: e.target.value === '' ? null : Number(e.target.value) },
                            'Updated subtitle track'
                          )
                        }
                        className="w-full rounded-lg border border-white/10 bg-[#080b10] px-2.5 py-1.5 text-xs text-white focus:border-[#2FBF71] focus:outline-none"
                      >
                        <option value="">Auto (best non-forced)</option>
                        {probe.subtitle_tracks.map((t, idx) => (
                          <option key={t.abs_index} value={idx}>
                            [{idx}] {t.lang.toUpperCase()} · {t.codec_name}
                            {!t.is_text ? ' (OCR)' : ''}
                            {t.forced ? ' [FORCED]' : ''}
                            {t.title ? ` — ${t.title}` : ''}
                          </option>
                        ))}
                      </select>
                    </div>
                  )}
                </div>
              </div>

              {/* File Paths */}
              <div className="space-y-1.5 rounded-xl border border-white/[0.06] bg-black/30 p-3.5 font-mono text-[11px] leading-relaxed text-slate-400">
                <div className="flex items-start gap-2">
                  <span className="shrink-0 text-slate-500">SRC</span>
                  <span className="min-w-0 break-all">{movie.source_path}</span>
                </div>
                {movie.output_path && (
                  <div className="flex items-start gap-2 text-[#5eeaa0]/90">
                    <span className="shrink-0 text-slate-500">OUT</span>
                    <span className="min-w-0 break-all">{movie.output_path}</span>
                  </div>
                )}
              </div>

              {/* Recent Task History */}
              {jobs.length > 0 && (
                <div>
                  <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
                    Task History
                  </h3>
                  <div className="space-y-2">
                    {jobs.slice(0, 5).map((j) => (
                      <div
                        key={j.id}
                        className="flex items-center justify-between rounded-lg border border-white/[0.07] bg-white/[0.02] px-3 py-2 text-xs"
                      >
                        <div className="flex items-center gap-2">
                          <span
                            className={`h-2 w-2 rounded-full ${
                              j.status === 'completed'
                                ? 'bg-[#2FBF71]'
                                : j.status === 'failed'
                                  ? 'bg-rose-500'
                                  : j.status === 'encoding'
                                    ? 'bg-sky-400 animate-pulse'
                                    : 'bg-slate-500'
                            }`}
                          />
                          <span className="font-medium capitalize text-slate-200">
                            {j.job_type === 'analyze' ? 'Analyze' : j.speed}
                          </span>
                          <span className="text-slate-500">
                            · {j.job_type === 'analyze' && j.status === 'encoding' ? 'analyzing' : j.status}
                          </span>
                          {j.job_type !== 'analyze' && j.encoder_used && (
                            <span className="rounded bg-white/5 px-1.5 py-0.5 font-mono text-[10px] uppercase text-slate-400">
                              {j.encoder_used}
                            </span>
                          )}
                        </div>
                        <span className="font-mono text-slate-400">
                          {fmtElapsed(j.started_at, j.finished_at)}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
        </div>
      </div>

      {/* Re-abridge Confirmation Dialog */}
      {confirmReabridge && movie && movie.tmdb_id === tmdbId && (
        <div
          className="fixed inset-0 z-[60] flex items-center justify-center bg-black/80 p-4 backdrop-blur-sm"
          onClick={(e) => {
            e.stopPropagation()
            if (!saving) setConfirmReabridge(false)
          }}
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
                  Re-abridge &ldquo;{movie.title}&rdquo;?
                </h3>
                <p className="mt-1 text-xs leading-relaxed text-slate-400">
                  This will re-encode the movie from scratch at{' '}
                  <span className="font-semibold capitalize text-white">{movie.speed}</span> speed
                  and permanently delete any cached speed versions.
                </p>
              </div>
            </div>

            <ul className="space-y-1.5 rounded-xl border border-white/[0.07] bg-white/[0.02] px-3.5 py-3 text-xs text-slate-300">
              <li className="flex items-center gap-2">
                <span className="h-1.5 w-1.5 rounded-full bg-amber-400" />
                {cachedSpeeds.length > 0
                  ? `Delete cached speed versions (${cachedSpeeds.map((s) => s.charAt(0).toUpperCase() + s.slice(1)).join(', ')})`
                  : 'Clear any hidden cached speed versions'}
              </li>
              <li className="flex items-center gap-2">
                <span className="h-1.5 w-1.5 rounded-full bg-amber-400" />
                Queue a fresh full encode using current codec &amp; quality settings
              </li>
            </ul>

            <div className="flex items-center justify-end gap-2 pt-1">
              <button
                type="button"
                disabled={saving}
                onClick={() => setConfirmReabridge(false)}
                className="rounded-lg border border-white/10 bg-white/[0.04] px-3.5 py-2 text-xs font-medium text-slate-300 transition hover:bg-white/10 hover:text-white disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={saving}
                onClick={handleReabridge}
                className="inline-flex items-center gap-1.5 rounded-lg bg-amber-500 px-4 py-2 text-xs font-semibold text-slate-950 shadow-lg shadow-amber-950/50 transition hover:bg-amber-400 disabled:opacity-50"
              >
                {saving ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <RefreshCw className="h-3.5 w-3.5" />
                )}
                {saving ? 'Queueing…' : 'Re-abridge'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Delete & Block Confirmation Dialog */}
      {confirmDelete && movie && movie.tmdb_id === tmdbId && (
        <div
          className="fixed inset-0 z-[60] flex items-center justify-center bg-black/80 p-4 backdrop-blur-sm"
          onClick={(e) => {
            e.stopPropagation()
            if (!deleting) setConfirmDelete(false)
          }}
        >
          <div
            className="w-full max-w-md space-y-4 rounded-2xl border border-rose-500/30 bg-[#0c1017] p-5 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start gap-3">
              <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-rose-500/30 bg-rose-500/15 text-rose-400">
                <Trash2 className="h-5 w-5" />
              </div>
              <div className="min-w-0 flex-1">
                <h3 className="text-base font-semibold text-white">
                  Delete &amp; block &ldquo;{movie.title}&rdquo;?
                </h3>
                <p className="mt-1 text-xs leading-relaxed text-slate-400">
                  This permanently deletes the movie and its files in Radarr and adds an import
                  exclusion so it won&rsquo;t be re-imported automatically.
                </p>
              </div>
            </div>

            <ul className="space-y-1.5 rounded-xl border border-white/[0.07] bg-white/[0.02] px-3.5 py-3 text-xs text-slate-300">
              <li className="flex items-center gap-2">
                <span className="h-1.5 w-1.5 rounded-full bg-rose-400" />
                Delete movie &amp; source files from Radarr
              </li>
              <li className="flex items-center gap-2">
                <span className="h-1.5 w-1.5 rounded-full bg-rose-400" />
                Add to Radarr Import Exclusions (block future imports)
              </li>
              <li className="flex items-center gap-2">
                <span className="h-1.5 w-1.5 rounded-full bg-rose-400" />
                Remove any abridged copy &amp; cancel queued jobs
              </li>
            </ul>

            <div className="flex items-center justify-end gap-2 pt-1">
              <button
                type="button"
                disabled={deleting}
                onClick={() => setConfirmDelete(false)}
                className="rounded-lg border border-white/10 bg-white/[0.04] px-3.5 py-2 text-xs font-medium text-slate-300 transition hover:bg-white/10 hover:text-white disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={deleting}
                onClick={handleDeleteMovie}
                className="inline-flex items-center gap-1.5 rounded-lg bg-rose-600 px-4 py-2 text-xs font-semibold text-white shadow-lg shadow-rose-950/50 transition hover:bg-rose-500 disabled:opacity-50"
              >
                {deleting ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Trash2 className="h-3.5 w-3.5" />
                )}
                {deleting ? 'Deleting…' : 'Delete & Block'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Expanded Studio Card Lightbox */}
      {studioLightbox && movie && movie.studio_card_ts != null && (
        <div
          className="fixed inset-0 z-[60] flex items-center justify-center bg-black/85 p-6 backdrop-blur-md"
          onClick={(e) => {
            e.stopPropagation()
            setStudioLightbox(false)
          }}
        >
          <div
            className="w-full max-w-2xl space-y-3 rounded-2xl border border-white/15 bg-[#0c1017] p-4 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-2">
              <div className="min-w-0">
                <div className="truncate text-sm font-semibold text-white">
                  {movie.title}
                </div>
                {movie.studio && (
                  <div className="text-xs text-slate-400">Metadata studio: {movie.studio}</div>
                )}
              </div>
              <button
                type="button"
                onClick={() => setStudioLightbox(false)}
                className="rounded-lg border border-white/10 bg-white/5 p-1.5 text-slate-300 hover:bg-white/10 hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="relative aspect-video overflow-hidden rounded-xl border border-white/10 bg-black">
              <img
                src={studioCardUrl(movie.tmdb_id, movie.studio_card_ts, studioBust)}
                alt="Opening studio logo"
                className="h-full w-full object-contain"
              />
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
