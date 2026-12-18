import { createContext, useContext, useEffect, useRef, useState } from 'react'
import { api, clock, day, site, where } from './api.js'
import zen from './zenlinen.png'
import creozen from './logo.png'

const paths = {
  live: 'M3 5h18v12H3zM8 21h8M12 17v4',
  defects: 'M12 3 2.5 20h19zM12 10v4M12 17.2v.1',
  patterns: 'M4 4h16v16H4zM4 12h16M12 4v16',
  log: 'M5 20V11M12 20V4M19 20v-6',
  settings: 'M4 7h9M17 7h3M4 17h3M11 17h9M15 4.5v5M9 14.5v5',
  system: 'M6 6h12v12H6zM9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4',
  close: 'M6 6l12 12M18 6 6 18',
  lock: 'M6 11h12v9H6zM9 11V7a3 3 0 0 1 6 0v4',
  left: 'M15 5l-7 7 7 7',
  right: 'M9 5l7 7-7 7',
  check: 'M4 12.5 9.5 18 20 7',
}
export const Icon = ({ name, size = 20 }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="square" aria-hidden="true">
    <path d={paths[name]} />
  </svg>
)

const Ctx = createContext(null)
export const useUnit = () => useContext(Ctx)

export function Dialog({ title, onClose, children, wide }) {
  const box = useRef(null)
  useEffect(() => {
    const before = document.activeElement
    box.current?.querySelector('input, button:not(.x)')?.focus()
    const key = (e) => e.key === 'Escape' && onClose()
    addEventListener('keydown', key)
    return () => {
      removeEventListener('keydown', key)
      before?.focus?.()
    }
  }, [])
  return (
    <div className="shade" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className={`dialog ${wide ? 'wide' : ''}`} role="dialog" aria-modal="true" aria-label={title} ref={box}>
        <header>
          <h2>{title}</h2>
          <button className="icon x" onClick={onClose} aria-label="Close"><Icon name="close" /></button>
        </header>
        {children}
      </div>
    </div>
  )
}

/** PIN, messages and confirmations, available on every page. */
export function UnitProvider({ children }) {
  const [session, setSession] = useState({ open: false, pin_set: true })
  const [ask, setAsk] = useState(null) // what to do after the right PIN
  const [sure, setSure] = useState(null)
  const [note, setNote] = useState(null)
  const refresh = () => api('/api/session').then((s) => { site.online = !!s.online; setSession({ ...s, known: true }) }).catch(() => setSession((s) => ({ ...s, known: true })))
  useEffect(() => void refresh(), [])
  useEffect(() => {
    if (!note) return
    const t = setTimeout(() => setNote(null), note.bad ? 7000 : 3500)
    return () => clearTimeout(t)
  }, [note])

  const say = (text, bad = false) => setNote({ text, bad })
  /** Runs something that needs the PIN; asks for it when needed. */
  const run = async (job, done) => {
    try {
      const r = await job()
      if (done) say(done)
      return r
    } catch (e) {
      if (e.status === 401 && site.online) return void refresh()
      if (e.status === 401 || e.status === 423) {
        setSession((s) => ({ ...s, open: false }))
        return new Promise((ok) => setAsk({ go: () => run(job, done).then(ok), no: () => ok(undefined) }))
      }
      say(e.message, true)
    }
  }
  const unlock = () => new Promise((ok) => setAsk({ go: () => ok(true), no: () => ok(false) }))
  const confirm = (title, text, button) => new Promise((ok) => setSure({ title, text, button, ok }))
  const end = (v) => {
    sure.ok(v)
    setSure(null)
  }
  return (
    <Ctx.Provider value={{ session, refresh, run, say, unlock, confirm }}>
      {children}
      {ask && (
        <PinDialog
          first={!session.pin_set && !site.online}
          onClose={() => { ask.no(); setAsk(null) }}
          onOpen={async () => { const a = ask; setAsk(null); await refresh(); a.go() }}
        />
      )}
      {sure && (
        <Dialog title={sure.title} onClose={() => end(false)}>
          <p>{sure.text}</p>
          <div className="row end">
            <button onClick={() => end(false)}>Cancel</button>
            <button className="main" onClick={() => end(true)}>{sure.button}</button>
          </div>
        </Dialog>
      )}
      <div className="notes" role="status" aria-live="polite">{note && <div className={note.bad ? 'note bad' : 'note'}>{note.text}</div>}</div>
    </Ctx.Provider>
  )
}

export function Login() {
  const { refresh } = useUnit()
  const [pin, setPin] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const send = async (e) => {
    e.preventDefault()
    setBusy(true)
    try {
      await api('/api/login', { json: { pin } })
      await refresh()
    } catch (x) {
      setError(x.message)
      setPin('')
    }
    setBusy(false)
  }
  return (
    <main className="login">
      <form className="panel" onSubmit={send}>
        <Brand />
        <h1>Cloth inspection</h1>
        <label className="field">Password<input type="password" autoComplete="current-password" autoFocus value={pin} onChange={(e) => setPin(e.target.value)} /></label>
        {error && <p className="error" role="alert">{error}</p>}
        <button className="main" disabled={busy || !pin}>{busy ? 'Please wait' : 'Log in'}</button>
      </form>
    </main>
  )
}

export const Brand = () => (
  <span className="brand">
    <img src={zen} alt="Zen Linen" className="zen" />
    <span className="by">Powered by <img src={creozen} alt="Creozen" /></span>
  </span>
)

function PinDialog({ first, onClose, onOpen }) {
  const [pin, setPin] = useState('')
  const [again, setAgain] = useState('')
  const [error, setError] = useState('')
  const send = async (e) => {
    e.preventDefault()
    if (first && pin !== again) return setError('The two PINs are not the same')
    try {
      await api(site.online ? '/api/unlock' : '/api/login', { json: { pin } })
      onOpen()
    } catch (x) {
      setError(x.message)
      setPin('')
    }
  }
  const box = { type: 'password', inputMode: 'numeric', maxLength: 12, autoComplete: 'off' }
  return (
    <Dialog title={first ? 'Choose a PIN' : 'Enter PIN'} onClose={onClose}>
      <form onSubmit={send}>
        {first && <p>Settings and patterns are protected with a PIN. Choose 4 to 12 digits.</p>}
        <label className="field">PIN<input {...box} value={pin} onChange={(e) => setPin(e.target.value)} /></label>
        {first && <label className="field">PIN again<input {...box} value={again} onChange={(e) => setAgain(e.target.value)} /></label>}
        {error && <p className="error" role="alert">{error}</p>}
        <div className="row end">
          <button type="button" onClick={onClose}>Cancel</button>
          <button className="main" disabled={pin.length < 4}>{first ? 'Save PIN' : 'Open'}</button>
        </div>
      </form>
    </Dialog>
  )
}

export const Alarm = ({ value }) => <span className={`alarm ${value}`}>{value === 'red' ? 'Red' : 'Yellow'}</span>

export function DefectCard({ d, onOpen }) {
  return (
    <button className="card defect" onClick={() => onOpen(d)}>
      <div className="shot">
        {d.pictures ? <img src={`/images/${d.id}/close.jpg`} alt="" loading="lazy" /> : <span>No picture</span>}
        <Alarm value={d.alarm} />
        {d.review && <span className={`review ${d.review}`}>{d.review === 'real' ? 'Real' : 'False alarm'}</span>}
      </div>
      <strong>{d.name}</strong>
      <span className="soft">{where(d)}</span>
      <span className="soft">{day(d.ts)}, {clock(d.ts)}</span>
    </button>
  )
}

/** A short note of a person, on every line of the log. Enter or a click beside it saves, Escape leaves it as it was. */
export function Remark({ table, id, value, name, done }) {
  const { run } = useUnit()
  const [text, setText] = useState(null) // null = not being written
  const [busy, setBusy] = useState(false)
  const [kept, setKept] = useState(null) // shown until the next answer brings it
  useEffect(() => setKept(null), [value])
  const now = kept ?? value ?? ''
  const save = async () => {
    const v = (text ?? '').trim().replace(/\s+/g, ' ')
    if (busy || text === null) return
    if (v === now) return setText(null)
    setBusy(true)
    const ok = await run(() => api(`/api/${table}/${id}/remark`, { json: { remark: v } }))
    setBusy(false)
    if (!ok) return // the text stays, so it can be sent again
    setKept(v)
    setText(null)
    done?.()
  }
  if (text === null) return <button className={now ? 'remark' : 'remark none'} aria-label={now ? `Change remark of ${name}: ${now}` : `Add remark to ${name}`} onClick={() => setText(now)}>{now || 'Add remark'}</button>
  return <input className="remark" type="text" maxLength="300" autoFocus aria-label={`Remark for ${name}`} placeholder="For example: thread changed" value={text} disabled={busy}
    onChange={(e) => setText(e.target.value)} onBlur={save} onKeyDown={(e) => { e.stopPropagation(); e.key === 'Enter' ? save() : e.key === 'Escape' && setText(null) }} />
}

export function DefectDialog({ d, onClose, onReview, onStep, onRemark }) {
  const [view, setView] = useState('marked')
  useEffect(() => {
    if (!onStep) return
    const key = (e) => e.key === 'ArrowLeft' ? onStep(-1) : e.key === 'ArrowRight' ? onStep(1) : null
    addEventListener('keydown', key)
    return () => removeEventListener('keydown', key)
  }, [onStep])
  const names = { marked: 'Marked', close: 'Close-up', ...(site.online ? {} : { clean: 'Without mark' }) }
  return (
    <Dialog title={d.name} onClose={onClose} wide>
      <div className="big">{d.pictures ? <img src={`/images/${d.id}/${view}.jpg`} alt={`${d.name}, ${names[view]}`} /> : <p>There is no picture: deleted to save space, or lost in a power cut.</p>}</div>
      <div className="row wrap">
        <div className="switch" role="group" aria-label="Picture">
          {Object.entries(names).map(([k, n]) => <button key={k} className={view === k ? 'on' : ''} aria-pressed={view === k} onClick={() => setView(k)}>{n}</button>)}
        </div>
        {onStep && <div className="switch"><button aria-label="Newer defect" onClick={() => onStep(-1)}><Icon name="left" size={16} /></button><button aria-label="Older defect" onClick={() => onStep(1)}><Icon name="right" size={16} /></button></div>}
        <span className="grow" />
        <button className={d.review === 'real' ? 'main' : ''} aria-pressed={d.review === 'real'} onClick={() => onReview(d, d.review === 'real' ? '' : 'real')}>Real defect</button>
        <button className={d.review === 'false' ? 'main' : ''} aria-pressed={d.review === 'false'} onClick={() => onReview(d, d.review === 'false' ? '' : 'false')}>False alarm</button>
      </div>
      <dl>
        <div><dt>Place</dt><dd>{where(d)}</dd></div>
        <div><dt>Time</dt><dd>{day(d.ts)}, {clock(d.ts)}</dd></div>
        <div><dt>Alarm</dt><dd><Alarm value={d.alarm} /></dd></div>
        <div><dt>Strength</dt><dd>{strength(d)}</dd></div>
        <div><dt>Pattern</dt><dd>{d.pattern}</dd></div>
        <div><dt>Job</dt><dd>{d.job_id}</dd></div>
        <div><dt>Remark</dt><dd><Remark key={d.id} table="defects" id={d.id} value={d.remark} name={d.name} done={onRemark} /></dd></div>
      </dl>
    </Dialog>
  )
}

const strength = (d) => {
  const v = d.strength
  if (['missing_stitch', 'stitch_gap'].includes(d.kind)) return `${Math.round(100 * v)} % of the stitch is gone`
  if (['extra_line', 'cloth_join'].includes(d.kind)) return `${Math.round(100 * Math.min(v, 1))} % of the cloth width`
  if (d.kind === 'heavy_stitch') return `${v.toFixed(1)} times normal`
  if (d.kind === 'colour_stain') return `colour ${v.toFixed(1)} steps off`
  if (d.kind === 'no_filling') return `${Math.round(100 * v)} % of the stitch lines are flat`
  if (d.kind === 'open_edge') return `${Math.round(100 * v)} % of the edge line is lost`
  return `${v.toFixed(1)} % darker than normal`
}

export function useReview(change) {
  const { say } = useUnit()
  return async (d, review) => {
    try {
      await api(`/api/defects/${d.id}/review`, { json: { review } })
      change({ ...d, review })
    } catch (e) {
      say(e.message, true)
    }
  }
}
