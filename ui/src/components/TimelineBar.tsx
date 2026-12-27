import { useState } from 'react'
import { fmtMinutes } from '../api'
import type { ActivityProfile } from '../types'

interface Props {
  bins: number[]
  dialogPct: number | null
  durationMin: number
  activity?: ActivityProfile | null
}

interface SignalSpec {
  key: 'combined' | 'audio_loudness' | 'audio_transients' | 'video_bitrate' | 'video_cuts'
  label: string
  subtitle: string
  values: number[]
  tag?: string | null
  barColor: (v: number) => string
}

export function TimelineBar({ bins, dialogPct, durationMin, activity }: Props) {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null)
  const [gapsOnly, setGapsOnly] = useState(true)

  const hasDialog = bins && bins.length > 0
  const hasActivity = Boolean(activity && activity.combined && activity.combined.length > 0)
  if (!hasDialog && !hasActivity) {
    return null
  }

  const totalBins = hasDialog ? bins.length : activity!.combined.length
  const fastPct = dialogPct != null ? Math.max(0, Math.round((100 - dialogPct) * 10) / 10) : null

  const creditsStart = activity?.credits_start_bin ?? null
  const busySummary =
    activity?.gap_busy_min != null && activity?.gap_busy_pct != null
      ? `Busy gaps ${activity.gap_busy_min}m (${activity.gap_busy_pct}%)`
      : activity?.gap_busy_pct != null
        ? `Busy gaps ${activity.gap_busy_pct}%`
        : null

  const allSignals: SignalSpec[] = activity
    ? [
        {
          key: 'combined',
          label: 'Combined Busyness',
          subtitle: 'Fixed-scale blend (excl. end credits)',
          values: activity.combined || [],
          tag: busySummary,
          barColor: (v: number) =>
            v >= 0.72
              ? '#fb7185'
              : v >= 0.52
                ? '#f59e0b'
                : v >= 0.32
                  ? '#38bdf8'
                  : '#334155',
        },
        {
          key: 'audio_loudness',
          label: 'Audio Loudness',
          subtitle:
            activity.dialog_ref_db != null
              ? `vs. dialog baseline (${activity.dialog_ref_db} dBFS, -14..+8 dB)`
              : 'Sampled 8 kHz RMS (-14..+8 dB vs. baseline)',
          values: activity.audio_loudness || [],
          barColor: (v: number) => `rgba(167, 139, 250, ${(0.28 + v * 0.72).toFixed(2)})`,
        },
        {
          key: 'audio_transients',
          label: 'Audio Transients',
          subtitle: '100ms jumps (1..10 dB fixed scale)',
          values: activity.audio_transients || [],
          barColor: (v: number) => `rgba(251, 146, 60, ${(0.28 + v * 0.72).toFixed(2)})`,
        },
        {
          key: 'video_bitrate',
          label: 'Video Bitrate',
          subtitle: 'MKV Cues ratio to median (0.4×..2.2×)',
          values: activity.video_bitrate || [],
          tag: activity.video_is_cbr ? 'CBR / flat (ignored in blend)' : null,
          barColor: (v: number) => `rgba(45, 212, 191, ${(0.28 + v * 0.72).toFixed(2)})`,
        },
        {
          key: 'video_cuts',
          label: 'Keyframe / Cut Density',
          subtitle: 'I-frame rate vs. median (0.5×..2.5×)',
          values: activity.video_cuts || [],
          tag: activity.video_fixed_gop ? 'Fixed GOP (ignored in blend)' : null,
          barColor: (v: number) => `rgba(244, 114, 182, ${(0.28 + v * 0.72).toFixed(2)})`,
        },
      ]
    : []
  const signals = allSignals.filter((s) => s.values.length > 0)

  const hoverTime =
    hoverIdx != null && durationMin > 0 ? fmtMinutes((hoverIdx / totalBins) * durationMin) : null
  const hoverDialogPct =
    hoverIdx != null && hasDialog ? Math.round((bins[hoverIdx] ?? 0) * 100) : null

  return (
    <div
      className="space-y-3 rounded-xl border border-white/[0.08] bg-[#0b0f16] p-3.5"
      onMouseLeave={() => setHoverIdx(null)}
    >
      {/* Top Timeline: Dialog vs Fast-Forward */}
      {hasDialog && (
        <div>
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="font-medium text-slate-200">Dialog vs. Fast-Forward Timeline</span>
            <div className="flex items-center gap-3 text-[11px] text-slate-400">
              {hoverTime ? (
                <span className="font-mono text-slate-200">
                  {hoverTime} ·{' '}
                  {creditsStart != null && hoverIdx != null && hoverIdx >= creditsStart
                    ? 'End credits'
                    : `${hoverDialogPct}% dialog`}
                </span>
              ) : (
                <>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-2 w-2 rounded-sm bg-sky-400" />
                    Dialog (1.25×){dialogPct != null ? ` · ${dialogPct}%` : ''}
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-2 w-2 rounded-sm bg-[#2FBF71]" />
                    Fast-forward{fastPct != null ? ` · ${fastPct}%` : ''}
                  </span>
                </>
              )}
            </div>
          </div>

          <div className="flex h-7 w-full items-stretch gap-[1px] overflow-hidden rounded-lg bg-slate-950 p-1">
            {bins.map((dialogFrac, i) => {
              const isDialog = dialogFrac >= 0.5
              const intensity = isDialog ? 0.45 + dialogFrac * 0.55 : 0.45 + (1 - dialogFrac) * 0.55
              const isHover = hoverIdx === i
              return (
                <div
                  key={i}
                  onMouseEnter={() => setHoverIdx(i)}
                  className="flex-1 rounded-[1px]"
                  style={{
                    backgroundColor: isHover
                      ? '#ffffff'
                      : isDialog
                        ? `rgba(56, 189, 248, ${intensity.toFixed(2)})`
                        : `rgba(47, 191, 113, ${intensity.toFixed(2)})`,
                  }}
                />
              )
            })}
          </div>
        </div>
      )}

      {/* Multi-Signal Sequence Busyness Charts */}
      {signals.length > 0 && (
        <div className="space-y-2.5 border-t border-white/[0.06] pt-3">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="font-medium text-slate-200">Sequence Busyness Signals</span>
            {hasDialog && (
              <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-slate-400 hover:text-slate-200">
                <input
                  type="checkbox"
                  checked={gapsOnly}
                  onChange={(e) => setGapsOnly(e.target.checked)}
                  className="h-3.5 w-3.5 accent-[#2FBF71]"
                />
                Dim dialog (focus on sped-up gaps)
              </label>
            )}
          </div>

          <div className="space-y-2">
            {signals.map((sig) => {
              const hoverVal =
                hoverIdx != null && sig.values[hoverIdx] != null
                  ? Math.round(sig.values[hoverIdx] * 100)
                  : null
              return (
                <div key={sig.key} className="space-y-1">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                    <div className="flex items-center gap-2">
                      <span className="font-medium text-slate-300">{sig.label}</span>
                      <span className="hidden text-slate-500 sm:inline">{sig.subtitle}</span>
                    </div>
                    <div className="flex items-center gap-2 font-mono">
                      {sig.tag && (
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] ${
                            sig.key === 'combined'
                              ? 'bg-amber-500/15 text-amber-300'
                              : 'bg-white/[0.05] text-slate-400'
                          }`}
                        >
                          {sig.tag}
                        </span>
                      )}
                      {hoverVal != null && (
                        <span className="text-slate-200">
                          {hoverTime ? `${hoverTime} · ` : ''}
                          {hoverVal}%
                        </span>
                      )}
                    </div>
                  </div>

                  <div className="flex h-9 w-full items-end gap-[1px] overflow-hidden rounded-lg bg-slate-950 p-1">
                    {sig.values.map((val, i) => {
                      const isDialog = hasDialog && (bins[i] ?? 0) >= 0.5
                      const isCredits = creditsStart != null && i >= creditsStart
                      const dimmed = (gapsOnly && isDialog) || isCredits
                      const isHover = hoverIdx === i
                      const hPct = Math.max(4, Math.round(val * 100))
                      return (
                        <div
                          key={i}
                          onMouseEnter={() => setHoverIdx(i)}
                          className="flex h-full flex-1 items-end"
                        >
                          <div
                            className="w-full rounded-t-[1px]"
                            style={{
                              height: `${hPct}%`,
                              backgroundColor: isHover ? '#ffffff' : sig.barColor(val),
                              opacity: isHover ? 1 : dimmed ? 0.16 : 0.95,
                            }}
                          />
                        </div>
                      )
                    })}
                  </div>
                </div>
              )
            })}
          </div>
        </div>
      )}

      {durationMin > 0 && (
        <div className="flex justify-between font-mono text-[10px] text-slate-500">
          <span>0:00</span>
          <span>{fmtMinutes(durationMin / 2)}</span>
          <span>{fmtMinutes(durationMin)}</span>
        </div>
      )}
    </div>
  )
}
