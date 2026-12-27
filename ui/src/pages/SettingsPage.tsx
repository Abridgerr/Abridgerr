import { useEffect, useRef, useState } from 'react'
import {
  ArrowDown,
  ArrowUp,
  Check,
  CheckCircle2,
  Copy,
  Cpu,
  Eye,
  HardDrive,
  Loader2,
  Plus,
  RefreshCw,
  Save,
  Server,
  Sliders,
  Sparkles,
  Trash2,
  Upload,
  Webhook,
  XCircle,
} from 'lucide-react'
import movielensIcon from '../assets/movielens-favicon.png'
import { api, fmtBytes } from '../api'
import type {
  ConnectionStatus,
  DiskInfo,
  MovieLensStatus,
  RuleField,
  RuleOp,
  RulePreviewItem,
  Settings,
  Speed,
  SpeedRule,
} from '../types'
import { SpeedBadge } from '../components/SpeedSelector'

const RULE_FIELDS: { value: RuleField; label: string; defaultVal: number | string; step?: string; suffix?: string }[] = [
  { value: 'movielens', label: 'MovieLens (0–10)', defaultVal: 7.0, step: '0.1' },
  { value: 'imdb', label: 'IMDb (0–10)', defaultVal: 7.5, step: '0.1' },
  { value: 'rt_critics', label: 'RT Critics (%)', defaultVal: 75, step: '5', suffix: '%' },
  { value: 'rt_audience', label: 'RT Audience (%)', defaultVal: 75, step: '5', suffix: '%' },
  { value: 'genre', label: 'Genre', defaultVal: 'Horror' },
  { value: 'runtime_min', label: 'Runtime (min)', defaultVal: 140, step: '10', suffix: 'm' },
  { value: 'busy_gap_min', label: 'Busy gaps (min)', defaultVal: 8, step: '1', suffix: 'm' },
]

const COMMON_GENRES = [
  'Action',
  'Adventure',
  'Animation',
  'Comedy',
  'Crime',
  'Drama',
  'Fantasy',
  'History',
  'Horror',
  'Mystery',
  'Romance',
  'Science Fiction',
  'Thriller',
]

interface Props {
  toast: (msg: string, kind?: 'ok' | 'err') => void
  onSaved: () => void
}

export function SettingsPage({ toast, onSaved }: Props) {
  const [settings, setSettings] = useState<Settings | null>(null)
  const [connections, setConnections] = useState<Record<string, ConnectionStatus>>({})
  const [disk, setDisk] = useState<DiskInfo | null>(null)
  const [movielens, setMovielens] = useState<MovieLensStatus | null>(null)
  const [saving, setSaving] = useState(false)
  const [syncingMl, setSyncingMl] = useState(false)
  const [importingCookies, setImportingCookies] = useState(false)
  const [previewItems, setPreviewItems] = useState<RulePreviewItem[] | null>(null)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [applyingRules, setApplyingRules] = useState(false)
  const [copied, setCopied] = useState('')
  const cookieInputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    api
      .getSettings()
      .then((res) => {
        setSettings(res.settings)
        setConnections(res.connections)
        setDisk(res.disk)
        setMovielens(res.movielens)
      })
      .catch((e) => toast(e.message, 'err'))
  }, [toast])

  const handleImportCookies = async (file: File | undefined) => {
    if (!file) return
    setImportingCookies(true)
    try {
      const content = await file.text()
      const res = await api.importMovieLensCookies(content)
      setMovielens(res.movielens)
      if (res.movielens.connected) {
        toast(`Connected to MovieLens as ${res.movielens.username}`)
      } else {
        toast(res.movielens.error || 'Cookies saved, but session check failed', 'err')
      }
      onSaved()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    } finally {
      setImportingCookies(false)
      if (cookieInputRef.current) cookieInputRef.current.value = ''
    }
  }

  const handleSyncMovieLens = async (force: boolean) => {
    setSyncingMl(true)
    try {
      const res = await api.syncMovieLens(force)
      toast(
        res.status === 'started'
          ? force
            ? 'Refreshing all MovieLens predictions in background'
            : 'Fetching missing MovieLens predictions in background'
          : 'MovieLens sync is already running'
      )
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    } finally {
      setSyncingMl(false)
    }
  }

  const updateRules = (next: SpeedRule[]) => {
    if (!settings) return
    setSettings({ ...settings, speed_rules: next })
  }

  const addRule = () => {
    if (!settings) return
    const rules = settings.speed_rules || []
    const next: SpeedRule = {
      id: `rule-${Date.now()}`,
      enabled: true,
      field: 'movielens',
      op: 'gte',
      value: 7.0,
      speed: 'medium',
    }
    updateRules([...rules, next])
  }

  const moveRule = (idx: number, dir: -1 | 1) => {
    if (!settings) return
    const rules = [...(settings.speed_rules || [])]
    const target = idx + dir
    if (target < 0 || target >= rules.length) return
    ;[rules[idx], rules[target]] = [rules[target], rules[idx]]
    updateRules(rules)
  }

  const handlePreviewRules = async () => {
    if (!settings) return
    setPreviewLoading(true)
    try {
      const res = await api.previewRules(settings.speed_rules || [], settings.default_movie_speed)
      setPreviewItems(res.items)
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    } finally {
      setPreviewLoading(false)
    }
  }

  const handleApplyRules = async (scope: 'unabridged' | 'all') => {
    if (!settings) return
    setApplyingRules(true)
    try {
      await api.updateSettings(settings)
      const res = await api.applyRules(scope)
      toast(
        res.updated > 0
          ? `Applied rules to ${res.updated} movie(s) (${res.queued} queued)`
          : 'No movies needed updating'
      )
      onSaved()
      const prev = await api.previewRules(settings.speed_rules || [], settings.default_movie_speed)
      setPreviewItems(prev.items)
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    } finally {
      setApplyingRules(false)
    }
  }

  const save = async () => {
    if (!settings) return
    setSaving(true)
    try {
      const res = await api.updateSettings(settings)
      setSettings(res.settings)
      toast('Settings saved')
      onSaved()
    } catch (e: unknown) {
      toast((e as Error).message, 'err')
    } finally {
      setSaving(false)
    }
  }

  const copyWebhook = (kind: string) => {
    const url = `${window.location.origin}/api/webhook/${kind}`
    navigator.clipboard?.writeText(url)
    setCopied(kind)
    toast(`Copied ${kind} webhook URL`)
    setTimeout(() => setCopied(''), 2000)
  }

  if (!settings) {
    return (
      <div className="flex h-64 items-center justify-center">
        <Loader2 className="h-7 w-7 animate-spin text-[#2FBF71]" />
      </div>
    )
  }

  return (
    <div className="mx-auto max-w-4xl space-y-6">
      {/* Source Connections */}
      <section className="rounded-2xl border border-white/[0.08] bg-[#10151e]/90 p-5">
        <div className="mb-4 flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
          <Server className="h-4 w-4 text-[#2FBF71]" />
          Source Libraries (Read-Only)
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          {Object.entries(connections).map(([kind, conn]) => (
            <div
              key={kind}
              className="rounded-xl border border-white/[0.07] bg-[#0a0e14] p-4 text-xs"
            >
              <div className="flex items-center justify-between">
                <span className="text-sm font-semibold capitalize text-white">{kind}</span>
                {conn.connected ? (
                  <span className="inline-flex items-center gap-1 text-[#5eeaa0]">
                    <CheckCircle2 className="h-3.5 w-3.5" />
                    Connected {conn.version ? `v${conn.version}` : ''}
                  </span>
                ) : (
                  <span className="inline-flex items-center gap-1 text-rose-400">
                    <XCircle className="h-3.5 w-3.5" />
                    Offline
                  </span>
                )}
              </div>
              <div className="mt-2 space-y-1 font-mono text-[11px] text-slate-400">
                <div className="truncate">URL: {conn.url}</div>
                <div className="truncate">OUT: {conn.root_folder}</div>
              </div>
              <button
                type="button"
                onClick={() => copyWebhook(kind)}
                className="mt-3 inline-flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/[0.04] px-2.5 py-1 text-[11px] text-slate-300 hover:border-[#2FBF71]/40 hover:text-white"
              >
                {copied === kind ? (
                  <Check className="h-3 w-3 text-[#2FBF71]" />
                ) : (
                  <Webhook className="h-3 w-3" />
                )}
                Copy instant webhook URL
                <Copy className="h-3 w-3 opacity-60" />
              </button>
            </div>
          ))}
        </div>
      </section>

      {/* MovieLens Personalized Predictions */}
      <section className="rounded-2xl border border-white/[0.08] bg-[#10151e]/90 p-5">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
            <img src={movielensIcon} alt="MovieLens" className="h-4 w-4 rounded-[2px]" />
            MovieLens Personalized Predictions
          </div>
          {movielens?.connected ? (
            <span className="inline-flex items-center gap-1.5 text-xs font-medium text-[#5eeaa0]">
              <CheckCircle2 className="h-3.5 w-3.5" />
              Connected as {movielens.username} ({movielens.num_ratings} ratings)
            </span>
          ) : movielens?.configured ? (
            <span className="inline-flex items-center gap-1.5 text-xs font-medium text-rose-400">
              <XCircle className="h-3.5 w-3.5" />
              {movielens.error || 'Session expired'}
            </span>
          ) : (
            <span className="text-xs text-slate-500">Not configured</span>
          )}
        </div>

        <div className="rounded-xl border border-white/[0.07] bg-[#0a0e14] p-4 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="min-w-0 space-y-1">
              <div className="font-mono text-[11px] text-slate-300">
                COOKIES FILE:{' '}
                <span className="text-slate-400">
                  {movielens?.cookies_file || '/config/movielens_cookies.txt'}
                </span>
              </div>
              <p className="text-[11px] text-slate-500">
                Mount or import a MovieLens cookies file containing <code className="text-slate-400">ml4_session</code>{' '}
                (Netscape <code className="text-slate-400">cookies.txt</code>, JSON export, or plain{' '}
                <code className="text-slate-400">ml4_session=…</code>).
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <input
                ref={cookieInputRef}
                type="file"
                accept=".txt,.json,.cookie"
                className="hidden"
                onChange={(e) => handleImportCookies(e.target.files?.[0])}
              />
              <button
                type="button"
                disabled={importingCookies}
                onClick={() => cookieInputRef.current?.click()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/[0.04] px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:border-[#2FBF71]/50 hover:text-white disabled:opacity-50"
              >
                {importingCookies ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Upload className="h-3.5 w-3.5" />
                )}
                Import Cookies File
              </button>
              {movielens?.configured && (
                <button
                  type="button"
                  disabled={syncingMl || movielens.syncing}
                  onClick={() => handleSyncMovieLens(true)}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/[0.04] px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:border-[#2FBF71]/50 hover:text-white disabled:opacity-50"
                >
                  <RefreshCw
                    className={`h-3.5 w-3.5 ${syncingMl || movielens.syncing ? 'animate-spin text-[#2FBF71]' : ''}`}
                  />
                  {movielens.syncing ? 'Syncing…' : 'Refresh All'}
                </button>
              )}
            </div>
          </div>

          <div className="mt-4 grid gap-4 border-t border-white/[0.06] pt-4 sm:grid-cols-2">
            <div>
              <label className="mb-1.5 block text-xs text-slate-400">
                Min MovieLens Ratings Required
              </label>
              <input
                type="number"
                min={0}
                value={settings.movielens_min_ratings}
                onChange={(e) =>
                  setSettings({
                    ...settings,
                    movielens_min_ratings: Math.max(0, Number(e.target.value) || 0),
                  })
                }
                className="w-full rounded-xl border border-white/10 bg-[#080b10] px-3 py-2 font-mono text-sm text-white focus:border-[#2FBF71] focus:outline-none"
              />
            </div>
            <div>
              <label className="mb-1.5 block text-xs text-slate-400">
                Max Rating Cache for Settled Titles (Days)
              </label>
              <input
                type="number"
                min={1}
                value={settings.movielens_refresh_days}
                onChange={(e) =>
                  setSettings({
                    ...settings,
                    movielens_refresh_days: Math.max(1, Number(e.target.value) || 1),
                  })
                }
                className="w-full rounded-xl border border-white/10 bg-[#080b10] px-3 py-2 font-mono text-sm text-white focus:border-[#2FBF71] focus:outline-none"
              />
              <p className="mt-1 text-[11px] text-slate-500">
                Recent releases & low-vote titles refresh automatically every 12h–3d until votes stabilize.
              </p>
            </div>
          </div>
        </div>
      </section>

      {/* Defaults & Behavior */}
      <section className="rounded-2xl border border-white/[0.08] bg-[#10151e]/90 p-5">
        <div className="mb-4 flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
          <Sliders className="h-4 w-4 text-[#2FBF71]" />
          Library Defaults
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label className="mb-1.5 block text-xs text-slate-400">Default Movie Speed</label>
            <select
              value={settings.default_movie_speed}
              onChange={(e) =>
                setSettings({ ...settings, default_movie_speed: e.target.value as Speed })
              }
              className="w-full rounded-xl border border-white/10 bg-[#080b10] px-3 py-2 text-sm text-white focus:border-[#2FBF71] focus:outline-none"
            >
              <option value="heavy">Heavy (1.25× / 5×)</option>
              <option value="medium">Medium (1.25× / 2.5×)</option>
              <option value="light">Light (1.25× uniform)</option>
              <option value="original">Original (1× hardlink)</option>
              <option value="off">Off (pick manually)</option>
            </select>
          </div>

          <div>
            <label className="mb-1.5 block text-xs text-slate-400">Default TV Show Speed</label>
            <select
              value={settings.default_show_speed}
              onChange={(e) =>
                setSettings({ ...settings, default_show_speed: e.target.value as Speed })
              }
              className="w-full rounded-xl border border-white/10 bg-[#080b10] px-3 py-2 text-sm text-white focus:border-[#2FBF71] focus:outline-none"
            >
              <option value="heavy">Heavy (1.25× / 5×)</option>
              <option value="medium">Medium (1.25× / 2.5×)</option>
              <option value="light">Light (1.25× uniform)</option>
              <option value="original">Original (1× hardlink)</option>
              <option value="off">Off (pick manually)</option>
            </select>
          </div>

          {[
            ['auto_abridge_movies', 'Auto-abridge new movies from Radarr'],
            ['auto_abridge_shows', 'Auto-abridge new TV shows from Sonarr'],
            ['delete_on_source_removed', 'Delete abridged copy if source is removed'],
            ['embed_subs', 'Embed resynced soft subtitles by default'],
            ['burn_subs', 'Burn subtitles into video frames by default'],
            ['cross_lang_detection', 'Cross-language signage / title-card detection'],
          ].map(([key, label]) => (
            <label
              key={key}
              className="flex cursor-pointer items-center justify-between rounded-xl border border-white/[0.06] bg-[#0a0e14] px-3.5 py-2.5 text-xs text-slate-200"
            >
              <span>{label}</span>
              <input
                type="checkbox"
                checked={Boolean(settings[key as keyof Settings])}
                onChange={(e) => setSettings({ ...settings, [key]: e.target.checked })}
                className="h-4 w-4 accent-[#2FBF71]"
              />
            </label>
          ))}
        </div>
      </section>

      {/* Auto-Speed Rules */}
      <section className="rounded-2xl border border-white/[0.08] bg-[#10151e]/90 p-5">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
            <Sparkles className="h-4 w-4 text-[#2FBF71]" />
            Auto-Speed Rules (Movies)
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={previewLoading}
              onClick={handlePreviewRules}
              className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/[0.04] px-2.5 py-1.5 text-xs font-medium text-slate-200 transition hover:border-white/25 hover:text-white disabled:opacity-50"
            >
              {previewLoading ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Eye className="h-3.5 w-3.5" />
              )}
              Preview on Library
            </button>
            <button
              type="button"
              onClick={addRule}
              className="inline-flex items-center gap-1.5 rounded-lg border border-[#2FBF71]/40 bg-[#2FBF71]/15 px-2.5 py-1.5 text-xs font-semibold text-[#5eeaa0] transition hover:bg-[#2FBF71]/25"
            >
              <Plus className="h-3.5 w-3.5" />
              Add Rule
            </button>
          </div>
        </div>

        <p className="mb-4 text-xs text-slate-400">
          Evaluated top-to-bottom for new movies — first matching rule wins; otherwise falls back to{' '}
          <span className="font-semibold capitalize text-slate-200">
            Default Movie Speed ({settings.default_movie_speed})
          </span>
          . Movies you set manually are never overwritten.
        </p>

        <datalist id="abridgerr-genres-list">
          {COMMON_GENRES.map((g) => (
            <option key={g} value={g} />
          ))}
        </datalist>

        {(settings.speed_rules || []).length === 0 ? (
          <div className="rounded-xl border border-dashed border-white/[0.08] py-7 text-center text-xs text-slate-500">
            No custom rules yet — all new movies use your Default Movie Speed (
            <span className="capitalize">{settings.default_movie_speed}</span>).
          </div>
        ) : (
          <div className="space-y-2">
            {(settings.speed_rules || []).map((rule, idx) => {
              const fieldSpec = RULE_FIELDS.find((f) => f.value === rule.field) || RULE_FIELDS[0]
              const isGenre = rule.field === 'genre'
              return (
                <div
                  key={rule.id}
                  className={`flex flex-wrap items-center gap-2 rounded-xl border bg-[#0a0e14] px-3 py-2.5 text-xs ${
                    rule.enabled ? 'border-white/[0.08]' : 'border-white/[0.04] opacity-55'
                  }`}
                >
                  <input
                    type="checkbox"
                    checked={rule.enabled}
                    onChange={(e) => {
                      const next = [...settings.speed_rules]
                      next[idx] = { ...rule, enabled: e.target.checked }
                      updateRules(next)
                    }}
                    title="Enable/disable rule"
                    className="h-4 w-4 accent-[#2FBF71]"
                  />

                  <span className="font-mono text-[11px] text-slate-500">#{idx + 1}</span>
                  <span className="text-slate-400">If</span>

                  <select
                    value={rule.field}
                    onChange={(e) => {
                      const nf = e.target.value as RuleField
                      const spec = RULE_FIELDS.find((f) => f.value === nf) || RULE_FIELDS[0]
                      const next = [...settings.speed_rules]
                      next[idx] = {
                        ...rule,
                        field: nf,
                        op: nf === 'genre' ? 'contains' : rule.op === 'contains' ? 'gte' : rule.op,
                        value: spec.defaultVal,
                      }
                      updateRules(next)
                    }}
                    className="rounded-lg border border-white/10 bg-[#080b10] px-2.5 py-1.5 text-xs text-white focus:border-[#2FBF71] focus:outline-none"
                  >
                    {RULE_FIELDS.map((f) => (
                      <option key={f.value} value={f.value}>
                        {f.label}
                      </option>
                    ))}
                  </select>

                  {isGenre ? (
                    <span className="rounded-lg border border-white/[0.06] bg-white/[0.03] px-2 py-1.5 text-slate-400">
                      includes
                    </span>
                  ) : (
                    <select
                      value={rule.op}
                      onChange={(e) => {
                        const next = [...settings.speed_rules]
                        next[idx] = { ...rule, op: e.target.value as RuleOp }
                        updateRules(next)
                      }}
                      className="rounded-lg border border-white/10 bg-[#080b10] px-2 py-1.5 font-mono text-xs text-white focus:border-[#2FBF71] focus:outline-none"
                    >
                      <option value="gte">≥</option>
                      <option value="gt">&gt;</option>
                      <option value="lte">≤</option>
                      <option value="lt">&lt;</option>
                    </select>
                  )}

                  {isGenre ? (
                    <input
                      type="text"
                      list="abridgerr-genres-list"
                      value={String(rule.value)}
                      onChange={(e) => {
                        const next = [...settings.speed_rules]
                        next[idx] = { ...rule, value: e.target.value }
                        updateRules(next)
                      }}
                      placeholder="e.g. Horror"
                      className="w-32 rounded-lg border border-white/10 bg-[#080b10] px-2.5 py-1.5 text-xs text-white focus:border-[#2FBF71] focus:outline-none"
                    />
                  ) : (
                    <input
                      type="number"
                      step={fieldSpec.step || '0.1'}
                      value={rule.value}
                      onChange={(e) => {
                        const next = [...settings.speed_rules]
                        next[idx] = { ...rule, value: e.target.value === '' ? 0 : Number(e.target.value) }
                        updateRules(next)
                      }}
                      className="w-20 rounded-lg border border-white/10 bg-[#080b10] px-2.5 py-1.5 font-mono text-xs text-white focus:border-[#2FBF71] focus:outline-none"
                    />
                  )}

                  <span className="text-slate-400">→</span>

                  <select
                    value={rule.speed}
                    onChange={(e) => {
                      const next = [...settings.speed_rules]
                      next[idx] = { ...rule, speed: e.target.value as Speed }
                      updateRules(next)
                    }}
                    className="rounded-lg border border-white/10 bg-[#080b10] px-2.5 py-1.5 text-xs font-semibold text-white focus:border-[#2FBF71] focus:outline-none"
                  >
                    <option value="off">Off</option>
                    <option value="original">Original (1×)</option>
                    <option value="light">Light</option>
                    <option value="medium">Medium</option>
                    <option value="heavy">Heavy</option>
                  </select>

                  <div className="ml-auto flex items-center gap-1">
                    <button
                      type="button"
                      disabled={idx === 0}
                      onClick={() => moveRule(idx, -1)}
                      title="Move up"
                      className="rounded-md border border-white/10 bg-white/[0.03] p-1 text-slate-400 hover:text-white disabled:opacity-30"
                    >
                      <ArrowUp className="h-3.5 w-3.5" />
                    </button>
                    <button
                      type="button"
                      disabled={idx === settings.speed_rules.length - 1}
                      onClick={() => moveRule(idx, 1)}
                      title="Move down"
                      className="rounded-md border border-white/10 bg-white/[0.03] p-1 text-slate-400 hover:text-white disabled:opacity-30"
                    >
                      <ArrowDown className="h-3.5 w-3.5" />
                    </button>
                    <button
                      type="button"
                      onClick={() => updateRules(settings.speed_rules.filter((_, i) => i !== idx))}
                      title="Delete rule"
                      className="rounded-md border border-white/10 bg-white/[0.03] p-1 text-slate-400 hover:border-rose-500/40 hover:text-rose-300"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>
              )
            })}
          </div>
        )}

        {/* Rule Preview Table */}
        {previewItems && (
          <div className="mt-4 overflow-hidden rounded-xl border border-white/[0.08] bg-[#0a0e14]">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.07] px-3.5 py-2.5 text-xs">
              <span className="font-medium text-slate-200">
                Rule Preview ({previewItems.filter((x) => x.would_change).length} of{' '}
                {previewItems.length} would change)
              </span>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  disabled={applyingRules}
                  onClick={() => handleApplyRules('unabridged')}
                  className="rounded-lg border border-[#2FBF71]/40 bg-[#2FBF71]/15 px-2.5 py-1 text-[11px] font-semibold text-[#5eeaa0] hover:bg-[#2FBF71]/25 disabled:opacity-50"
                >
                  Save & Apply to Unabridged
                </button>
                <button
                  type="button"
                  onClick={() => setPreviewItems(null)}
                  className="text-[11px] text-slate-400 hover:text-white"
                >
                  Close
                </button>
              </div>
            </div>
            <div className="max-h-64 divide-y divide-white/[0.05] overflow-y-auto text-xs">
              {previewItems.map((it) => (
                <div
                  key={it.tmdb_id}
                  className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2"
                >
                  <div className="min-w-0 flex-1">
                    <span className="font-medium text-slate-100">{it.title}</span>
                    {it.year > 0 && <span className="ml-1.5 text-slate-500">({it.year})</span>}
                    <span className="ml-2 text-[11px] text-slate-400">{it.matched_rule}</span>
                    {it.speed_manual && (
                      <span className="ml-1.5 rounded bg-white/[0.06] px-1.5 py-0.5 text-[10px] text-slate-400">
                        manual
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5">
                    {it.would_change ? (
                      <>
                        <SpeedBadge speed={it.current_speed} compact />
                        <span className="text-slate-500">→</span>
                        <SpeedBadge speed={it.resolved_speed} compact />
                      </>
                    ) : (
                      <SpeedBadge speed={it.resolved_speed} compact />
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </section>

      {/* Hardware Encoding & Storage */}
      <section className="rounded-2xl border border-white/[0.08] bg-[#10151e]/90 p-5">
        <div className="mb-4 flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
          <Cpu className="h-4 w-4 text-[#2FBF71]" />
          Hardware Encoding & Storage
        </div>

        <div className="grid gap-4 sm:grid-cols-4">
          <div>
            <label className="mb-1.5 block text-xs text-slate-400">Encoder Vendor</label>
            <select
              value={settings.encoder}
              onChange={(e) =>
                setSettings({
                  ...settings,
                  encoder: e.target.value as Settings['encoder'],
                })
              }
              className="w-full rounded-xl border border-white/10 bg-[#080b10] px-3 py-2 text-sm text-white focus:border-[#2FBF71] focus:outline-none"
            >
              <option value="auto">Auto (probe GPU)</option>
              <option value="qsv">Intel QSV</option>
              <option value="vaapi">VAAPI (Intel / AMD)</option>
              <option value="nvenc">NVIDIA NVENC</option>
              <option value="cpu">CPU (Software)</option>
            </select>
          </div>

          <div>
            <label className="mb-1.5 block text-xs text-slate-400">Video Codec</label>
            <select
              value={settings.video_codec}
              onChange={(e) =>
                setSettings({
                  ...settings,
                  video_codec: e.target.value as Settings['video_codec'],
                })
              }
              className="w-full rounded-xl border border-white/10 bg-[#080b10] px-3 py-2 text-sm text-white focus:border-[#2FBF71] focus:outline-none"
            >
              <option value="hevc">H.265 (HEVC 10-bit)</option>
              <option value="h264">H.264 (AVC)</option>
            </select>
          </div>

          <div>
            <label className="mb-1.5 block text-xs text-slate-400">
              Quality (Q) <span className="text-slate-500">· lower = better</span>
            </label>
            <input
              type="number"
              min={10}
              max={35}
              value={settings.video_quality ?? 20}
              onChange={(e) =>
                setSettings({
                  ...settings,
                  video_quality: Math.max(10, Math.min(35, Number(e.target.value) || 20)),
                })
              }
              className="w-full rounded-xl border border-white/10 bg-[#080b10] px-3 py-2 font-mono text-sm text-white focus:border-[#2FBF71] focus:outline-none"
            />
          </div>

          <div>
            <label className="mb-1.5 block text-xs text-slate-400">Min Free Space (GB)</label>
            <input
              type="number"
              min={0}
              value={settings.min_free_gb}
              onChange={(e) =>
                setSettings({ ...settings, min_free_gb: Number(e.target.value) || 0 })
              }
              className="w-full rounded-xl border border-white/10 bg-[#080b10] px-3 py-2 font-mono text-sm text-white focus:border-[#2FBF71] focus:outline-none"
            />
          </div>
        </div>

        {disk && disk.total_bytes > 0 && (
          <div className="mt-4 rounded-xl border border-white/[0.06] bg-[#0a0e14] p-3.5 text-xs">
            <div className="mb-1.5 flex items-center justify-between">
              <span className="inline-flex items-center gap-1.5 text-slate-300">
                <HardDrive className="h-3.5 w-3.5 text-slate-400" />
                Scratch Disk ({disk.path})
              </span>
              <span className="font-mono text-slate-400">
                <span className="text-white">{disk.free_gb} GB free</span> of{' '}
                {fmtBytes(disk.total_bytes)}
              </span>
            </div>
            <div className="h-2 w-full overflow-hidden rounded-full bg-white/10">
              <div
                className={`h-full rounded-full ${
                  disk.free_gb < settings.min_free_gb ? 'bg-rose-500' : 'bg-[#2FBF71]'
                }`}
                style={{ width: `${Math.min(100, disk.used_pct)}%` }}
              />
            </div>
          </div>
        )}
      </section>

      {/* Media Server Refresh */}
      <section className="rounded-2xl border border-white/[0.08] bg-[#10151e]/90 p-5">
        <div className="mb-4 text-xs font-semibold uppercase tracking-wider text-slate-400">
          Optional Library Refresh (Plex / Jellyfin)
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label className="mb-1 block text-xs text-slate-400">Plex URL</label>
            <input
              type="text"
              value={settings.plex_url}
              onChange={(e) => setSettings({ ...settings, plex_url: e.target.value })}
              placeholder="http://plex:32400"
              className="w-full rounded-xl border border-white/10 bg-[#080b10] px-3 py-2 font-mono text-xs text-white placeholder-slate-600 focus:border-[#2FBF71] focus:outline-none"
            />
          </div>
          <div>
            <label className="mb-1 block text-xs text-slate-400">Plex Token</label>
            <input
              type="password"
              value={settings.plex_token}
              onChange={(e) => setSettings({ ...settings, plex_token: e.target.value })}
              placeholder="X-Plex-Token"
              className="w-full rounded-xl border border-white/10 bg-[#080b10] px-3 py-2 font-mono text-xs text-white placeholder-slate-600 focus:border-[#2FBF71] focus:outline-none"
            />
          </div>
          <div>
            <label className="mb-1 block text-xs text-slate-400">Jellyfin URL</label>
            <input
              type="text"
              value={settings.jellyfin_url}
              onChange={(e) => setSettings({ ...settings, jellyfin_url: e.target.value })}
              placeholder="http://jellyfin:8096"
              className="w-full rounded-xl border border-white/10 bg-[#080b10] px-3 py-2 font-mono text-xs text-white placeholder-slate-600 focus:border-[#2FBF71] focus:outline-none"
            />
          </div>
          <div>
            <label className="mb-1 block text-xs text-slate-400">Jellyfin API Key</label>
            <input
              type="password"
              value={settings.jellyfin_api_key}
              onChange={(e) => setSettings({ ...settings, jellyfin_api_key: e.target.value })}
              placeholder="API Key"
              className="w-full rounded-xl border border-white/10 bg-[#080b10] px-3 py-2 font-mono text-xs text-white placeholder-slate-600 focus:border-[#2FBF71] focus:outline-none"
            />
          </div>
        </div>
      </section>

      <div className="flex justify-end">
        <button
          type="button"
          disabled={saving}
          onClick={save}
          className="inline-flex items-center gap-2 rounded-xl bg-[#2FBF71] px-5 py-2.5 text-sm font-semibold text-[#06130c] shadow-[0_0_24px_-4px_rgba(47,191,113,0.65)] transition hover:bg-[#3ad17f] disabled:opacity-50"
        >
          {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
          Save Settings
        </button>
      </div>
    </div>
  )
}
