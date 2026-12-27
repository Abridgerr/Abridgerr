import movielensIcon from '../assets/movielens-favicon.png'

function TomatoIcon({ fresh, className = 'h-3 w-3' }: { fresh: boolean; className?: string }) {
  if (fresh) {
    return (
      <svg viewBox="0 0 24 24" className={className} aria-hidden="true">
        {/* Fresh red tomato */}
        <circle cx="12" cy="13.5" r="8.5" fill="#FA320A" />
        <ellipse cx="9.2" cy="11" rx="2.2" ry="1.4" fill="#FF7B5C" opacity="0.55" transform="rotate(-25 9.2 11)" />
        <path d="M12 5.5 C10 3.5, 7.5 4.2, 7.2 6.2 C9.2 6, 10.6 6.2, 12 7.2 C13.4 6.2, 14.8 6, 16.8 6.2 C16.5 4.2, 14 3.5, 12 5.5 Z" fill="#2FBF71" />
        <path d="M12 2.5 L12 6.2" stroke="#2FBF71" strokeWidth="2" strokeLinecap="round" />
      </svg>
    )
  }
  return (
    <svg viewBox="0 0 24 24" className={className} aria-hidden="true">
      {/* Rotten green splat */}
      <path
        d="M12 3.2 L14.1 7.6 L19.2 5.8 L16.8 10.4 L21.4 13.2 L16.5 14.8 L18.2 19.6 L13.4 17.2 L11.2 21.6 L9.8 16.8 L4.6 18.2 L7.2 13.8 L2.8 11.4 L7.8 9.8 L6.2 5.0 L10.6 7.4 Z"
        fill="#4EA832"
      />
    </svg>
  )
}

function PopcornIcon({ upright, className = 'h-3 w-3' }: { upright: boolean; className?: string }) {
  return (
    <svg viewBox="0 0 24 24" className={className} aria-hidden="true">
      {/* Popcorn kernels */}
      <circle cx="8.5" cy="7.5" r="2.6" fill={upright ? '#FDE047' : '#86EFAC'} />
      <circle cx="12" cy="6.2" r="2.8" fill={upright ? '#FEF08A' : '#A7F3D0'} />
      <circle cx="15.5" cy="7.6" r="2.5" fill={upright ? '#FACC15' : '#4ADE80'} />
      {/* Bucket */}
      <path d="M6.2 9.5 H17.8 L16.2 21 H7.8 Z" fill={upright ? '#EF4444' : '#4EA832'} />
      <path d="M9.6 9.5 L10.2 21 M14.4 9.5 L13.8 21" stroke="#FFF" strokeWidth="1.5" opacity="0.85" />
    </svg>
  )
}

function fmtVotes(n: number | null | undefined): string {
  if (!n || n <= 0) return ''
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`
  if (n >= 1_000) return `${Math.round(n / 1_000)}k`
  return String(n)
}

export interface RatingBadgeProps {
  title: string
  imdbId?: string
  imdbRating?: number | null
  imdbVotes?: number | null
  rtCritics?: number | null
  rtAudience?: number | null
  rtCertified?: boolean
  rtUrl?: string
  mlMovieId?: number | null
  mlPrediction?: number | null
  mlUserRating?: number | null
  mlNumRatings?: number | null
  variant?: 'poster' | 'drawer' | 'table'
}

export function RatingBadges({
  title,
  imdbId,
  imdbRating,
  imdbVotes,
  rtCritics,
  rtAudience,
  rtCertified,
  rtUrl,
  mlMovieId,
  mlPrediction,
  mlUserRating,
  mlNumRatings,
  variant = 'poster',
}: RatingBadgeProps) {
  const hasMl = mlPrediction != null || mlUserRating != null
  const hasImdb = imdbRating != null && imdbRating > 0
  const hasRt = rtCritics != null || rtAudience != null

  if (!hasMl && !hasImdb && !hasRt) return null

  const mlScoreRaw = mlPrediction ?? mlUserRating ?? 0
  const mlScore10 = mlScoreRaw * 2
  const mlHref = mlMovieId
    ? `https://movielens.org/movies/${mlMovieId}`
    : `https://movielens.org/explore?q=${encodeURIComponent(title)}`
  const imdbHref = imdbId
    ? `https://www.imdb.com/title/${imdbId}/ratings/`
    : `https://www.imdb.com/find/?q=${encodeURIComponent(title)}`
  const rtHref = rtUrl || `https://www.rottentomatoes.com/search?search=${encodeURIComponent(title)}`

  const mlTone =
    mlScore10 >= 8.0
      ? 'border-[#2FBF71]/60 text-[#6ee7a8]'
      : mlScore10 >= 6.8
        ? 'border-sky-400/50 text-sky-200'
        : 'border-white/20 text-slate-300'

  const pillBase =
    variant === 'poster'
      ? 'inline-flex items-center gap-1 rounded-full border bg-[#080b10]/85 px-1.5 py-0.5 font-mono text-[10px] font-semibold shadow-lg backdrop-blur-md transition hover:scale-105 hover:bg-[#080b10]'
      : variant === 'table'
        ? 'inline-flex items-center gap-1 rounded-md border bg-white/[0.03] px-1.5 py-0.5 font-mono text-[11px] font-semibold transition hover:bg-white/[0.09]'
        : 'inline-flex items-center gap-1.5 rounded-full border bg-white/[0.05] px-2.5 py-1 font-mono text-xs font-semibold transition hover:bg-white/[0.11]'

  const mlTip = [
    mlPrediction != null
      ? `MovieLens predicted: ${(mlPrediction * 2).toFixed(1)} / 10 (${mlPrediction.toFixed(1)} / 5)`
      : null,
    mlUserRating != null
      ? `Your rating: ${(mlUserRating * 2).toFixed(1)} / 10 (${mlUserRating.toFixed(1)} / 5)`
      : null,
    mlNumRatings && mlNumRatings > 0 ? `${mlNumRatings.toLocaleString()} ratings` : null,
    'Open on MovieLens',
  ]
    .filter(Boolean)
    .join(' · ')

  const imdbTip = [
    hasImdb ? `IMDb ${imdbRating!.toFixed(1)} / 10` : null,
    imdbVotes && imdbVotes > 0 ? `${imdbVotes.toLocaleString()} votes` : null,
    'Open IMDb ratings breakdown',
  ]
    .filter(Boolean)
    .join(' · ')

  const rtTip = [
    rtCritics != null ? `Critics: ${rtCritics}%${rtCertified ? ' (Certified Fresh)' : ''}` : null,
    rtAudience != null ? `Audience: ${rtAudience}%` : null,
    'Open on Rotten Tomatoes',
  ]
    .filter(Boolean)
    .join(' · ')

  return (
    <div
      className={`flex flex-wrap items-center ${variant === 'drawer' ? 'gap-2' : 'gap-1'}`}
      onClick={(e) => e.stopPropagation()}
    >
      {hasMl && (
        <a
          href={mlHref}
          target="_blank"
          rel="noopener noreferrer"
          title={mlTip}
          className={`${pillBase} ${mlTone}`}
        >
          <img
            src={movielensIcon}
            alt="MovieLens"
            className={`${variant === 'drawer' ? 'h-3.5 w-3.5' : 'h-3 w-3'} rounded-[2px]`}
          />
          <span>{mlScore10.toFixed(1)}</span>
          {variant === 'drawer' && mlNumRatings != null && mlNumRatings > 0 && (
            <span className="font-normal text-slate-400">({fmtVotes(mlNumRatings)})</span>
          )}
          {variant === 'drawer' && mlPrediction != null && mlUserRating != null && (
            <span className="font-normal opacity-80">· You {(mlUserRating * 2).toFixed(1)}</span>
          )}
        </a>
      )}

      {hasImdb && (
        <a
          href={imdbHref}
          target="_blank"
          rel="noopener noreferrer"
          title={imdbTip}
          className={`${pillBase} border-[#F5C518]/45 text-slate-100 hover:border-[#F5C518]/80`}
        >
          <span
            className={`rounded-[3px] bg-[#F5C518] px-1 font-sans font-black leading-tight tracking-tighter text-black ${
              variant === 'drawer' ? 'text-[9px]' : 'text-[8px]'
            }`}
          >
            IMDb
          </span>
          <span>{imdbRating!.toFixed(1)}</span>
          {variant === 'drawer' && imdbVotes != null && imdbVotes > 0 && (
            <span className="font-normal text-slate-400">({fmtVotes(imdbVotes)})</span>
          )}
        </a>
      )}

      {hasRt && (
        <a
          href={rtHref}
          target="_blank"
          rel="noopener noreferrer"
          title={rtTip}
          className={`${pillBase} ${
            (rtCritics ?? rtAudience ?? 0) >= 60
              ? 'border-rose-500/45 text-slate-100 hover:border-rose-400/80'
              : 'border-lime-500/40 text-slate-200 hover:border-lime-400/75'
          }`}
        >
          {rtCritics != null && (
            <span className="inline-flex items-center gap-0.5">
              <TomatoIcon
                fresh={rtCritics >= 60}
                className={variant === 'drawer' ? 'h-3.5 w-3.5' : 'h-3 w-3'}
              />
              <span>{rtCritics}%</span>
            </span>
          )}
          {rtAudience != null && (
            <span
              className={`inline-flex items-center gap-0.5 ${rtCritics != null ? 'ml-0.5 text-slate-300' : ''}`}
            >
              <PopcornIcon
                upright={rtAudience >= 60}
                className={variant === 'drawer' ? 'h-3.5 w-3.5' : 'h-3 w-3'}
              />
              <span>{rtAudience}%</span>
            </span>
          )}
        </a>
      )}
    </div>
  )
}
