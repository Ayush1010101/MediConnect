import test from 'node:test'
import assert from 'node:assert/strict'
import { answersFrom, nextQuestion, suggestedSpecialty } from '../src/doctorGuide.ts'
import { directoryFilters, rankDoctors } from '../src/doctorRanking.ts'

function interview(...responses) {
  const turns = []
  for (const value of responses) {
    const question = nextQuestion(answersFrom(turns))
    const answer = question.choices.find(choice => choice.value === value)
    assert.ok(answer, `Missing choice ${value} for ${question.id}`)
    turns.push({ question, answer })
  }
  return answersFrom(turns)
}

test('the emergency question takes precedence over the directory', () => {
  assert.equal(nextQuestion({}).id, 'safety')
  assert.equal(nextQuestion(interview('emergency')), 'emergency')
  assert.equal(nextQuestion(interview('routine')).id, 'age')
})

test('care categories and follow-ups lead to an explicit specialty confirmation', () => {
  for (const [specialty, ...path] of [
    ['General Medicine', 'adult', 'general', 'Check-up'],
    ['General Medicine', 'adult', 'unsure'],
    ['General Medicine', 'adult', 'skin', 'unsure'],
    ['Dermatology', 'adult', 'skin', 'Skin care'],
    ['Orthopedics', 'adult', 'bones', 'Joints'],
    ['ENT', 'adult', 'ent', 'Throat or voice'],
    ['Cardiology', 'adult', 'heart', 'Cardiology referral'],
    ['Pediatrics', 'child', 'unsure'],
    ['Pediatrics', 'child', 'Routine check-up'],
  ]) {
    const answers = interview('routine', ...path)
    assert.equal(suggestedSpecialty(answers), specialty)
    assert.equal(nextQuestion(answers).id, 'confirm')
    assert.equal(nextQuestion(answers).choices[0].value, specialty)
  }
})

test('patients can override the suggested specialty and skip all preferences', () => {
  const answers = interview('routine', 'adult', 'unsure', 'change', 'ENT', 'either', '', 'any', 'earliest')
  assert.equal(nextQuestion(answers), 'results')
  assert.equal(answers.specialty, 'ENT')
  assert.equal(directoryFilters(answers), '')
})

test('only scheduling preferences are sent to the directory', () => {
  const answers = interview('routine', 'adult', 'skin', 'Nail care', 'Dermatology', 'clinic')
  assert.equal(directoryFilters({ ...answers, city: 'New Delhi', budget: '499', date: '2031-01-02' }),
    'mode=clinic&city=New+Delhi&max_fee=499&available_on=2031-01-02')
  assert.equal(directoryFilters({ ...answers, mode: 'online' }), 'mode=online')
})

const now = Date.parse('2031-01-01T00:00:00Z')
const slot = { mode: 'online', start_at: '2031-01-02T01:00:00Z' }
function doctor(id, extra = {}) {
  return { id, specialty: 'Orthopedics', matching_modes: ['clinic', 'online'], next_available_slot: slot,
    rating: 4, review_count: 5, experience_years: 10, clinic_fee_rupees: 400, online_fee_rupees: 500, ...extra }
}

test('exclude unrelated specialties, expired or absent times and invalid modes, even when filters are empty', () => {
  const rows = [
    doctor(1, { specialty: 'Orthopaedics' }), doctor(2, { specialty: 'ENT' }),
    doctor(3, { next_available_slot: null }), doctor(4, { matching_modes: ['clinic'] }),
    doctor(5, { next_available_slot: { ...slot, start_at: new Date(now).toISOString() } }),
    doctor(6, { specialty: 'E.N.T.' }), doctor(7, { specialty: 'Paediatrics' }),
    doctor(8, { specialty: 'Gastroenterology' }),
  ]
  assert.deepEqual(rankDoctors(rows, 'Orthopedics', now).map(row => row.id), [1])
  assert.deepEqual(rankDoctors(rows, 'ENT', now).map(row => row.id), [2, 6])
  assert.deepEqual(rankDoctors(rows, 'Pediatrics', now).map(row => row.id), [7])
})

test('rank by time, rating, review count, experience, applicable fee and stable ID', () => {
  const rows = [
    doctor(1, { next_available_slot: { ...slot, start_at: '2031-01-03T00:00:00Z' }, rating: 5 }),
    doctor(2, { rating: null, review_count: 0 }),
    doctor(3), doctor(4, { online_fee_rupees: 450, clinic_fee_rupees: 800 }),
    doctor(5, { experience_years: 11 }), doctor(6, { review_count: 6 }), doctor(7, { rating: 4.5 }),
    doctor(8, { next_available_slot: { ...slot, mode: 'clinic' }, clinic_fee_rupees: 450 }),
  ]
  const matches = rankDoctors(rows.reverse(), 'Orthopedics', now)
  assert.deepEqual(matches.map(row => row.id), [7, 6, 5, 4, 8, 3, 2, 1])
})
