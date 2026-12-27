import { useCallback, useEffect, useRef, useState } from 'react'
import {
  AlertTriangle,
  ArrowUp,
  CheckCircle2,
  Cpu,
  Loader2,
  RotateCcw,
  Sparkles,
  Terminal,
  Trash2,
  X,
  XCircle,
} from 'lucide-react'
import { api, fmtBytes, fmtElapsed, fmtEta } from '../api'
import type { Job } from '../types'
import { PosterImage } from '../components/PosterImage'
import { SpeedBadge } from '../components/SpeedSelector'

const ENCODE_PHASE_STEPS = [
  { key: 'probing', label: 'Probe' },
  { key: 'subtitles', label: 'Subtitles' },
  { key: 'encoding', label: 'Encode' },
  { key: 'fitting_audio', label: 'Audio' },
  { key: 'concatenating', label: 'Mux' },
]

const ANALYZE_PHASE_STEPS = [
  { key: 'probing', label: 'Probe' },
  { key: 'extracting_subs', label: 'Subtitles' },
  { key: 'analyzing_activity', label: 'Activity' },
]

function encodePhaseIndex(phase: string): number {
  if (phase === 'probing') return 0
  if (['counting_subs', 'extracting_subs', 'ocring_subs'].includes(phase)) return 1
  if (phase === 'encoding') return 2
  if (phase === 'fitting_audio') return 3
  if (['remapping_subs', 'concatenating', 'muxing', 'completed'].includes(phase)) return 4
  return 0
}

function analyzePhaseIndex(phase: string): number {
  if (phase === 'probing') return 0
  if (['extracting_subs', 'ocring_subs'].includes(phase)) return 1
  if (['analyzing_activity', 'completed'].includes(phase)) return 2
  return 0
}

function AnalyzeBadge() {
  return (
    <span className="inline-flex items-center gap-1 rounded-full border border-sky-400/40 bg-sky-500/15 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-sky-200">
      <Sparkles className="h-3 w-3 text-sky-300" />
      Analyze
    </span>
  )
}

interface Props {
  activeJobs: Job[]
  queuedJobs: Job[]
  historyJobs: Job[]
  liveLogs: Record<number, string[]>
  onRefresh: () => void
  toast: (msg: string, kind?: 'ok' | 'err') => void
}

export function ActivityPage({
  activeJobs,
  queuedJobs,
  historyJobs,
  liveLogs,
  onRefresh,
  toast,
}: Props) {
  const [showLiveLogs, setShowLiveLogs] = useState(true)
  const [queueingAnalyze, setQueueingAnalyze] = useState(false)
  const [logModalJob, setLogModalJob] = useState<Job | null>(null)
  const [modalLines, setModalLines] = useState<string[]>([])
  const logBoxRef = useRef<HTMLDivElement>(null)

  const active = activeJobs[0] || null
  const activeLogLines = active ? liveLogs[active.id] || [] : []

  useEffect(() => {
    if (!logModalJob) return
    const prevOverflow = document.body.style.overflow
    const prevPaddingRight = document.body.style.paddingRight
    const scrollbarWidth = window.innerWidth - document.documentElement.clientWidth
    document.body.style.overflow = 'hidden'
    if (scrollbarWidth > 0) {
      document.body.style.paddingRight = `${scrollbarWidth}px`
    }
    return () => {
      document.body.style.overflow = prevOverflow
      document.body.style.paddingRight = prevPaddingRight
    }
  }, [logModalJob])

  useEffect(() => {
    if (showLiveLogs && logBoxRef.current) {
      logBoxRef.current.scrollTop = logBoxRef.current.scrollHeight
    }
  }, [activeLogLines.length, showLiveLogs])

  const openLogs = useCallback(
    async (job: Job) => {
      setLogModalJob(job)
      try {
        const res = await api.getJobLogs(job.id)
        setModalLines(res.lines)
      } catch (e: unknown) {
        toast((e as Error).message, 'err')
      }
    },
    [toast]
  )

  const handleCancel = async (id: number) => {
    try {
      await api.cancelJob(id)
      toast('Job cancelled')
      onRefresh()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    }
  }

  const handlePrioritize = async (id: number) => {
    try {
      await api.prioritizeJob(id)
      toast('Moved to top of queue')
      onRefresh()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    }
  }

  const handleRetry = async (id: number) => {
    try {
      await api.retryJob(id)
      toast('Job re-queued')
      onRefresh()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    }
  }

  const handleClearHistory = async () => {
    try {
      await api.clearHistory()
      toast('History cleared')
      onRefresh()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    }
  }

  const handleAnalyzeMissing = async () => {
    setQueueingAnalyze(true)
    try {
      const res = await api.analyzeMissingMovies(false)
      toast(
        res.queued > 0
          ? `Queued analysis for ${res.queued} movie(s)`
          : 'All movies are already analyzed'
      )
      onRefresh()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    } finally {
      setQueueingAnalyze(false)
    }
  }

  const activeIsAnalyze = active?.job_type === 'analyze'
  const activeSteps = activeIsAnalyze ? ANALYZE_PHASE_STEPS : ENCODE_PHASE_STEPS
  const activeStepIdx = active
    ? activeIsAnalyze
      ? analyzePhaseIndex(active.phase)
      : encodePhaseIndex(active.phase)
    : 0

  return (
    <div className="space-y-6">
      {/* Live Active Task Card */}
      {active ? (
        <div
          className={`overflow-hidden rounded-2xl border bg-gradient-to-br via-[#10151e] to-[#10151e] ${
            activeIsAnalyze
              ? 'border-sky-400/35 from-[#0e1624] shadow-[0_0_40px_-15px_rgba(56,189,248,0.35)]'
              : 'border-[#2FBF71]/35 from-[#101a16] shadow-[0_0_40px_-15px_rgba(47,191,113,0.4)]'
          }`}
        >
          <div className="flex flex-col gap-5 p-5 sm:flex-row">
            <PosterImage
              src={active.poster_url}
              alt={active.title}
              kind={active.media_type === 'episode' ? 'show' : 'movie'}
              className="h-36 w-24 shrink-0 rounded-xl border border-white/15 shadow-lg"
            />
            <div className="min-w-0 flex-1 space-y-3.5">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    {activeIsAnalyze ? (
                      <span className="inline-flex items-center gap-1.5 rounded-full bg-sky-500/20 px-2.5 py-0.5 text-[11px] font-semibold text-sky-200">
                        <Loader2 className="h-3 w-3 animate-spin" />
                        Now Analyzing
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1.5 rounded-full bg-[#2FBF71]/20 px-2.5 py-0.5 text-[11px] font-semibold text-[#5eeaa0]">
                        <Loader2 className="h-3 w-3 animate-spin" />
                        Now Abridging
                      </span>
                    )}
                    {activeIsAnalyze ? <AnalyzeBadge /> : <SpeedBadge speed={active.speed} compact />}
                    {!activeIsAnalyze && active.encoder_used && (
                      <span className="inline-flex items-center gap-1 rounded-full border border-white/10 bg-white/5 px-2 py-0.5 font-mono text-[10px] uppercase text-slate-300">
                        <Cpu className="h-3 w-3" />
                        {active.encoder_used}
                      </span>
                    )}
                  </div>
                  <h2 className="mt-1.5 truncate text-xl font-bold text-white">{active.title}</h2>
                  <p className="text-xs text-slate-400">{active.subtitle}</p>
                </div>

                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setShowLiveLogs((v) => !v)}
                    className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition ${
                      showLiveLogs
                        ? 'border-[#2FBF71]/40 bg-[#2FBF71]/15 text-[#5eeaa0]'
                        : 'border-white/10 bg-white/5 text-slate-300 hover:text-white'
                    }`}
                  >
                    <Terminal className="h-3.5 w-3.5" />
                    Logs
                  </button>
                  <button
                    type="button"
                    onClick={() => handleCancel(active.id)}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/30 bg-rose-500/10 px-2.5 py-1.5 text-xs font-medium text-rose-200 hover:bg-rose-500/20"
                  >
                    <XCircle className="h-3.5 w-3.5" />
                    Cancel
                  </button>
                </div>
              </div>

              {/* Phase Stepper */}
              <div className={`grid gap-1.5 ${activeIsAnalyze ? 'grid-cols-3' : 'grid-cols-5'}`}>
                {activeSteps.map((st, idx) => {
                  const done = idx < activeStepIdx
                  const current = idx === activeStepIdx
                  return (
                    <div key={st.key} className="space-y-1">
                      <div
                        className={`h-1.5 rounded-full transition-all ${
                          done
                            ? activeIsAnalyze
                              ? 'bg-sky-400'
                              : 'bg-[#2FBF71]'
                            : current
                              ? 'bg-sky-400 animate-pulse'
                              : 'bg-white/10'
                        }`}
                      />
                      <div
                        className={`text-[10px] font-medium ${
                          current
                            ? 'text-white'
                            : done
                              ? activeIsAnalyze
                                ? 'text-sky-300'
                                : 'text-[#5eeaa0]'
                              : 'text-slate-500'
                        }`}
                      >
                        {st.label}
                      </div>
                    </div>
                  )
                })}
              </div>

              {/* Progress Bar & Metrics */}
              <div>
                <div className="mb-1.5 flex items-center justify-between font-mono text-xs">
                  <span className="text-slate-300">
                    {active.segments_total > 0
                      ? `Segment ${active.segments_done} / ${active.segments_total}`
                      : active.phase.replace(/_/g, ' ')}
                  </span>
                  <div className="flex items-center gap-3">
                    {!activeIsAnalyze && (
                      <span className="text-slate-400">{fmtEta(active.eta_seconds)}</span>
                    )}
                    <span className={`font-bold ${activeIsAnalyze ? 'text-sky-300' : 'text-[#5eeaa0]'}`}>
                      {active.percentage.toFixed(1)}%
                    </span>
                  </div>
                </div>
                <div className="relative h-2.5 w-full overflow-hidden rounded-full bg-black/50">
                  <div
                    className={`relative h-full rounded-full bg-gradient-to-r transition-all duration-300 ${
                      activeIsAnalyze
                        ? 'from-sky-500 to-sky-300'
                        : 'from-[#2FBF71] to-emerald-300'
                    }`}
                    style={{ width: `${Math.min(100, Math.max(2, active.percentage))}%` }}
                  >
                    <div className="animate-shimmer absolute inset-0 w-1/2 bg-gradient-to-r from-transparent via-white/30 to-transparent" />
                  </div>
                </div>
              </div>
            </div>
          </div>

          {/* Live Streaming Terminal Logs */}
          {showLiveLogs && (
            <div
              ref={logBoxRef}
              className="max-h-52 overflow-y-auto border-t border-white/[0.08] bg-[#06080c] p-3.5 font-mono text-[11px] leading-relaxed text-slate-300"
            >
              {activeLogLines.length === 0 ? (
                <div className="text-slate-600">
                  {activeIsAnalyze ? 'Waiting for analyzer output…' : 'Waiting for abridge.py output…'}
                </div>
              ) : (
                activeLogLines.map((line, i) => (
                  <div
                    key={i}
                    className={
                      line.includes('[!]')
                        ? 'text-amber-300'
                        : line.includes('done (')
                          ? 'text-[#5eeaa0]/85'
                          : 'text-slate-400'
                    }
                  >
                    {line}
                  </div>
                ))
              )}
            </div>
          )}
        </div>
      ) : (
        <div className="flex items-center justify-between rounded-2xl border border-white/[0.07] bg-[#10151e]/80 px-5 py-4 text-sm text-slate-400">
          <div className="flex items-center gap-3">
            <span className="h-2.5 w-2.5 rounded-full bg-slate-600" />
            <span>Worker idle — no encode or analysis task currently running.</span>
          </div>
          <span className="font-mono text-xs text-slate-500">1 task at a time</span>
        </div>
      )}

      {/* Queued Jobs */}
      <section className="space-y-2.5">
        <div className="flex items-center justify-between">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
            Queue ({queuedJobs.length})
          </h3>
          <button
            type="button"
            disabled={queueingAnalyze}
            onClick={handleAnalyzeMissing}
            className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/[0.04] px-2.5 py-1 text-xs font-medium text-slate-300 transition hover:border-sky-400/50 hover:text-white disabled:opacity-50"
          >
            {queueingAnalyze ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin text-sky-300" />
            ) : (
              <Sparkles className="h-3.5 w-3.5 text-sky-300" />
            )}
            Analyze Missing Movies
          </button>
        </div>
        {queuedJobs.length === 0 ? (
          <div className="rounded-xl border border-dashed border-white/[0.08] py-8 text-center text-xs text-slate-500">
            Queue is empty
          </div>
        ) : (
          <div className="divide-y divide-white/[0.05] overflow-hidden rounded-2xl border border-white/[0.08] bg-[#10151e]/90">
            {queuedJobs.map((j, idx) => (
              <div
                key={j.id}
                className="flex items-center justify-between gap-3 px-4 py-3 text-sm"
              >
                <div className="flex min-w-0 items-center gap-3">
                  <span className="w-6 font-mono text-xs text-slate-500">#{idx + 1}</span>
                  <PosterImage
                    src={j.poster_url}
                    alt={j.title}
                    kind={j.media_type === 'episode' ? 'show' : 'movie'}
                    className="h-11 w-8 shrink-0 rounded-md"
                  />
                  <div className="min-w-0">
                    <div className="truncate font-medium text-slate-100">{j.title}</div>
                    <div className="text-xs text-slate-500">
                      {j.subtitle} · {fmtBytes(j.source_size)}
                    </div>
                  </div>
                </div>
                <div className="flex shrink-0 items-center gap-2">
                  {j.job_type === 'analyze' ? <AnalyzeBadge /> : <SpeedBadge speed={j.speed} compact />}
                  {idx > 0 && (
                    <button
                      type="button"
                      title="Move to top of queue"
                      onClick={() => handlePrioritize(j.id)}
                      className="rounded-lg border border-white/10 bg-white/5 p-1.5 text-slate-300 hover:border-[#2FBF71]/50 hover:text-[#5eeaa0]"
                    >
                      <ArrowUp className="h-3.5 w-3.5" />
                    </button>
                  )}
                  <button
                    type="button"
                    title="Remove from queue"
                    onClick={() => handleCancel(j.id)}
                    className="rounded-lg border border-white/10 bg-white/5 p-1.5 text-slate-400 hover:border-rose-500/40 hover:text-rose-300"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* History */}
      <section className="space-y-2.5">
        <div className="flex items-center justify-between">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
            History ({historyJobs.length})
          </h3>
          {historyJobs.length > 0 && (
            <button
              type="button"
              onClick={handleClearHistory}
              className="inline-flex items-center gap-1.5 text-xs text-slate-400 hover:text-rose-300"
            >
              <Trash2 className="h-3.5 w-3.5" />
              Clear history
            </button>
          )}
        </div>
        {historyJobs.length === 0 ? (
          <div className="rounded-xl border border-dashed border-white/[0.08] py-8 text-center text-xs text-slate-500">
            No completed jobs yet
          </div>
        ) : (
          <div className="divide-y divide-white/[0.05] overflow-hidden rounded-2xl border border-white/[0.08] bg-[#10151e]/90">
            {historyJobs.map((j) => (
              <div
                key={j.id}
                className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-xs"
              >
                <div className="flex min-w-0 flex-1 items-center gap-3">
                  {j.status === 'completed' ? (
                    <CheckCircle2 className="h-4 w-4 shrink-0 text-[#2FBF71]" />
                  ) : j.status === 'failed' ? (
                    <AlertTriangle className="h-4 w-4 shrink-0 text-rose-400" />
                  ) : (
                    <XCircle className="h-4 w-4 shrink-0 text-slate-500" />
                  )}
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span className="truncate text-sm font-medium text-slate-100">{j.title}</span>
                      {j.job_type === 'analyze' ? <AnalyzeBadge /> : <SpeedBadge speed={j.speed} compact />}
                      {j.job_type !== 'analyze' && j.encoder_used && (
                        <span className="rounded bg-white/5 px-1.5 py-0.5 font-mono text-[10px] uppercase text-slate-400">
                          {j.encoder_used}
                        </span>
                      )}
                    </div>
                    {j.status === 'failed' && j.error ? (
                      <div className="mt-0.5 truncate font-mono text-[11px] text-rose-300/90">
                        {j.error}
                      </div>
                    ) : j.job_type === 'analyze' ? (
                      <div className="mt-0.5 font-mono text-[11px] text-slate-500">
                        {j.summary || 'Analysis complete'} · {fmtElapsed(j.started_at, j.finished_at)}
                      </div>
                    ) : (
                      <div className="mt-0.5 font-mono text-[11px] text-slate-500">
                        {fmtBytes(j.source_size)} → {fmtBytes(j.output_size)} ·{' '}
                        {fmtElapsed(j.started_at, j.finished_at)}
                      </div>
                    )}
                  </div>
                </div>

                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => openLogs(j)}
                    className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/5 px-2.5 py-1 text-slate-300 hover:text-white"
                  >
                    <Terminal className="h-3.5 w-3.5" />
                    Log
                  </button>
                  {(j.status === 'failed' || j.status === 'cancelled') && (
                    <button
                      type="button"
                      onClick={() => handleRetry(j.id)}
                      className="inline-flex items-center gap-1 rounded-lg border border-[#2FBF71]/35 bg-[#2FBF71]/15 px-2.5 py-1 font-medium text-[#5eeaa0] hover:bg-[#2FBF71]/25"
                    >
                      <RotateCcw className="h-3.5 w-3.5" />
                      Retry
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Log Viewer Modal */}
      {logModalJob && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center overscroll-none bg-black/75 p-4 backdrop-blur-sm"
          onClick={() => setLogModalJob(null)}
        >
          <div
            className="flex max-h-[80vh] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-white/15 bg-[#0a0e14] shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-white/10 px-4 py-3">
              <div className="min-w-0">
                <div className="truncate text-sm font-semibold text-white">
                  Job #{logModalJob.id} — {logModalJob.title}
                </div>
                {logModalJob.summary && (
                  <div className="mt-0.5 break-all font-mono text-[11px] text-[#5eeaa0]">
                    {logModalJob.summary.split('\n').pop()}
                  </div>
                )}
              </div>
              <button
                type="button"
                onClick={() => setLogModalJob(null)}
                className="rounded-lg p-1.5 text-slate-400 hover:bg-white/10 hover:text-white"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="overflow-y-auto overscroll-contain p-4 font-mono text-[11px] leading-relaxed text-slate-300">
              {modalLines.length === 0 ? (
                <div className="text-slate-500">No logs recorded for this job.</div>
              ) : (
                modalLines.map((l, i) => (
                  <div key={i} className={l.includes('[!]') ? 'text-rose-300' : ''}>
                    {l}
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
