import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { ArrowLeft, ArrowRight, MessagesSquare, Minus, Phone, RotateCcw, Stethoscope } from 'lucide-react'
import { api, dateOnly, indiaDate } from './api'
import { DoctorCard } from './Directory'
import { answersFrom, nextQuestion } from './doctorGuide'
import type { Answers, Choice, Specialty, Turn } from './doctorGuide'
import { directoryFilters, rankDoctors } from './doctorRanking'
import type { DirectoryDoctor } from './doctorRanking'
import './doctorAssistant.css'

function Matches({ answers, minimize, edit }: {
  answers: Answers; minimize: () => void; edit: (step: 'mode' | 'confirm') => void
}) {
  const specialty = (answers.specialty ?? answers.confirm) as Specialty
  const query = directoryFilters(answers)
  const [matches, setMatches] = useState<DirectoryDoctor[] | null>(null)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const [showAll, setShowAll] = useState(false)
  const results = useRef<HTMLElement>(null)

  useLayoutEffect(() => {
    if (matches || error) results.current?.scrollIntoView({ block: 'start' })
  }, [matches, error])

  useEffect(() => {
    const controller = new AbortController()
    setError('')
    setMatches(null)
    api<DirectoryDoctor[]>(`/doctors?${query}`, { signal: controller.signal })
      .then(rows => {
        if (!controller.signal.aborted) setMatches(rankDoctors(rows, specialty))
      })
      .catch(err => {
        if (!controller.signal.aborted) setError(err.message)
      })
    return () => controller.abort()
  }, [query, specialty, revision])

  return <section ref={results} className="guide-results">
    <h3>{specialty}</h3>
    <p role="status">{error || (matches === null ? 'Checking available appointments…'
      : !matches.length ? 'No available times match these preferences. Try changing the date, city or budget.'
      : `${matches.length} ${matches.length === 1 ? 'doctor' : 'doctors'} available · Earliest appointment first`)}</p>
    {matches && matches.length > 1 && <small>For equal times, we compare ratings, review counts, experience and fees, in that order.</small>}
    {error && <button className="outline-button small" onClick={() => setRevision(value => value + 1)}>Try again</button>}
    <div className="inline-actions">
      <button className="text-button" onClick={() => edit('mode')}>Adjust preferences</button>
      <button className="text-button" onClick={() => edit('confirm')}>Review specialty</button>
    </div>
    {matches?.slice(0, showAll ? matches.length : 3).map((doctor, index) =>
      <DoctorCard key={doctor.id} doctor={doctor} rank={index + 1} directoryQuery={query} onSelect={minimize} />)}
    {matches && matches.length > 3 && !showAll &&
      <button className="outline-button full small" onClick={() => setShowAll(true)}>View all matches ({matches.length})</button>}
  </section>
}

function PreferenceInput({ city, submit }: { city: boolean; submit: (answer: Choice) => void }) {
  return <form className="guide-input" onSubmit={event => {
    event.preventDefault()
    const value = String(new FormData(event.currentTarget).get('preference')).trim()
    if (value) submit({ value, label: city ? value : dateOnly(value) })
  }}>
    {city ? <input name="preference" required autoComplete="off" aria-label="City" placeholder="Enter a city" maxLength={80} pattern=".*\S.*" />
      : <input name="preference" required type="date" aria-label="Choose a date" min={indiaDate(new Date().toISOString())} max="9999-12-30" />}
    <button className="button button-small" aria-label={city ? 'Use this city' : 'Use this date'}><ArrowRight size={18} /></button>
  </form>
}

function Conversation({ turns, setTurns, minimize }: {
  turns: Turn[]; setTurns: (turns: Turn[]) => void; minimize: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const current = useRef<HTMLDivElement>(null)
  const answers = answersFrom(turns)
  const step = nextQuestion(answers)
  const emergency = step === 'emergency'
  const results = step === 'results'

  useLayoutEffect(() => {
    const panel = dialog.current!
    panel.showModal()
    return () => panel.close()
  }, [])

  useLayoutEffect(() => {
    const target = current.current!
    target.focus({ preventScroll: true })
    target.scrollIntoView({ block: 'start' })
  }, [turns])

  function answer(choice: Choice) {
    if (typeof step !== 'string') setTurns([...turns, { question: step, answer: choice }])
  }

  function edit(id: 'mode' | 'confirm') {
    setTurns(turns.slice(0, turns.findIndex(turn => turn.question.id === id)))
  }

  return <dialog ref={dialog} className="guide-panel" aria-labelledby="guide-title"
    onCancel={event => { event.preventDefault(); minimize() }}>
    <header className="guide-header">
      <span><Stethoscope size={23} aria-hidden="true" /></span>
      <div><small>MediConnect</small><h2 id="guide-title">Doctor finder</h2></div>
      <button aria-label="Minimize doctor finder" onClick={minimize}><Minus size={21} /></button>
    </header>
    <div className="guide-scroll">
      <div className="guide-intro"><strong>Hi! Let’s find a doctor.</strong>
        <p>I’ll ask a few questions to help you choose a specialty and compare appointments. I can’t diagnose conditions or assess emergencies.</p>
      </div>
      {turns.map(({ question, answer }) => <div key={question.id} className="guide-turn">
        <p className="guide-bubble">{question.prompt}</p>
        <p className="guide-reply">{answer.label}</p>
      </div>)}
      <div ref={current} className="guide-current" tabIndex={-1} role="group"
        aria-label={emergency ? 'Emergency help' : results ? 'Your doctor matches' : step.prompt}>
        {emergency ? <div className="guide-emergency">
          <h3>Get emergency help now</h3>
          <p>Call India’s emergency services immediately. Don’t wait for an appointment.</p>
          <a className="button button-small" href="tel:112"><Phone size={17} /> Call 112</a>
        </div> : results ?
          <Matches answers={answers} minimize={minimize} edit={edit} />
          : <>
            {step.explanation && <p className="guide-explanation">{step.explanation}</p>}
            <p className="guide-bubble">{step.prompt}</p>
            {(step.id === 'city' || step.id === 'date') && <PreferenceInput city={step.id === 'city'} submit={answer} />}
            <div className="guide-choices">
              {step.choices.map(choice => <button key={choice.value} className="outline-button small"
                onClick={() => answer(choice)}>{choice.label}</button>)}
            </div>
          </>}
      </div>
    </div>
    <footer className="guide-footer">
      {turns.length > 0 && <>
        <button className="text-button" onClick={() => setTurns(turns.slice(0, -1))}><ArrowLeft size={14} />Back</button>
        <button className="text-button" onClick={() => setTurns([])}><RotateCcw size={14} />Restart</button>
      </>}
      {!emergency && <Link to="/doctors" onClick={minimize}>Browse doctors</Link>}
    </footer>
  </dialog>
}

export function DoctorAssistant() {
  const { pathname } = useLocation()
  const [open, setOpen] = useState(false)
  const [turns, setTurns] = useState<Turn[]>([])
  const [paying, setPaying] = useState(false)
  useEffect(() => {
    function checkout(event: Event) {
      setPaying((event as CustomEvent<boolean>).detail)
      setOpen(false)
    }
    window.addEventListener('mediconnect:checkout', checkout)
    return () => window.removeEventListener('mediconnect:checkout', checkout)
  }, [])
  useEffect(() => { setOpen(false) }, [pathname])
  const patientPage = ['/', '/doctors', '/dashboard', '/account', '/urgent', '/urgent/manage'].includes(pathname.replace(/\/$/, '') || '/')
    || /^\/doctors\/\d+\/?$/.test(pathname)
  if (paying || !patientPage) return null

  return <>
    <button className="guide-launcher button" aria-haspopup="dialog" aria-expanded={open}
      aria-label="Need help finding a doctor?" onClick={() => setOpen(true)}>
      <MessagesSquare size={22} aria-hidden="true" /><span>Need help finding a doctor?</span>
    </button>
    {open && <Conversation turns={turns} setTurns={setTurns} minimize={() => setOpen(false)} />}
  </>
}
