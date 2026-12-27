import { Ban, Film } from 'lucide-react'
import type { Runtimes, Speed } from '../types'
import { fmtMinutes } from '../api'

/**
 * Custom speedometer icon matching Lucide's Gauge geometry (center 12,14, r=10)
 * with the needle pointing low (light), straight up (medium), or high (heavy).
 */
export function SpeedometerIcon({
  level,
  className = 'h-4 w-4',
}: {
  level: 'light' | 'medium' | 'heavy'
  className?: string
}) {
  const needle =
    level === 'light'
      ? 'M12 14 L7.0 11.1'
      : level === 'medium'
        ? 'M12 14 L12 8.2'
        : 'M12 14 L17.0 11.1'

  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2.2}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={className}
      aria-hidden="true"
    >
      <path d="M3.34 19a10 10 0 1 1 17.32 0" />
      <path d={needle} />
      <circle cx="12" cy="14" r="1.3" fill="currentColor" stroke="none" />
    </svg>
  )
}

export const SPEED_META: Record<
  Speed,
  {
    label: string
    short: string
    ratio: string
    badge: string
    overlayBadge: string
    active: string
    iconClass: string
  }
> = {
  off: {
    label: 'Off',
    short: 'Off',
    ratio: 'Skip',
    badge: 'bg-slate-800/90 text-slate-400 border-white/10',
    overlayBadge: 'bg-[#080b10]/85 text-slate-300 border-white/20 backdrop-blur-md shadow-lg',
    active: 'bg-slate-700/80 text-white border-slate-400/60 shadow-sm',
    iconClass: 'text-slate-400',
  },
  original: {
    label: 'Original',
    short: '1×',
    ratio: '1× hardlink',
    badge: 'bg-amber-500/15 text-amber-300 border-amber-400/35',
    overlayBadge: 'bg-[#080b10]/85 text-amber-200 border-amber-400/60 backdrop-blur-md shadow-lg',
    active: 'bg-amber-500/20 text-amber-200 border-amber-400/65 shadow-[0_0_16px_-4px_rgba(245,158,11,0.45)]',
    iconClass: 'text-amber-300',
  },
  light: {
    label: 'Light',
    short: 'L',
    ratio: '1.25× all',
    badge: 'bg-sky-500/15 text-sky-300 border-sky-400/30',
    overlayBadge: 'bg-[#080b10]/85 text-sky-200 border-sky-400/55 backdrop-blur-md shadow-lg',
    active: 'bg-sky-500/20 text-sky-200 border-sky-400/60 shadow-[0_0_16px_-4px_rgba(56,189,248,0.45)]',
    iconClass: 'text-sky-300',
  },
  medium: {
    label: 'Medium',
    short: 'M',
    ratio: '1.25× / 2.5×',
    badge: 'bg-teal-500/15 text-teal-300 border-teal-400/35',
    overlayBadge: 'bg-[#080b10]/85 text-teal-200 border-teal-400/60 backdrop-blur-md shadow-lg',
    active: 'bg-teal-500/20 text-teal-200 border-teal-400/60 shadow-[0_0_16px_-4px_rgba(45,212,191,0.45)]',
    iconClass: 'text-teal-300',
  },
  heavy: {
    label: 'Heavy',
    short: 'H',
    ratio: '1.25× / 5×',
    badge: 'bg-[#2FBF71]/15 text-[#5eeaa0] border-[#2FBF71]/40',
    overlayBadge: 'bg-[#080b10]/85 text-[#6ee7a8] border-[#2FBF71]/70 backdrop-blur-md shadow-lg',
    active: 'bg-[#2FBF71]/20 text-[#5eeaa0] border-[#2FBF71]/70 shadow-[0_0_18px_-4px_rgba(47,191,113,0.55)]',
    iconClass: 'text-[#4ade80]',
  },
}

const SPEEDS: Speed[] = ['off', 'original', 'light', 'medium', 'heavy']

function SpeedIcon({ speed, className = 'h-4 w-4' }: { speed: Speed; className?: string }) {
  if (speed === 'off') {
    return <Ban className={className} />
  }
  if (speed === 'original') {
    return <Film className={className} />
  }
  return <SpeedometerIcon level={speed} className={className} />
}

export function SpeedBadge({
  speed,
  compact = false,
  overlay = false,
}: {
  speed: Speed
  compact?: boolean
  overlay?: boolean
}) {
  const m = SPEED_META[speed] || SPEED_META.off
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border font-semibold tracking-wide uppercase ${
        compact ? 'px-2 py-0.5 text-[10px]' : 'px-2.5 py-0.5 text-[11px]'
      } ${overlay ? m.overlayBadge : m.badge}`}
    >
      <SpeedIcon speed={speed} className={`${compact ? 'h-3 w-3' : 'h-3.5 w-3.5'} ${m.iconClass}`} />
      {m.label}
    </span>
  )
}

export function SpeedPills({
  value,
  onChange,
  allowInherit = false,
  disabled = false,
  compact = false,
}: {
  value: Speed | 'inherit'
  onChange: (speed: Speed | 'inherit') => void
  allowInherit?: boolean
  disabled?: boolean
  compact?: boolean
}) {
  const options: (Speed | 'inherit')[] = allowInherit ? ['inherit', ...SPEEDS] : SPEEDS
  return (
    <div
      className="inline-flex items-center rounded-lg border border-white/10 bg-[#0a0e14]/90 p-0.5"
      onClick={(e) => e.stopPropagation()}
    >
      {options.map((sp) => {
        const isActive = value === sp
        const label =
          sp === 'inherit' ? (compact ? 'Auto' : 'Inherit') : compact ? SPEED_META[sp].short : SPEED_META[sp].label
        const cls =
          sp === 'inherit'
            ? isActive
              ? 'bg-white/15 text-white border-white/25'
              : 'text-slate-400 hover:text-slate-200 border-transparent'
            : isActive
              ? SPEED_META[sp].active
              : 'text-slate-400 hover:text-slate-200 border-transparent'
        return (
          <button
            key={sp}
            type="button"
            disabled={disabled}
            onClick={() => onChange(sp)}
            className={`rounded-md border font-medium transition-all disabled:opacity-50 ${
              compact ? 'px-2 py-0.5 text-[11px]' : 'px-2.5 py-1 text-xs'
            } ${cls}`}
          >
            {label}
          </button>
        )
      })}
    </div>
  )
}

export function SpeedCards({
  value,
  savedValue,
  cachedSpeeds = [],
  runtimeMin,
  runtimes,
  onChange,
  disabled = false,
}: {
  value: Speed
  savedValue?: Speed
  cachedSpeeds?: Speed[]
  runtimeMin: number
  runtimes: Runtimes | null
  onChange: (speed: Speed) => void
  disabled?: boolean
}) {
  const hasPending = savedValue != null && savedValue !== value
  return (
    <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-5">
      {SPEEDS.map((sp) => {
        const meta = SPEED_META[sp]
        const active = value === sp
        const isCurrentSaved = hasPending && savedValue === sp
        const isCached = sp !== 'off' && sp !== 'original' && cachedSpeeds.includes(sp)
        const est =
          sp === 'off'
            ? null
            : sp === 'original'
              ? runtimeMin > 0
                ? runtimeMin
                : null
              : runtimes?.[sp] ?? (sp === 'light' && runtimeMin > 0 ? runtimeMin / 1.25 : null)
        const savedPct =
          sp !== 'original' && est && runtimeMin > 0
            ? Math.round((1 - est / runtimeMin) * 100)
            : null
        return (
          <button
            key={sp}
            type="button"
            disabled={disabled}
            onClick={() => onChange(sp)}
            className={`group relative flex flex-col items-start rounded-xl border p-2.5 text-left transition-all disabled:opacity-50 ${
              active
                ? meta.active
                : isCurrentSaved
                  ? 'border-white/25 bg-white/[0.04] text-slate-200'
                  : 'border-white/[0.08] bg-white/[0.02] hover:border-white/20 hover:bg-white/[0.04]'
            }`}
          >
            {isCurrentSaved && (
              <span className="pointer-events-none absolute -top-2 right-2.5 rounded-full border border-white/20 bg-[#0c1017] px-1.5 py-0.5 text-[9px] font-semibold uppercase leading-none tracking-wide text-slate-300">
                now
              </span>
            )}
            {!isCurrentSaved && isCached && (
              <span
                title="Cached on disk — switches instantly without re-encoding"
                className="absolute -top-2 right-2.5 rounded-full border border-[#2FBF71]/45 bg-[#0c1017] px-1.5 py-0.5 text-[9px] font-semibold uppercase leading-none tracking-wide text-[#5eeaa0]"
              >
                cached
              </span>
            )}
            <div className="flex w-full items-center justify-between gap-1">
              <span className="min-w-0 truncate text-sm font-semibold">{meta.label}</span>
              <SpeedIcon speed={sp} className={`h-4 w-4 shrink-0 ${active ? '' : 'opacity-75'}`} />
            </div>
            <span className="mt-0.5 text-[11px] opacity-70">{meta.ratio}</span>
            <div className="mt-2.5 flex items-baseline gap-1.5 font-mono text-xs">
              {sp === 'off' ? (
                <span className="text-slate-400">No copy</span>
              ) : sp === 'original' ? (
                est ? (
                  <span className="font-semibold text-white">{fmtMinutes(est)}</span>
                ) : (
                  <span className="text-amber-300/80">Instant</span>
                )
              ) : est ? (
                <>
                  <span className="font-semibold text-white">{fmtMinutes(est)}</span>
                  {savedPct != null && savedPct > 0 && (
                    <span className="text-[11px] opacity-80">-{savedPct}%</span>
                  )}
                </>
              ) : (
                <span className="text-slate-500">Analyze →</span>
              )}
            </div>
          </button>
        )
      })}
    </div>
  )
}
