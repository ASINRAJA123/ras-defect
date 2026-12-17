import { api, clock, day, span, useApi } from '../api.js'
import { useUnit } from '../ui.jsx'

const gb = (b) => `${(b / 1e9).toFixed(1)} GB`

export default function System({ status: s }) {
  const { data: h } = useApi('/api/system', 5000)
  const { run, confirm } = useUnit()
  const restart = async () => {
    if (await confirm('Restart inspection', 'The inspection stops for a few seconds. Cloth that passes meanwhile is not checked.', 'Restart')) run(() => api('/api/system/restart', { method: 'POST' }), 'Restarting')
  }
  if (!h || !s) return <p className="soft">Loading</p>
  const skew = Math.abs(Date.now() / 1000 - s.now)
  const rows = [
    ['Camera', s.camera ? 'Connected' : 'Not connected', s.camera],
    ['Camera reconnects since start', s.reconnects ?? '–'],
    ['Time per picture', s.ms ? `${s.ms} ms (limit 200 ms)` : '–', !s.ms || s.ms < 170],
    ['Pictures checked', s.pictures ?? '–'],
    ['Pictures skipped', s.dropped ?? '–'],
    ['Running since', s.uptime ? span(s.uptime) : '–'],
    ['Temperature', h.temperature ? `${h.temperature.toFixed(0)} °C` : 'not available here', !h.temperature || h.temperature < 80],
    ['Free memory', h.memory_free ? `${gb(h.memory_free)} of ${gb(h.memory_total)}` : 'not available here', !h.memory_free || h.memory_free > 3e8],
    ['Free disk', `${gb(h.disk_free)} of ${gb(h.disk_total)}`, h.disk_free > 2e9],
    ['Defects saved', h.pictures],
    ['Clock of the unit', `${day(s.now)}, ${clock(s.now)}${skew > 120 ? ' – different from this device' : ''}`, skew < 120],
  ]
  return (
    <>
      <div><button onClick={restart}>Restart inspection</button></div>
      <div className="halves">
        <section className="panel">
          <header><h2>Health</h2></header>
          <table><tbody>{rows.map(([k, v, ok]) => <tr key={k}><th>{k}</th><td className={ok === false ? 'error' : ''}>{v}</td></tr>)}</tbody></table>
        </section>
        <section className="panel">
          <header><h2>What happened</h2></header>
          <ul className="events">{h.events.map((e, i) => <li key={i} className={e.level}><span className="soft">{day(e.ts)}, {clock(e.ts)}</span><span>{e.text}</span></li>)}</ul>
        </section>
      </div>
    </>
  )
}
