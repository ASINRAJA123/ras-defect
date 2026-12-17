import { useEffect, useState } from 'react'
import logo from './logo.png'
import { useApi } from './api.js'
import { Icon, Login, UnitProvider, useUnit } from './ui.jsx'
import { api } from './api.js'
import Live from './pages/Live.jsx'
import Log from './pages/Log.jsx'
import Patterns from './pages/Patterns.jsx'
import Settings from './pages/Settings.jsx'

const PAGES = { live: ['Live', Live], log: ['Daily log', Log], patterns: ['Patterns', Patterns], settings: ['Settings', Settings] }
const now = () => (PAGES[location.hash.slice(2)] ? location.hash.slice(2) : 'live')
const STATE = { RUNNING: ['Running', 'run'], STOPPED: ['Stopped', 'stop'], UNKNOWN: ['Cannot see', 'off'], STARTING: ['Starting', 'off'], 'NO CAMERA': ['Camera lost', 'warn'], OFFLINE: ['Unit offline', 'warn'] }

function Frame() {
  const [page, setPage] = useState(now)
  const { session, refresh } = useUnit()
  const { data, error } = useApi('/api/status', 1000)
  useEffect(() => { if (session.online && error?.status === 401) refresh() }, [error])
  useEffect(() => {
    const f = () => setPage(now())
    addEventListener('hashchange', f)
    return () => removeEventListener('hashchange', f)
  }, [])
  const [name, Page] = PAGES[page]
  useEffect(() => { document.title = `${name} – Creozen` }, [name])
  const [word, tone] = error ? ['No connection', 'warn'] : STATE[data?.state] || ['…', 'off']
  return (
    <div className="app">
      <header className="top">
        <img src={logo} alt="creozen" height="24" />
        <span className="line">Cloth inspection</span>
        <span className="grow" />
        {data?.pattern && <span className="pat">{data.pattern}</span>}
        <span className={`state ${tone}`}><i />{word}</span>
        {session.open && <button className="icon" title={session.online ? 'Log out' : 'Lock settings'} aria-label={session.online ? 'Log out' : 'Lock settings'} onClick={() => api('/api/logout', { method: 'POST' }).then(refresh)}><Icon name="lock" /></button>}
      </header>
      <nav aria-label="Pages">
        {Object.entries(PAGES).map(([k, [n]]) => (
          <a key={k} href={`#/${k}`} aria-current={k === page ? 'page' : undefined}><Icon name={k} /><span>{n}</span></a>
        ))}
      </nav>
      <main><Page status={data} key={page} /></main>
    </div>
  )
}

/** Online everything needs the password; at the unit only settings and patterns need the PIN. */
function Door() {
  const { session } = useUnit()
  if (!session.known) return null
  return session.online && !session.open ? <Login /> : <Frame />
}

export default () => <UnitProvider><Door /></UnitProvider>
