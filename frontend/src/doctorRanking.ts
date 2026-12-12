import type { Doctor, Slot, VisitMode } from './api'
import type { Answers, Specialty } from './doctorGuide'

type NextSlot = Pick<Slot, 'mode' | 'start_at'>
export type DirectoryDoctor = Doctor & { matching_modes: VisitMode[]; next_available_slot: NextSlot | null }
type Match = DirectoryDoctor & { next_available_slot: NextSlot }

const names: Record<Specialty, string[]> = {
  'General Medicine': ['general medicine', 'general physician', 'general practice', 'general practitioner', 'family medicine', 'internal medicine'],
  Dermatology: ['dermatology', 'dermatologist'],
  Orthopedics: ['orthopedics', 'orthopaedics', 'orthopedic', 'orthopaedic', 'orthopedic surgery', 'orthopaedic surgery', 'orthopedist', 'orthopaedist'],
  ENT: ['ent', 'ear nose and throat', 'ear nose throat', 'otolaryngology', 'otorhinolaryngology', 'ent specialist'],
  Cardiology: ['cardiology', 'cardiologist'],
  Pediatrics: ['pediatrics', 'paediatrics', 'pediatrician', 'paediatrician', 'child specialist'],
}

function normalize(text: string) {
  return text.toLowerCase().replaceAll('&', ' and ').replaceAll('.', '').replace(/[^a-z0-9]+/g, ' ').trim()
}

// Keep all care answers local. The directory applies scheduling, fee and visibility rules.
export function directoryFilters(a: Answers) {
  const params = new URLSearchParams()
  if (a.mode === 'online' || a.mode === 'clinic') params.set('mode', a.mode)
  if (a.city) params.set('city', a.city)
  if (a.budget && a.budget !== 'any') params.set('max_fee', a.budget)
  if (a.date && a.date !== 'earliest') params.set('available_on', a.date)
  return params.toString()
}

function fee(doctor: Match) {
  return doctor.next_available_slot.mode === 'clinic' ? doctor.clinic_fee_rupees : doctor.online_fee_rupees
}

export function rankDoctors(rows: DirectoryDoctor[], specialty: Specialty, now = Date.now()) {
  return rows.filter((doctor): doctor is Match => {
    const slot = doctor.next_available_slot
    return !!slot && Date.parse(slot.start_at) > now && doctor.matching_modes.includes(slot.mode)
      && names[specialty].includes(normalize(doctor.specialty))
  }).sort((a, b) =>
    Date.parse(a.next_available_slot.start_at) - Date.parse(b.next_available_slot.start_at)
    || (b.rating ?? 0) - (a.rating ?? 0)
    || b.review_count - a.review_count
    || b.experience_years - a.experience_years
    || fee(a) - fee(b)
    || a.id - b.id)
}
