import { useMemo, useRef, useState } from 'react'
import { clock, iso, KIND, span, useApi } from '../api.js'
import { Alarm, DefectDialog, Remark, useReview } from '../ui.jsx'

const STATE = { RUNNING: ['Machine running', 'run'], STOPPED: ['Machine stopped', 'stop'], UNKNOWN: ['View blocked', 'unknown'], 'NO CAMERA': ['Camera disconnected', 'nocam'] }
const hms = (s) => {
  s = Math.round(s)
  return `${Math.floor(s / 3600)}:${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`
}
const nice = (d) => d.split('-').reverse().join('.')
const stamp = (t) => `${nice(iso(new Date(t * 1000)))}  ${clock(t)}`
const shift = (d, n) => {
  const x = new Date(`${d}T12:00:00`)
  x.setDate(x.getDate() + n)
  return iso(x)
}

/** One strip from the start of the stream to its end. */
function Strip({ periods }) {
  const [tip, setTip] = useState(null)
  const a = periods[0].from
  const total = Math.max(periods.at(-1).to - a, 60)
  const used = [...new Set(periods.map((p) => p.state))]
  return (
    <>
      <div className="legend">{used.map((s) => <span key={s}><i className={STATE[s][1]} />{STATE[s][0]}</span>)}</div>
      <div className="strip" onMouseLeave={() => setTip(null)}>
        {periods.map((p) => (
          <div key={p.from} className={STATE[p.state][1]} style={{ left: `${(100 * (p.from - a)) / total}%`, width: `max(2px, calc(${(100 * (p.to - p.from)) / total}% - 1px))` }}
            onMouseMove={(e) => { const b = e.currentTarget.parentNode.getBoundingClientRect(); setTip({ p, x: Math.min(Math.max(e.clientX - b.left, 100), b.width - 100) }) }} />
        ))}
        {tip && <div className="tip" style={{ left: tip.x }}><strong>{STATE[tip.p.state][0]}, {span(tip.p.to - tip.p.from)}</strong><span>{clock(tip.p.from)} – {clock(tip.p.to)}</span></div>}
      </div>
      <div className="ticks">{[0, .25, .5, .75, 1].map((v) => <span key={v}>{clock(a + v * total)}</span>)}</div>
    </>
  )
}

const Accuracy = ({ real, wrong, open }) => (real + wrong ? <><strong>{Math.round((100 * real) / (real + wrong))} %</strong><span className="soft">{real} of {real + wrong} right{open > 0 && `, ${open} open`}</span></> : <span className="soft">{open > 0 ? 'not checked yet' : '–'}</span>)

// time outside the shifts is shown, but not added up
const out = (p) => p.to - p.from - p.counted >= 1 && <span className="soft">+ {hms(p.to - p.from - p.counted)} outside shift</span>

const BREAK = { STOPPED: ['Machine stopped', 'halt'], 'NO CAMERA': ['Camera disconnected', 'lost'], UNKNOWN: ['View blocked', ''] }

export default function Log() {
  const [days, setDays] = useState({ from: '', to: '' }) // empty = the newest day with data
  const [tab, setTab] = useState('all')
  const [shown, setShown] = useState(300)
  const [open, setOpen] = useState(null)
  const [only, setOnly] = useState(null) // one pattern run: { pattern, from }
  const [kind, setKind] = useState(null) // one type of defect
  const [newest, setNewest] = useState(false)
  const list = useRef(null)
  const query = new URLSearchParams(Object.entries(days).filter(([, v]) => v)).toString()
  const { data: r, error, reload } = useApi(`/api/day?${query}`, 5000)
  const review = useReview((d) => { if (open) setOpen(d); reload() })
  const go = (from, to) => { setDays({ from, to }); setShown(300); setOnly(null); setKind(null) }
  const seeKind = (k) => { setOnly(null); setKind(k); setTab('defects'); setNewest(true); setShown(300); list.current?.scrollIntoView({ behavior: 'smooth' }) }
  const see = (x) => { setKind(null); setOnly({ pattern: x.pattern, from: x.from }); setTab('defects'); setNewest(true); setShown(300); list.current?.scrollIntoView({ behavior: 'smooth' }) }
  const run1 = only && r ? r.runs.find((x) => x.pattern === only.pattern && x.from === only.from) : null
  const rows = useMemo(() => {
    if (!r) return []
    const v = r.log.filter((x) => (tab === 'all' || (tab === 'defects' ? x.type === 'defect' : x.type === 'period' && x.state !== 'RUNNING'))
      && (!kind || x.kind === kind)
      && (!run1 || (x.t >= run1.from - 1 && (run1.open || x.t <= run1.to) && (x.type !== 'defect' || x.pattern === run1.pattern))))
    return newest ? v.reverse() : v
  }, [r, tab, run1, kind, newest])
  if (error && !r) return <p className="error" role="alert">{error.message}</p>
  if (!r) return <p className="soft">Loading</p>
  const m = r.master
  const sum = (k) => m.reduce((n, x) => n + x[k], 0)
  const kinds = Object.keys(r.names).filter((k) => m.some((x) => x.kinds[k]))
  const types = kinds.map((k) => {
    const all = r.log.filter((x) => x.type === 'defect' && x.kind === k)
    const good = all.filter((x) => x.review !== 'false')
    const count = (v) => all.filter((x) => x.review === v).length
    const per = {}
    for (const x of m) if (x.kinds[k]) per[x.pattern] = (per[x.pattern] || 0) + x.kinds[k]
    return { k, n: m.reduce((a, x) => a + (x.kinds[k] || 0), 0), per: Object.entries(per), first: good[0], last: good.at(-1), real: count('real'), wrong: count('false'), open: count('') }
  }).sort((a, b) => b.n - a.n)
  const none = Object.keys(r.names).filter((k) => !kinds.includes(k) && !r.off.includes(k))
  const run = r.times.RUNNING
  const stop = r.times.STOPPED
  const idle = r.periods.filter((p) => p.state === 'STOPPED')
  const stops = idle.filter((p) => p.counted).length
  // a lost camera says nothing about the machine: listed here, but never added to the idle time
  const lost = r.periods.filter((p) => p.state === 'NO CAMERA')
  const dark = r.times['NO CAMERA']
  const blind = r.times.UNKNOWN
  const breaks = r.periods.filter((p) => p.state !== 'RUNNING')
  const defects = rows.filter((x) => x.type === 'defect')
  const several = r.from !== r.to
  const step = (n) => setOpen((o) => defects[Math.min(Math.max(defects.findIndex((d) => d.id === o.id) + n, 0), defects.length - 1)])
  return (
    <>
      <div className="head">
        <h1>Daily log</h1>
        <div className="filters">
          <div className="switch">
            <button onClick={() => go(shift(r.from, -1), shift(r.from, -1))}>Day before</button>
            <button className={r.from === r.today && !several ? 'on' : ''} onClick={() => go(r.today, r.today)}>Today</button>
            <button disabled={r.to >= r.today} onClick={() => go(shift(r.to, 1), shift(r.to, 1))}>Day after</button>
          </div>
          <label>From<input type="date" value={r.from} max={r.to} onChange={(e) => e.target.value && go(e.target.value, e.target.value > r.to ? e.target.value : r.to)} /></label>
          <label>To<input type="date" value={r.to} min={r.from} onChange={(e) => e.target.value && go(r.from, e.target.value)} /></label>
        </div>
      </div>

      <div className="days">
        <span className="soft">Days with data</span>
        <div className="switch" role="group" aria-label="Days with data">
          {r.days.length > 1 && <button className={r.from === r.days[0] && r.to === r.days.at(-1) ? 'on' : ''} onClick={() => go(r.days[0], r.days.at(-1))}>All</button>}
          {r.days.map((d) => <button key={d} className={!several && r.from === d ? 'on' : ''} onClick={() => go(d, d)}>{nice(d)}</button>)}
        </div>
        {r.periods.length > 0 && <strong>{stamp(r.periods[0].from)} to {stamp(r.periods.at(-1).to)}</strong>}
      </div>

      <section className="tiles">
        <div className="tile"><span className="label">Total machine time</span><strong>{hms(run + stop)}</strong><span className="soft">hours : minutes : seconds</span></div>
        <div className="tile"><span className="label">Total running</span><strong>{hms(run)}</strong><span className="soft">{run + stop ? `${Math.round((100 * run) / (run + stop))} % of machine time` : 'no data'}</span></div>
        <div className="tile"><span className="label">Total stopped, idle</span><strong>{hms(stop)}</strong><span className="soft">{stops} {stops === 1 ? 'stop' : 'stops'}</span></div>
        <div className="tile"><span className="label">Camera disconnected</span><strong>{hms(dark)}</strong><span className="soft">{lost.length} {lost.length === 1 ? 'time' : 'times'}, not in machine time</span></div>
        <div className="tile"><span className="label">Defects</span><strong>{sum('defects')}</strong><span className="soft">{sum('rows')} rows checked</span></div>
        <div className="tile"><span className="label">Accuracy</span><strong>{sum('real') + sum('false') ? `${Math.round((100 * sum('real')) / (sum('real') + sum('false')))} %` : '–'}</strong><span className="soft">{sum('real') + sum('false')} alarms checked by a person</span></div>
      </section>

      <section className="panel">
        <header><h2>Master table</h2><a className="button" href={`/api/master.csv?${query}`}>Download (CSV)</a></header>
        {m.length ? (
          <div className="scroll"><table className="master">
            <thead><tr><th>Date</th><th>Shift</th><th>Pattern type</th><th>Start</th><th>End</th><th className="num">Machine time</th><th className="num">Running</th><th className="num">Idle</th><th className="num">Defects</th>{kinds.map((k) => <th key={k} className="num">{r.names[k]}</th>)}<th>Accuracy</th></tr></thead>
            <tbody>{m.map((x) => (
              <tr key={x.day + x.shift + x.pattern}>
                <td>{nice(x.day)}</td><td>{x.shift.length === 1 ? `Shift ${x.shift}` : x.shift}</td><td><strong>{x.pattern}</strong><span className="soft">{KIND[x.kind]}</span></td><td>{x.start ? clock(x.start) : '–'}</td><td>{x.end ? clock(x.end) : '–'}</td>
                <td className="num">{hms(x.machine)}</td><td className="num">{hms(x.working)}</td><td className="num">{hms(x.idle)}</td><td className="num"><strong>{x.defects}</strong></td>
                {kinds.map((k) => <td key={k} className="num">{x.kinds[k] || '–'}</td>)}<td><Accuracy real={x.real} wrong={x.false} open={x.unreviewed} /></td>
              </tr>
            ))}</tbody>
            {m.length > 1 && <tfoot><tr><td colSpan="5"><strong>Total</strong></td><td className="num">{hms(sum('machine'))}</td><td className="num">{hms(sum('working'))}</td><td className="num">{hms(sum('idle'))}</td><td className="num"><strong>{sum('defects')}</strong></td>{kinds.map((k) => <td key={k} className="num">{m.reduce((n, x) => n + (x.kinds[k] || 0), 0)}</td>)}<td><Accuracy real={sum('real')} wrong={sum('false')} open={sum('unreviewed')} /></td></tr></tfoot>}
          </table></div>
        ) : <p className="empty">Nothing was recorded on {several ? 'these days' : nice(r.from)}.</p>}
        {r.periods.length > 0 && !several && <Strip periods={r.periods} />}
      </section>

      <section className="panel">
        <header><h2>Defects by type</h2><span className="soft">Press a type to see its defects</span></header>
        {types.length ? (
          <div className="wide"><table className="master bytype">
            <thead><tr><th>Type</th><th>Alarm</th><th>Number</th><th className="num">Share</th><th>Pattern</th><th>First</th><th>Last</th><th>Last picture</th><th>Accuracy</th></tr></thead>
            <tbody>{types.map((x) => (
              <tr key={x.k}>
                <td><button className="link" onClick={() => seeKind(x.k)}>{r.names[x.k]}</button></td>
                <td>{x.last && <Alarm value={x.last.alarm} />}</td>
                <td><div className="bar-n"><i style={{ width: `${(100 * x.n) / types[0].n}%` }} /><strong>{x.n}</strong></div></td>
                <td className="num">{Math.round((100 * x.n) / sum('defects'))} %</td>
                <td>{x.per.map(([p, n]) => <span key={p} className="line">{p}: {n}</span>)}</td>
                <td>{x.first ? stamp(x.first.t) : '–'}</td><td>{x.last ? stamp(x.last.t) : '–'}</td>
                <td>{x.last?.pictures ? <button className="thumb" aria-label={`Open the last picture of ${r.names[x.k]}`} onClick={() => setOpen(x.last)}><img src={`/images/${x.last.id}/close.jpg`} alt="" loading="lazy" /></button> : <span className="soft">–</span>}</td>
                <td><Accuracy real={x.real} wrong={x.wrong} open={x.open} /></td>
              </tr>
            ))}</tbody>
          </table></div>
        ) : <p className="empty">No defects.</p>}
        {none.length > 0 && <p className="soft">Also checked, none found: {none.map((k) => r.names[k]).join(', ')}.</p>}
      </section>

      <section className="panel">
        <header><h2>Patterns: what ran from when to when</h2><a className="button" href={`/api/patterns.csv?${query}`}>Download (CSV)</a></header>
        {r.runs.length ? (
          <div className="scroll"><table className="master">
            <thead><tr><th>Pattern</th><th>From</th><th>Until</th><th>Pattern matched</th><th className="num">Running</th><th className="num">Idle</th><th className="num">Stops</th><th className="num">Longest stop</th><th className="num">Rows</th><th className="num">Defects</th><th>Which defects</th><th>Accuracy</th></tr></thead>
            <tbody>{r.runs.map((x) => (
              <tr key={x.from}>
                <td><button className="link" onClick={() => see(x)}>{x.pattern}</button><span className="soft">{KIND[x.kind]}</span></td><td>{stamp(x.from)}</td><td>{x.open ? 'still running' : stamp(x.to)}</td>
                <td>{x.matched ? <><i className="dot run" />{clock(x.matched)}<span className="soft">{x.how === 'by itself' ? 'changed by itself' : 'chosen'}</span></> : <span className="soft">–</span>}</td>
                <td className="num">{hms(x.working)}</td><td className="num"><strong>{hms(x.idle)}</strong><span className="soft">{x.working + x.idle ? `${Math.round((100 * x.idle) / (x.working + x.idle))} %` : ''}</span></td>
                <td className="num">{x.stops}</td><td className="num">{x.stops ? hms(x.longest) : '–'}</td><td className="num">{x.rows}</td><td className="num"><button className="link" aria-label={`Show the defects of ${x.pattern}`} onClick={() => see(x)}>{x.defects}</button></td>
                <td>{Object.entries(x.kinds).map(([k, n]) => <span key={k} className="line">{n} {r.names[k]}</span>)}{!x.defects && '–'}</td>
                <td><Accuracy real={x.real} wrong={x.false} open={x.unreviewed} /></td>
              </tr>
            ))}</tbody>
          </table></div>
        ) : <p className="empty">No pattern ran.</p>}
      </section>

      <section className="panel">
        <header><h2>All idle times</h2><span className="soft">Machine stopped {hms(stop)}, camera disconnected {hms(dark)}</span></header>
        {breaks.length ? (
          <div className="wide"><table className="log">
            <thead><tr><th>No.</th><th>Date</th><th>What</th><th>Pattern</th><th>From</th><th>Until</th><th className="num">Machine stopped</th><th className="num">No picture</th><th>Remark</th></tr></thead>
            <tbody>{breaks.map((p, i) => (
              <tr key={p.from}><td>{i + 1}</td><td>{nice(iso(new Date(p.from * 1000)))}</td><td><span className={`what ${BREAK[p.state][1]}`}><i />{BREAK[p.state][0]}</span></td><td>{(r.runs.find((x) => p.from >= x.from - 1 && p.from < x.to) || {}).pattern || '–'}</td><td>{clock(p.from)}</td>
                <td>{p === r.periods.at(-1) ? <span className="soft">not yet, last seen {clock(p.to)}</span> : clock(p.to)}</td><td className="num">{p.state === 'STOPPED' ? <><strong>{hms(p.counted)}</strong>{out(p)}</> : '–'}</td><td className="num">{p.state === 'STOPPED' ? '–' : <>{hms(p.counted)}{out(p)}</>}</td><td><Remark table="periods" id={p.id} value={p.remark} name={`${BREAK[p.state][0]} ${clock(p.from)}`} done={reload} /></td></tr>
            ))}</tbody>
            <tfoot><tr><td colSpan="6"><strong>Total</strong></td><td className="num"><strong>{hms(stop)}</strong></td><td className="num"><strong>{hms(dark + blind)}</strong></td><td /></tr></tfoot>
          </table></div>
        ) : <p className="empty">The machine did not stop.</p>}
      </section>

      <section className="panel" ref={list}>
        <header>
          <h2>{kind ? `${r.names[kind]}: all defects of this type` : run1 ? `${run1.pattern}: ${tab === 'defects' ? 'defects' : tab === 'stops' ? 'stops' : 'log'}` : 'Log from start to end'}</h2>
          <div className="row wrap">
            <div className="switch" role="group" aria-label="Show">{[['all', 'Everything'], ['defects', 'Defects'], ['stops', 'Stops']].map(([k, n]) => <button key={k} className={tab === k ? 'on' : ''} aria-pressed={tab === k} onClick={() => { setTab(k); setKind(null) }}>{n}</button>)}</div>
            <button aria-pressed={newest} onClick={() => setNewest(!newest)}>{newest ? 'Newest first' : 'Oldest first'}</button>
            <a className="button" href={`/api/log.csv?${query}`}>Download (CSV)</a>
          </div>
        </header>
        {run1 && <p className="only"><span>{stamp(run1.from)} {run1.open ? 'until now. New defects appear here by themselves.' : `to ${stamp(run1.to)}`}</span><button onClick={() => { setOnly(null); setTab('all'); setNewest(false) }}>Show all patterns</button></p>}
        {kinds.length > 0 && tab === 'defects' && (
          <div className="switch kindpick" role="group" aria-label="Type of defect">
            <button className={kind ? '' : 'on'} aria-pressed={!kind} onClick={() => setKind(null)}>All types</button>
            {types.map((x) => <button key={x.k} className={kind === x.k ? 'on' : ''} aria-pressed={kind === x.k} onClick={() => setKind(x.k)}>{r.names[x.k]}{!run1 && ` ${x.n}`}</button>)}
          </div>
        )}
        {rows.length ? (
          <div className="wide"><table className="log">
            <thead><tr><th>Date and time</th><th>What</th><th>Place or length</th><th>Picture</th><th>Is it right?</th><th>Remark</th></tr></thead>
            <tbody>{rows.slice(0, shown).map((x) => x.type === 'defect' ? (
              <tr key={`d${x.id}`} className={x.review === 'false' ? 'offrow' : ''}>
                <td>{stamp(x.t)}</td>
                <td><Alarm value={x.alarm} /> <strong>{x.name}</strong></td>
                <td>{x.pattern_kind === 'vertical' ? 'Section' : 'Row'} {x.row}{x.row_end > x.row && `–${x.row_end}`}, {x.place}</td>
                <td>{x.pictures ? <button className="thumb" aria-label={`Open picture of ${x.name}`} onClick={() => setOpen(x)}><img src={`/images/${x.id}/close.jpg`} alt="" loading="lazy" /></button> : <span className="soft">deleted</span>}</td>
                <td><div className="switch"><button className={x.review === 'real' ? 'on' : ''} aria-pressed={x.review === 'real'} onClick={() => review(x, x.review === 'real' ? '' : 'real')}>Real</button><button className={x.review === 'false' ? 'on' : ''} aria-pressed={x.review === 'false'} onClick={() => review(x, x.review === 'false' ? '' : 'false')}>False</button></div></td>
                <td><Remark table="defects" id={x.id} value={x.remark} name={`${x.name} ${clock(x.t)}`} done={reload} /></td>
              </tr>
            ) : x.type === 'period' ? (
              <tr key={`p${x.from}`}><td>{stamp(x.from)}</td><td><i className={`dot ${STATE[x.state][1]}`} />{STATE[x.state][0]}</td><td>{span(x.to - x.from)}, until {clock(x.to)}</td><td /><td /><td><Remark table="periods" id={x.id} value={x.remark} name={`${STATE[x.state][0]} ${clock(x.from)}`} done={reload} /></td></tr>
            ) : (
              <tr key={`e${x.id}`}><td>{stamp(x.t)}</td><td colSpan="4" className={x.level === 'error' ? 'error' : 'soft'}>{x.text}</td><td><Remark table="events" id={x.id} value={x.remark} name={x.text} done={reload} /></td></tr>
            ))}</tbody>
          </table></div>
        ) : <p className="empty">{tab === 'defects' ? 'No defects.' : tab === 'stops' ? 'No stops.' : 'Nothing was recorded.'}</p>}
        {rows.length > shown && <button className="center" onClick={() => setShown(shown + 300)}>Show more</button>}
        {r.cut && <p className="soft">Only the newest 3000 lines are shown. The CSV file has all of them.</p>}
      </section>
      <p className="soft">A working day begins with the first shift. After the last shift a standing machine is not counted as idle. Accuracy = alarms marked “Real”, out of all alarms that a person checked. False alarms are not counted as defects.</p>
      {open && <DefectDialog d={defects.find((x) => x.id === open.id) || open} onRemark={reload} onClose={() => setOpen(null)} onReview={review} onStep={defects.length > 1 && defects.some((d) => d.id === open.id) ? step : undefined} />}
    </>
  )
}
