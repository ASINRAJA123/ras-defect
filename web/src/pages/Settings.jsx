import { useEffect, useState } from 'react'
import { api, site } from '../api.js'
import { Icon, useUnit } from '../ui.jsx'
import System from './System.jsx'

export default function Settings({ status }) {
  const { session, refresh, unlock, run, confirm } = useUnit()
  const [d, setD] = useState(null)
  const [v, setV] = useState(null)
  const [tab, setTab] = useState('Defects')
  const [shot, setShot] = useState(null)
  const [busy, setBusy] = useState(false)
  const load = () => api('/api/settings').then((x) => { setD(x); setV(x.values) }).catch(() => {})
  useEffect(() => { if (session.open) load() }, [session.open])
  useEffect(() => () => shot && URL.revokeObjectURL(shot), [shot])
  if (!session.open || !v)
    return (
      <>
        <div className="head"><h1>Settings</h1></div>
        <div className="locked"><Icon name="lock" size={28} /><p>{site.online && !session.pin_set ? 'Settings are locked. No PIN is set yet: choose it first on the Settings page of the unit in the factory.' : 'Settings are locked with a PIN.'}</p>{(session.pin_set || !site.online) && <button className="main" onClick={unlock}>{session.pin_set ? 'Enter PIN' : 'Choose a PIN'}</button>}</div>
      </>
    )
  const set = (k, x) => setV((o) => ({ ...o, [k]: x }))
  const changed = Object.keys(v).filter((k) => v[k] !== d.values[k])
  const wrong = d.schema.flatMap((g) => g.items).filter((i) => i.type === 'int' && !(Number.isInteger(v[i.key]) && v[i.key] >= i.min && v[i.key] <= i.max))
  const save = async () => {
    const ok = await run(() => api('/api/settings', { method: 'PUT', json: Object.fromEntries(changed.map((k) => [k, v[k]])) }), 'Settings saved')
    if (ok) load()
  }
  const reset = async () => {
    if (!(await confirm('Reset settings', 'All settings except the camera go back to the tested values.', 'Reset'))) return
    if (await run(() => api('/api/settings/reset', { method: 'POST' }), 'Settings were reset')) load()
  }
  const test = async () => {
    setBusy(true)
    const b = await run(() => api('/api/camera/test', { json: { camera_url: v.camera_url }, blob: true }), 'The camera works')
    setShot(b ? URL.createObjectURL(b) : null)
    setBusy(false)
  }
  const input = (i, bare) => {
    const p = { id: i.key, 'aria-label': bare }
    if (i.type === 'bool') return <input {...p} type="checkbox" className="toggle" checked={v[i.key]} onChange={(e) => set(i.key, e.target.checked)} />
    if (i.type === 'choice') return <select {...p} value={v[i.key]} onChange={(e) => set(i.key, e.target.value)}>{i.choices.map((c) => <option key={c} value={c}>{{ '': 'Normal', red: 'Red', yellow: 'Yellow' }[c] ?? c}</option>)}</select>
    if (i.type === 'camera') return <select {...p} value={v[i.key]} onChange={(e) => set(i.key, e.target.value)}>{Object.entries(d.cameras).map(([k, n]) => <option key={k} value={k}>{n}</option>)}</select>
    if (i.type === 'int') return <input {...p} type="number" min={i.min} max={i.max} value={v[i.key] ?? ''} onChange={(e) => set(i.key, e.target.value === '' ? null : Number(e.target.value))} />
    if (i.type === 'time') return <input {...p} type="time" value={v[i.key]} onChange={(e) => e.target.value && set(i.key, e.target.value)} />
    return <input {...p} type="text" spellCheck="false" autoComplete="off" value={v[i.key]} onFocus={(e) => e.target.select()} onChange={(e) => set(i.key, e.target.value)} />
  }
  const defects = d.schema.filter((g) => g.group === 'Defects')
  const group = d.schema.find((g) => g.group === tab)
  return (
    <>
      <div className="head">
        <h1>Settings</h1>
        <div className="row wrap">
          <button onClick={reset}>Reset to tested values</button>
        </div>
      </div>
      <div className="tabs" role="tablist">{['Defects', 'General', 'Shifts', 'Saving', 'Camera', ...(site.online ? [] : ['PIN']), 'System'].map((t) => <button key={t} role="tab" aria-selected={t === tab} onClick={() => setTab(t)}>{t}</button>)}</div>

      {tab === 'Defects' && (
        <section className="panel">
          <div className="scroll"><table className="kinds">
            <thead><tr><th>Defect</th><th>Check</th><th>Alarm</th><th>Sensitivity</th></tr></thead>
            <tbody>{defects.map((g) => {
              const [on, alarm, sens] = g.items
              return (
                <tr key={g.kind} className={v[on.key] ? '' : 'offrow'}>
                  <td><strong>{g.sub}</strong><span className="soft">{g.help}</span></td>
                  <td>{input(on, `Check ${g.sub}`)}</td>
                  <td>{input(alarm, `Alarm for ${g.sub}`)}</td>
                  <td><div className="level"><input type="range" min="1" max="5" aria-label={`Sensitivity for ${g.sub}`} value={v[sens.key]} onChange={(e) => set(sens.key, Number(e.target.value))} /><span>{['', 'Only strong', 'Lower', 'Tested', 'Higher', 'Also weak'][v[sens.key]]}</span></div></td>
                </tr>
              )
            })}</tbody>
          </table></div>
        </section>
      )}
      {group && tab !== 'Defects' && (
        <section className="panel form">
          {group.items.filter((i) => !(site.online && i.key === 'camera_url')).map((i) => (
            <div key={i.key} className="setting">
              <label htmlFor={i.key}>{i.label}</label>
              <div>{input(i)} {i.unit && <span className="soft">{i.unit}</span>}</div>
              <p className="soft">{i.help}{i.type === 'int' && ` Between ${i.min} and ${i.max}.`}{wrong.includes(i) && <span className="error"> This value is not allowed.</span>}</p>
            </div>
          ))}
          {tab === 'Camera' && !site.online && (
            <div className="setting"><span>Test</span><div><button onClick={test} disabled={busy}>{busy ? 'Connecting' : 'Test this camera'}</button>{shot && <img className="test" src={shot} alt="Picture from the camera" />}</div><p className="soft">Shows one picture from the address above. Nothing is changed.</p></div>
          )}
        </section>
      )}
      {tab === 'PIN' && <Pin />}
      {tab === 'System' && <System status={status} />}

      {changed.length > 0 && (
        <div className="savebar"><span>{changed.length} {changed.length === 1 ? 'change' : 'changes'} not saved</span><button onClick={() => setV(d.values)}>Undo</button><button className="main" disabled={wrong.length > 0} onClick={save}>Save</button></div>
      )}
    </>
  )
}

function Pin() {
  const { run, say } = useUnit()
  const [a, setA] = useState('')
  const [b, setB] = useState('')
  const save = async (e) => {
    e.preventDefault()
    if (a !== b) return say('The two PINs are not the same', true)
    if (await run(() => api('/api/pin', { json: { pin: a } }), 'PIN changed')) { setA(''); setB('') }
  }
  const p = { type: 'password', inputMode: 'numeric', maxLength: 12, autoComplete: 'off' }
  return (
    <form className="panel form" onSubmit={save}>
      <label className="field">New PIN, 4 to 12 digits<input {...p} value={a} onChange={(e) => setA(e.target.value)} /></label>
      <label className="field">New PIN again<input {...p} value={b} onChange={(e) => setB(e.target.value)} /></label>
      <div><button className="main" disabled={a.length < 4}>Change PIN</button></div>
    </form>
  )
}
