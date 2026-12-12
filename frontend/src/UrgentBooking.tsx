import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ArrowRight, CalendarDays, Hospital, Phone, Video } from 'lucide-react'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { ApiError, api, dateTime, doctorDisplayName, post, rupees } from './api'
import type { Appointment, Checkout, VisitMode } from './api'
import { AppointmentCard, CancellationPolicy, openCheckout } from './Appointments'
import { ActionButton, AppointmentLoading, EmptyState, Loading, LoadingPreview, Skeleton } from './ui'
import { accountPath, ErrorBox, Field, useAuth } from './Account'

type GuestSession = { email: string; phone?: never } | { phone: string; email?: never }
type GuestChallenge = { challenge: string; expires_at: string; resend_at: string }
type AvailableVisit = {
  id: number; doctor_name: string; specialty: string; mode: VisitMode; start_at: string
  city: string; clinic_name: string; amount_paise: number
}

function useGuestSession(enabled = true) {
  const [session, setSession] = useState<GuestSession | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    if (!enabled) return
    const controller = new AbortController()
    setLoading(true)
    setError('')
    api<GuestSession>('/guest/session', { signal: controller.signal }).then(value => {
      if (!controller.signal.aborted) setSession(value)
    }).catch(err => {
      if (!controller.signal.aborted && (!(err instanceof ApiError) || err.status !== 401)) setError(err.message)
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [enabled, revision])
  return { session, setSession, loading, error, retry: () => setRevision(value => value + 1) }
}

function GuestEmailVerification({ onVerified, linkLegacy = false }: { onVerified: (session: GuestSession) => void; linkLegacy?: boolean }) {
  const [email, setEmail] = useState('')
  const [code, setCode] = useState('')
  const [challenge, setChallenge] = useState<GuestChallenge | null>(null)
  const [pending, setPending] = useState<'send' | 'verify' | null>(null)
  const [error, setError] = useState('')
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    if (!challenge) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [challenge])
  const delay = challenge ? Math.max(0, Math.ceil((Date.parse(challenge.resend_at) - now) / 1000)) : 0
  const expired = !!challenge && Date.parse(challenge.expires_at) <= now
  const busy = pending !== null

  const sendCode = async (destination: string) => {
    setEmail(destination)
    setPending('send')
    setError('')
    try {
      setChallenge(await post<GuestChallenge>('/guest/otp/send', { email: destination }))
      setCode('')
      setNow(Date.now())
    } catch (err) {
      setError((err as Error).message)
      if (err instanceof ApiError && err.status === 503) {
        setChallenge(null)
        setCode('')
      }
    }
    finally { setPending(null) }
  }
  const verify = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!challenge) return
    setPending('verify')
    setError('')
    try { onVerified(await post<GuestSession>('/guest/otp/verify', { email, code, challenge: challenge.challenge, link_legacy: linkLegacy })) }
    catch (err) { setError((err as Error).message) }
    finally { setPending(null) }
  }

  return <div className="guest-verification">
    {error && <ErrorBox message={error} />}
    {challenge ? <form className="account-form" onSubmit={verify}>
      <p role="status">{expired ? 'This code has expired. Request a new code.' : `Check ${email} for your code.`}</p>
      <Field label="6-digit email code" name="code" autoComplete="one-time-code" inputMode="numeric" maxLength={6} pattern="[0-9]{6}" value={code}
        onChange={event => setCode(event.target.value.replace(/[^0-9]/g, '').slice(0, 6))} autoFocus required />
      <ActionButton className="button full" pending={pending === 'verify'} pendingLabel="Checking code…"
        disabled={busy || expired || code.length !== 6}>{linkLegacy ? 'Verify and link email' : 'Verify email'}</ActionButton>
      <div className="guest-inline-actions">
        <ActionButton type="button" className="text-button" pending={pending === 'send'} pendingLabel="Sending code…"
          disabled={busy || delay > 0} onClick={() => void sendCode(email)}>{delay ? `Resend in ${delay}s` : 'Resend code'}</ActionButton>
        <button type="button" className="text-button" disabled={busy} onClick={() => { setChallenge(null); setError('') }}>Change email</button>
      </div>
    </form> : <form className="account-form" onSubmit={event => {
      event.preventDefault()
      const destination = String(new FormData(event.currentTarget).get('email') ?? '')
      void sendCode(destination)
    }}>
      <Field label="Email address" name="email" type="email" autoComplete="email" maxLength={320} defaultValue={email} required />
      <ActionButton className="button full" pending={busy} pendingLabel="Sending email code…">Send email code</ActionButton>
    </form>}
  </div>
}

function EmergencyNotice() {
  return <aside className="emergency-notice" aria-label="Emergency assistance">
    <p><strong>Need emergency help now?</strong> Call India’s emergency services immediately.</p>
    <a className="outline-button small" href="tel:112"><Phone size={16} /> Call 112</a>
  </aside>
}

function VisitDetails({ visit }: { visit: AvailableVisit }) {
  return <>
    <span className="appointment-mode-icon">{visit.mode === 'online' ? <Video size={21} /> : <Hospital size={21} />}</span>
    <div><strong>{doctorDisplayName(visit.doctor_name)}</strong><span>{visit.specialty} · {visit.mode === 'online' ? 'Video consultation' : `${visit.clinic_name}, ${visit.city}`}</span></div>
    <div className="urgent-visit-time"><strong>{dateTime(visit.start_at)} IST</strong><span>{rupees(visit.amount_paise)}</span></div>
  </>
}

export function UrgentBooking() {
  const { user, pendingVerification } = useAuth()
  const canBook = user?.role === 'patient' || user?.role === 'admin'
  const [params, setParams] = useSearchParams()
  const [visits, setVisits] = useState<AvailableVisit[] | null>(null)
  const selected = visits?.find(visit => String(visit.id) === params.get('slot'))
  const [name, setName] = useState('')
  const [error, setError] = useState('')
  const [bookingStatus, setBookingStatus] = useState('')
  const busy = bookingStatus !== ''
  const [refreshing, setRefreshing] = useState(true)
  const [availabilityError, setAvailabilityError] = useState('')
  const [revision, setRevision] = useState(0)
  const { session, setSession, loading: restoring, error: sessionError, retry: retrySession } = useGuestSession(canBook)
  const listHeading = useRef<HTMLHeadingElement>(null)
  const checkoutHeading = useRef<HTMLHeadingElement>(null)
  const contactHeading = useRef<HTMLHeadingElement>(null)
  const navigate = useNavigate()
  useEffect(() => {
    const controller = new AbortController()
    setRefreshing(true)
    setAvailabilityError('')
    api<AvailableVisit[]>('/guest/availability', { signal: controller.signal }).then(rows => {
      if (!controller.signal.aborted) setVisits(rows)
    }).catch(err => {
      if (!controller.signal.aborted) setAvailabilityError(err.message)
    }).finally(() => {
      if (!controller.signal.aborted) setRefreshing(false)
    })
    return () => controller.abort()
  }, [revision])

  function choose(visit: AvailableVisit | null) {
    setParams(visit ? { slot: String(visit.id) } : {}, { replace: true })
    setError('')
    requestAnimationFrame(() => (visit ? checkoutHeading : listHeading).current?.focus())
  }

  const book = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!selected || !canBook || !session?.email) return
    setBookingStatus('Reserving time…')
    setError('')
    let reserved = false
    try {
      const { appointment, checkout } = await post<{ appointment: Appointment; checkout: Checkout }>('/guest/appointments', {
        slot_id: selected.id, full_name: name, expected_amount_paise: selected.amount_paise,
      })
      const endpoint = `/guest/appointments/${appointment.id}`
      reserved = true
      setBookingStatus('Opening checkout…')
      const updated = await openCheckout(checkout, appointment.doctor_name, payment => {
        setBookingStatus('Verifying payment…')
        return post<Appointment>(`${endpoint}/verify-payment`, payment)
      })
      navigate('/urgent/manage', { replace: true, state: updated.status === 'confirmed' ? { notice: 'Appointment confirmed.' } : null })
    } catch (err) {
      const message = (err as Error).message
      if (reserved) {
        navigate('/urgent/manage', { replace: true, state: { error: message } })
      } else if (err instanceof ApiError && err.status === 409) {
        choose(null)
        setRevision(value => value + 1)
        setError(message)
      } else {
        if (err instanceof ApiError && err.status === 401) setSession(null)
        setError(message)
      }
    } finally { setBookingStatus('') }
  }

  return <div className="page-shell shell urgent-page">
    <div className="page-intro"><h1>Urgent appointments</h1><p>Find a visit in the next 24 hours. Book with a verified patient account.</p></div>
    <EmergencyNotice />
    {canBook && <div className="guest-inline-actions"><Link to="/urgent/manage">Manage a guest booking</Link></div>}
    {error && <ErrorBox message={error} />}
    {selected ? <section className="content-card urgent-checkout content-enter" aria-labelledby="guest-checkout-title">
      <div className="section-heading row"><h2 id="guest-checkout-title" ref={checkoutHeading} tabIndex={-1}>Your selected visit</h2>
        <button className="text-button" disabled={busy} onClick={() => choose(null)}>Change time</button></div>
      <div className="urgent-visit"><VisitDetails visit={selected} /></div>
      {!canBook ? <div className="urgent-contact">
        <p>Use a patient account with a verified email to book.</p>
        {!user && <Link className="button full" to={accountPath(pendingVerification ? 'verify-contacts' : 'login', `/urgent?${params}`)}>
          {pendingVerification ? 'Finish verification to book' : 'Sign in to book'}
        </Link>}
      </div> : restoring ? <Loading inline>Checking your guest session…</Loading> : <div className="urgent-contact">
        <h3 ref={contactHeading} tabIndex={-1}>{session?.email ? 'Review and pay' : 'Verify the guest email'}</h3>
        {sessionError && !session && <><ErrorBox message={sessionError} />
          <button className="outline-button small" onClick={retrySession}>Retry session check</button></>}
        <form className="account-form" id="urgent-checkout" onSubmit={book}>
          <Field label="Patient’s full name" name="full_name" maxLength={120} minLength={2} autoComplete="name" value={name} onChange={event => setName(event.target.value)} required />
          {session?.email && <><p role="status">Verified email · {session.email}</p>
            <ActionButton className="button full" pending={busy} pendingLabel={bookingStatus}>
              Continue to checkout · {rupees(selected.amount_paise)}
            </ActionButton></>}
        </form>
        {!session?.email && <GuestEmailVerification linkLegacy={!!session?.phone} onVerified={verified => {
          setSession(verified)
          requestAnimationFrame(() => contactHeading.current?.focus())
        }} />}
        <p className="guest-payment-note">We reserve your time at checkout. Pay with Razorpay to confirm your booking.</p>
        <CancellationPolicy />
      </div>}
    </section> : <section aria-labelledby="urgent-slots-title">
      {visits && !availabilityError && !refreshing && params.has('slot') && <p role="status">That time is no longer available. Choose another.</p>}
      <div className="section-heading row"><h2 id="urgent-slots-title" ref={listHeading} tabIndex={-1}>Available times</h2>
        <ActionButton className="outline-button small" pending={refreshing && visits !== null} pendingLabel="Refreshing times…"
          disabled={refreshing} onClick={() => setRevision(value => value + 1)}>Refresh times</ActionButton></div>
      {availabilityError && <ErrorBox message={availabilityError} />}
      {visits === null ? refreshing && <LoadingPreview label="Looking for appointments…">
        <div className="skeleton-stack">{[0, 1, 2].map(index => <div className="urgent-visit urgent-visit-skeleton" key={index}>
          <Skeleton width="43px" height="43px" />
          <div className="skeleton-stack"><Skeleton width="64%" /><Skeleton width="44%" /></div>
          <Skeleton width="64px" />
        </div>)}</div>
      </LoadingPreview> : visits.length === 0 ?
        <EmptyState icon={<CalendarDays />} title="No visits in the next 24 hours" text="Browse the directory for other dates."
          action={<Link className="outline-button small" to="/doctors">Browse doctors</Link>} /> :
        <ul className="urgent-visits content-enter">{visits.map(visit => <li key={visit.id}>
          <button className="urgent-visit" disabled={refreshing} onClick={() => choose(visit)}><VisitDetails visit={visit} /><ArrowRight size={18} aria-hidden="true" /></button>
        </li>)}</ul>}
    </section>}
  </div>
}

export function GuestManage() {
  const { session, setSession, loading, error: sessionError, retry: retrySession } = useGuestSession()
  const [items, setItems] = useState<Appointment[] | null>(null)
  const [error, setError] = useState('')
  const { state } = useLocation() as { state: { notice?: string; error?: string } | null }
  const [notice, setNotice] = useState(state?.notice ?? '')
  const [checkoutError, setCheckoutError] = useState(state?.error ?? '')
  const [ending, setEnding] = useState(false)
  const [revision, setRevision] = useState(0)
  const refresh = () => setRevision(value => value + 1)
  useEffect(() => {
    if (!session) return
    const controller = new AbortController()
    setError('')
    api<Appointment[]>('/guest/appointments', { signal: controller.signal }).then(rows => {
      if (!controller.signal.aborted) setItems(rows)
    }).catch(err => {
      if (controller.signal.aborted) return
      if (err instanceof ApiError && err.status === 401) { setSession(null); setItems(null) }
      else setError((err as Error).message)
    })
    return () => controller.abort()
  }, [session, revision, setSession])
  const signOut = async () => {
    setEnding(true)
    try {
      await post('/guest/sign-out')
      setSession(null)
      setItems(null)
      setNotice('')
      setCheckoutError('')
      setError('')
    } catch (err) { setError((err as Error).message) }
    finally { setEnding(false) }
  }

  return <div className="page-shell shell urgent-page">
    <div className="page-intro"><h1>Guest bookings</h1><p>{session?.email ? `Appointments for ${session.email}.`
      : session?.phone ? `Appointments for the mobile number ending in ${session.phone.slice(-4)}.`
        : 'Verify the email address you used to book.'}</p></div>
    <div className="guest-inline-actions"><Link to="/urgent">Book an urgent appointment</Link>
      {session && <ActionButton className="text-button" pending={ending} pendingLabel="Ending session…" onClick={() => void signOut()}>End guest session</ActionButton>}</div>
    {(error || (!session && sessionError)) && <ErrorBox message={error || sessionError} />}
    {!session && sessionError && <button className="outline-button small" onClick={retrySession}>Retry session check</button>}
    {loading ? <Loading>Checking your guest session…</Loading> : !session ? <div className="content-card guest-recovery"><GuestEmailVerification onVerified={setSession} /></div> : <>
      {session.phone && <section className="content-card guest-recovery">
        <h2>Link an email to these bookings</h2>
        <p>Verify an email address to access these bookings after this session ends.</p>
        <GuestEmailVerification linkLegacy onVerified={setSession} />
      </section>}
      {notice && <p className="success-box" role="status">{notice}</p>}
      {checkoutError && <ErrorBox message={checkoutError} />}
      {error && <button className="outline-button small" onClick={refresh}>Try again</button>}
      {items === null ? !error && <AppointmentLoading label="Loading bookings…" /> : items.length === 0 ?
        <EmptyState icon={<CalendarDays />} title="No guest bookings" text="We couldn’t find a booking for this guest session."
          action={<Link className="outline-button small" to="/urgent">See available visits</Link>} /> : <div className="appointment-grid content-enter">
        {items.map(item => <AppointmentCard key={item.id} item={item} role="guest" onChanged={() => { setCheckoutError(''); setNotice(''); refresh() }} />)}
      </div>}
    </>}
  </div>
}
