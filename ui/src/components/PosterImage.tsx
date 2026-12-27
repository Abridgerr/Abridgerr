import { useState } from 'react'
import { Film, Tv } from 'lucide-react'

interface Props {
  src: string
  alt: string
  kind?: 'movie' | 'show'
  className?: string
}

export function PosterImage({ src, alt, kind = 'movie', className = '' }: Props) {
  const [failed, setFailed] = useState(false)
  const [loaded, setLoaded] = useState(false)

  if (failed || !src) {
    return (
      <div
        className={`flex flex-col items-center justify-center bg-gradient-to-br from-slate-800/90 to-slate-950 text-slate-500 ${className}`}
      >
        {kind === 'show' ? <Tv className="h-8 w-8 opacity-40" /> : <Film className="h-8 w-8 opacity-40" />}
        <span className="mt-2 line-clamp-2 px-3 text-center text-xs font-medium text-slate-400">
          {alt}
        </span>
      </div>
    )
  }

  return (
    <div className={`relative overflow-hidden bg-slate-900 ${className}`}>
      {!loaded && (
        <div className="absolute inset-0 bg-gradient-to-br from-slate-800/70 to-slate-900 animate-pulse" />
      )}
      <img
        src={src}
        alt={alt}
        loading="lazy"
        onLoad={() => setLoaded(true)}
        onError={() => setFailed(true)}
        className={`h-full w-full object-cover transition-opacity duration-300 ${
          loaded ? 'opacity-100' : 'opacity-0'
        }`}
      />
    </div>
  )
}
