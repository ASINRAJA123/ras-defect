import { useEffect, useRef, useState } from 'react'
import { api, day, KIND, site, useApi } from '../api.js'
import { Dialog, useUnit } from '../ui.jsx'

const mb = (n) => `${Math.round(n / 1e6)} MB`
const mmss = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`

/** Record new cloth now, make a pattern from the video later. */
function Recorder() {
  const { data, reload } = useApi('/api/recordings', 3000)
  const { run, confirm } = useUnit()
  const [ask, setAsk] = useState(false)
  const [name, setName] = useState('')
  const [now, setNow] = useState(Date.now() / 1000)
  const A = data?.active
  useEffect(() => { if (!A) return; const t = setInterval(() => setNow(Date.now() / 1000), 1000); return () => clearInterval(t) }, [A])
  const start = async (e) => {
    e.preventDefault()
    if (await run(() => api('/api/recordings/start', { json: { name } }), 'Recording started')) { setAsk(false); setName(''); reload() }
  }
  const stop = async () => { await run(() => api('/api/recordings/stop', { method: 'POST' }), 'Recording saved'); reload() }
  const remove = async (f) => {
    if (!(await confirm('Delete recording', `“${f.name}” will be deleted.`, 'Delete'))) return
    await run(() => api(`/api/recordings/${encodeURIComponent(f.file)}`, { method: 'DELETE' }), 'Recording deleted')
    reload()
  }
  return (
    <section className="panel learn">
      <header>
        <h2>Record new cloth</h2>
        {A ? <span className="rec">● Recording “{A.name}” {mmss(now - A.started)} / {mmss(A.max)}</span> : null}
      </header>
      <p className="soft">When a new pattern comes, record 3 to 10 minutes of running cloth. It is saved here and made into a pattern later. Checking goes on as usual.</p>
      <div className="row wrap">
        {A ? <button className="main" onClick={stop}>■ Stop and save</button>
          : ask ? (
            <form className="row wrap" onSubmit={start}>
              <input value={name} maxLength={60} required placeholder="Name of the cloth, e.g. Box 12" onChange={(e) => setName(e.target.value)} />
              <button type="button" onClick={() => setAsk(false)}>Cancel</button>
              <button className="main" disabled={!name.trim()}>● Start recording</button>
            </form>)
            : <button className="main" onClick={() => setAsk(true)}>● Record new cloth</button>}
      </div>
      {!!data?.files?.length && (
        <table className="recs">
          <tbody>
            {data.files.map((f) => (
              <tr key={f.file}>
                <td><strong>{f.name}</strong></td>
                <td className="soft">{day(f.time)} {new Date(f.time * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</td>
                <td className="soft">{mb(f.size)}</td>
                <td className="soft">Waiting to be made into a pattern</td>
                <td className="row end">
                  <a className="button" href={`/api/recordings/${encodeURIComponent(f.file)}/download`}>Download</a>
                  {!(A && f.file.endsWith(`${A.name}.mkv`)) && <button onClick={() => remove(f)}>Delete</button>}
                </td>
              </tr>))}
          </tbody>
        </table>)}
    </section>
  )
}

/** Small drawing of the pattern: its real lines, scaled. */
function Sketch({ p }) {
  const a = p.x[0] ?? 0
  const w = (p.x.at(-1) ?? 1) - a || 1
  const k = 240 / w
  const rows = p.kind === 'vertical' ? [] : Array.from({ length: Math.floor(96 / (p.row_px * k)) + 1 }, (_, i) => 10 + i * p.row_px * k)
  return (
    <svg className="sketch" viewBox="0 0 260 110" role="img" aria-label={`${KIND[p.kind]}, ${p.lines} lines`}>
      <rect x="10" y="4" width="240" height="102" fill="#fff" />
      {p.kind !== 'horizontal' && p.x.map((x) => <line key={x} x1={10 + (x - a) * k} x2={10 + (x - a) * k} y1="4" y2="106" />)}
      {rows.map((y) => <line key={y} x1="10" x2="250" y1={y} y2={y} />)}
    </svg>
  )
}

export default function Patterns({ status: s }) {
  const { data, reload } = useApi('/api/patterns', 4000)
  const { run, confirm, say } = useUnit()
  const [dialog, setDialog] = useState(null)
  const [name, setName] = useState('')
  const [file, setFile] = useState(null)
  const [busy, setBusy] = useState(false)
  const input = useRef(null)
  const L = s?.learn
  const V = s?.video_job
  const close = () => { if (!busy) { setDialog(null); setFile(null); setName('') } }

  const use = async (p) => {
    if (s?.pattern && !(await confirm('Change pattern', `The current job ends and a new job starts with “${p.name}”.`, 'Use this pattern'))) return
    await run(() => api(`/api/patterns/${p.id}/use`, { method: 'POST' }), `Checking with “${p.name}”`)
    setTimeout(reload, 800)
  }
  const remove = async (p) => {
    if (!(await confirm('Delete pattern', `“${p.name}” will be deleted. Download it first if you may need it again.`, 'Delete'))) return
    await run(() => api(`/api/patterns/${p.id}`, { method: 'DELETE' }), 'Pattern deleted')
    reload()
  }
  const send = async (e) => {
    e.preventDefault()
    setBusy(true)
    let ok
    if (dialog.kind === 'learn') ok = await run(() => api('/api/learn', { json: { name } }), 'Learning starts now')
    if (dialog.kind === 'rename') ok = await run(() => api(`/api/patterns/${dialog.p.id}/rename`, { json: { name } }), 'Name changed')
    if (dialog.kind === 'file' || dialog.kind === 'video') {
      const path = dialog.kind === 'file' ? '/api/patterns/upload' : '/api/patterns/video'
      ok = await run(() => {
        const d = new FormData()
        if (dialog.kind === 'video') d.append('name', name)
        d.append('file', file)
        return api(path, { method: 'POST', body: d })
      }, dialog.kind === 'file' ? 'Pattern uploaded' : 'Video uploaded. Studying it now.')
    }
    setBusy(false)
    if (ok) { setDialog(null); setFile(null); setName(''); reload() }
  }
  const upload = dialog?.kind === 'file' || dialog?.kind === 'video'
  const titles = { learn: 'Learn new pattern', rename: 'Rename pattern', file: 'Upload pattern file', video: 'Learn from a video' }
  return (
    <>
      <div className="head">
        <h1>Patterns</h1>
        <div className="row wrap">
          {!site.online && <><button onClick={() => setDialog({ kind: 'file' })}>Upload pattern file</button>
          <button onClick={() => setDialog({ kind: 'video' })}>Learn from a video</button></>}
          <button className="main" disabled={!!L} onClick={() => setDialog({ kind: 'learn' })}>Learn new pattern</button>
        </div>
      </div>

      {L && (
        <section className="panel learn">
          <header><h2>{L.done ? `“${L.name}” is learned` : `Learning “${L.name}”`}</h2><span>{Math.round(100 * L.progress)} %</span></header>
          <progress value={L.progress} max="1" aria-label="Learning" />
          {L.done ? (
            <>
              <p>{KIND[L.kind]}, {L.lines} lines found. Look at the picture: do the orange lines lie on the stitches?</p>
              <img src={`/api/live.jpg?${s.pictures >> 4}`} alt="Live picture with the learned lines" />
              <div className="row end wrap">
                <button onClick={() => run(() => api('/api/learn/cancel', { method: 'POST' }))}>Throw away</button>
                <button onClick={() => run(() => api('/api/learn', { json: { name: L.name } }), 'Learning again')}>Learn again</button>
                <button className="main" onClick={() => run(() => api('/api/learn/accept', { method: 'POST' }), 'Pattern saved. Checking starts.').then(() => setTimeout(reload, 1500))}>OK, save and start</button>
              </div>
            </>
          ) : (
            <div className="row"><p className="grow">{L.waiting ? 'Waiting until the machine runs. Stopped time is not counted.' : `${L.step}. Keep the cloth running and nobody in front of it.`}</p><button onClick={() => run(() => api('/api/learn/cancel', { method: 'POST' }))}>Cancel</button></div>
          )}
        </section>
      )}
      {s?.learn_error && <p className="error" role="alert">{s.learn_error}</p>}
      {V && (
        <section className="panel learn">
          <header><h2>{V.error ? `Video for “${V.name}” did not work` : V.done ? `“${V.name}” was learned from the video` : `Studying the video for “${V.name}”`}</h2><span>{Math.round(100 * V.progress)} %</span></header>
          {V.error ? <p className="error">{V.error}</p> : <progress value={V.progress} max="1" aria-label="Video" />}
        </section>
      )}

      {!site.online && <Recorder />}

      {data && !data.length && <p className="empty">No patterns yet. Start the machine and press “Learn new pattern”.</p>}
      <div className="cards patterns">
        {data?.map((p) => (
          <article key={p.id} className={`card ${p.active ? 'active' : ''}`}>
            <Sketch p={p} />
            <strong>{p.name}</strong>
            <span className="soft">{KIND[p.kind]}, {p.kind === 'box' ? `${p.lines - 1} boxes per row` : `${p.lines} lines`}</span>
            <span className="soft">{p.usable ? `Learned ${day(p.created)}` : 'Learned with another camera position'}</span>
            <div className="row wrap">
              {p.active ? <span className="inuse">In use</span> : <button className="main" disabled={!p.usable} onClick={() => use(p)}>Use</button>}
              <button onClick={() => { setDialog({ kind: 'rename', p }); setName(p.name) }}>Rename</button>
              {!site.online && <a className="button" href={`/api/patterns/${p.id}/download`}>Download</a>}
              {!p.active && <button onClick={() => remove(p)}>Delete</button>}
            </div>
          </article>
        ))}
      </div>

      {dialog && (
        <Dialog title={titles[dialog.kind]} onClose={close}>
          <form onSubmit={send}>
            {dialog.kind === 'learn' && <p>Let the new cloth run first. Learning needs about 2 minutes of running cloth without defects. The current job ends when you save the new pattern.</p>}
            {dialog.kind === 'video' && <p>The video must come from this camera in this position, with at least 2 minutes of running cloth.</p>}
            {dialog.kind === 'file' && <p>Choose a file ending in .pattern that was downloaded from this page before.</p>}
            {dialog.kind !== 'file' && <label className="field">Name<input value={name} maxLength={60} required onChange={(e) => setName(e.target.value)} /></label>}
            {upload && <label className="field">File<input ref={input} type="file" accept={dialog.kind === 'file' ? '.pattern' : 'video/*,.mp4,.mkv,.ts'} onChange={(e) => setFile(e.target.files[0] || null)} /></label>}
            <div className="row end">
              <button type="button" disabled={busy} onClick={close}>Cancel</button>
              <button className="main" disabled={busy || (upload && !file) || (dialog.kind !== 'file' && !name.trim())}>{busy ? 'Please wait' : dialog.kind === 'learn' ? 'Start learning' : upload ? 'Upload' : 'Save'}</button>
            </div>
          </form>
        </Dialog>
      )}
    </>
  )
}
