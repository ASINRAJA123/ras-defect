import { useCallback, useEffect, useRef, useState } from 'react'

/** The online page (Vercel) asks less often than the page of the unit, and not at all while it is hidden. */
export const site = { online: false }

export async function api(path, options = {}) {
  const o = { ...options }
  if (o.json !== undefined) {
    o.method = o.method || 'POST'
    o.headers = { 'Content-Type': 'application/json' }
    o.body = JSON.stringify(o.json)
  }
  let r
  try {
    r = await fetch(path, o)
  } catch {
    throw new Error('No connection to the unit')
  }
  if (o.blob && r.ok) return r.blob()
  const d = await r.json().catch(() => ({}))
  if (!r.ok) {
    const e = new Error(d.error || 'Something went wrong')
    e.status = r.status
    throw e
  }
  return d
}

/** Loads a path now and again every `ms`. Keeps the last good answer when one request fails. */
export function useApi(path, ms = 0) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const current = useRef(path)
  const load = useCallback(async () => {
    if (!path) return
    try {
      const d = await api(path)
      if (current.current === path) {
        setData(d)
        setError(null)
      }
    } catch (e) {
      if (current.current === path) setError(e)
    }
  }, [path])
  useEffect(() => {
    current.current = path
    let timer
    let gone = false
    const run = async () => {
      if (!(site.online && document.hidden)) await load()
      if (!gone && ms) timer = setTimeout(run, site.online ? Math.max(5000, ms * 3) : ms)
    }
    run()
    return () => {
      gone = true
      clearTimeout(timer)
    }
  }, [path, ms, load])
  return { data, error, reload: load }
}

const two = (n) => String(n).padStart(2, '0')
export const clock = (s) => {
  const d = new Date(s * 1000)
  return `${two(d.getHours())}:${two(d.getMinutes())}:${two(d.getSeconds())}`
}
export const day = (s) => {
  const d = new Date(s * 1000)
  return `${two(d.getDate())} ${d.toLocaleString('en', { month: 'short' })}`
}
export const span = (s) => {
  s = Math.max(0, Math.round(s))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  return h ? `${h} h ${two(m)} min` : m ? `${m} min ${two(s % 60)} s` : `${s} s`
}
export const where = (d, kind) => {
  const word = /^(part|line|left|right)/.test(d.place) || kind === 'vertical' ? 'Section' : 'Row'
  return `${word} ${d.row}${d.row_end > d.row ? `–${d.row_end}` : ''} · ${d.place}`
}
export const iso = (d) => `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`
export const KIND = { box: 'Boxes', vertical: 'Vertical lines', horizontal: 'Horizontal lines' }
