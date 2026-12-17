import { useEffect, useState } from 'react'
import { api, clock, day, KIND, site, span, where } from '../api.js'
import { Alarm, DefectDialog, useReview, useUnit } from '../ui.jsx'

/** In the factory the pictures come through a WebSocket; the next one is sent only after this one is shown, so a slow phone
 *  never falls behind. Online, or when the WebSocket does not work, single pictures are asked for. */
function Picture({ ok }) {
  const [src, setSrc] = useState(null)
  useEffect(() => {
    let gone = false
    let url, ws, timer
    const show = (b) => {
      const u = URL.createObjectURL(b)
      setSrc(u)
      if (url) URL.revokeObjectURL(url)
      url = u
    }
    const single = async (left = 30) => {
      let wait = 1500
      const began = Date.now()
      if (!document.hidden) {
        try {
          const b = await api('/api/live.jpg', { blob: true })
          if (gone) return
          show(b)
          wait = site.online ? Math.max(100, 1000 - (Date.now() - began)) : 300
        } catch { /* the next try follows */ }
      }
      if (gone) return
      if (site.online || left > 0) timer = setTimeout(single, wait, left - 1)
      else stream()
    }
    let failed = 0
    const stream = () => {
      if (gone) return
      if (document.hidden) { timer = setTimeout(stream, 1000); return }
      ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/live.ws`)
      ws.binaryType = 'blob'
      ws.onmessage = (m) => {
        failed = 0
        show(m.data)
        if (document.hidden) ws.close()
        else ws.send('next')
      }
      ws.onclose = () => {
        if (gone) return
        failed += 1
        if (failed > 2) single()
        else timer = setTimeout(stream, 1500)
      }
    }
    if (site.online) single()
    else stream()
    return () => {
      gone = true
      clearTimeout(timer)
      if (ws) ws.close()
      if (url) URL.revokeObjectURL(url)
    }
  }, [])
  return (
    <div className={`screen ${ok ? '' : 'old'}`}>
      {src ? <img src={src} alt="Live picture with rows and marked defects" /> : <p>Waiting for the first picture</p>}
    </div>
  )
}

export default function Live({ status: s }) {
  const [open, setOpen] = useState(null)
  const { run } = useUnit()
  const review = useReview(setOpen)
  if (!s) return <p className="soft">Loading</p>
  const t = s.today || {}
  const on = (t.RUNNING || 0) + (t.STOPPED || 0)
  const L = s.learn
  return (
    <>
      {!s.camera_set && <Banner tone="yellow" title="No camera address yet" text="Enter it on the Settings page." link="settings" />}
      {s.camera_set && s.alive && !s.camera && <Banner tone="red" title="Camera lost" text={`Trying to connect again, for ${span(s.now - s.since)} already. Cloth that passes now is not checked.`} />}
      {s.state === 'OFFLINE' && <Banner tone="red" title="The unit in the factory is not connected" text={s.offline_since ? `Last seen ${day(s.offline_since)}, ${clock(s.offline_since)}. It goes on checking by itself and sends the results later.` : 'It did not send anything yet.'} />}
      {!s.alive && s.state !== 'OFFLINE' && <Banner tone="yellow" title="The inspection is starting" text="This takes a few seconds." />}
      {s.alive && s.camera_moved && <Banner tone="red" title="The camera was moved" text="Put it back in its old position. Results are not safe until then." />}
      {s.alive && s.mismatch && <Banner tone="red" title="The cloth does not match this pattern" text="Choose the right pattern or learn a new one. No defects are saved until then." link="patterns" />}
      {s.alive && s.doubt && !s.mismatch && <Banner tone="yellow" title="Is this the right pattern?" text="The cloth fits the chosen pattern only partly. Please check it." link="patterns" />}
      {s.stop_warning && <Banner tone="yellow" title={`Machine stopped for ${span(s.now - s.since)}`} text="Longer than the time allowed in the settings." />}
      {s.alive && s.camera && s.covered && <Banner tone="yellow" title="View blocked" text="Somebody or something is in front of the cloth. Covered rows count as not checked." />}
      {s.alive && s.camera_set && !s.pattern && !L && <Banner tone="yellow" title="No pattern chosen" text="Choose a saved pattern or learn a new one." link="patterns" />}
      {L && <Banner tone="yellow" title={L.done ? `New pattern “${L.name}” is ready` : `Learning “${L.name}”: ${Math.round(100 * L.progress)} %`} text={L.done ? 'Confirm it on the Patterns page.' : L.waiting ? 'Waiting until the machine runs.' : `${L.step}. Keep the cloth running.`} link="patterns" />}
      {s.learn_error && <Banner tone="red" title="Learning did not work" text={s.learn_error} link="patterns" />}

      <section className="tiles" aria-label="Today">
        <Tile label="Machine" value={{ RUNNING: 'Running', STOPPED: 'Stopped', 'NO CAMERA': 'No camera', UNKNOWN: 'Cannot see', OFFLINE: 'Not connected' }[s.state] || 'Starting'} sub={s.alive ? `for ${span(s.now - (s.since || s.now))}` : ''} />
        <Tile label="Running today" value={span(t.RUNNING || 0)} sub={on ? `${Math.round((100 * (t.RUNNING || 0)) / on)} % of seen time` : 'no data yet'} />
        <Tile label="Stopped today" value={span(t.STOPPED || 0)} sub={t['NO CAMERA'] > 1 ? `no camera for ${span(t['NO CAMERA'])}` : 'camera always connected'} />
        <Tile label="Red alarms today" value={t.red || 0} sub={`${t.yellow || 0} yellow`} hot={t.red > 0} />
        <Tile label={s.kind === 'vertical' ? 'Section' : 'Row'} value={s.row ?? '–'} sub={s.pattern ? `${KIND[s.kind]}, job ${s.job}` : 'no pattern'} />
      </section>

      <div className="split">
        <Picture ok={s.alive && s.camera} />
        <aside className="panel">
          <header><h2>Latest defects</h2><a href="#/log">All</a></header>
          {s.last?.length ? (
            <ul className="list">
              {s.last.map((d) => (
                <li key={d.id}>
                  <button onClick={() => setOpen(d)}>
                    {d.pictures ? <img src={`/images/${d.id}/close.jpg`} alt="" /> : <span className="none" />}
                    <span><strong>{d.name}</strong><span className="soft">{where(d)}</span><span className="soft">{clock(d.ts)}</span></span>
                    <Alarm value={d.alarm} />
                  </button>
                </li>
              ))}
            </ul>
          ) : <p className="soft pad">No defects found yet.</p>}
        </aside>
      </div>
      {open && <DefectDialog d={open} onClose={() => setOpen(null)} onReview={review} />}
    </>
  )
}

const Tile = ({ label, value, sub, hot }) => (
  <div className="tile"><span className="label">{label}</span><strong className={hot ? 'hot' : ''}>{value}</strong><span className="soft">{sub}</span></div>
)

const Banner = ({ tone, title, text, link }) => (
  <div className={`banner ${tone}`} role={tone === 'red' ? 'alert' : 'status'}>
    <div><strong>{title}</strong><span>{text}</span></div>
    {link && <a className="button" href={`#/${link}`}>Open {link}</a>}
  </div>
)
