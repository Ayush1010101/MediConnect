export const specialties = ['General Medicine', 'Dermatology', 'Orthopedics', 'ENT', 'Cardiology', 'Pediatrics'] as const
export type Specialty = typeof specialties[number]

// Broad booking categories only. Changes to clinical content need review before patient use.
const topics = {
  skin: { label: 'Skin, hair or nails', question: 'What would you like to discuss?', options: ['Skin care', 'Hair or scalp', 'Nail care'], specialty: 'Dermatology' },
  bones: { label: 'Bones or joints', question: 'Which area is the visit for?', options: ['Bones', 'Joints', 'Orthopedic follow-up'], specialty: 'Orthopedics' },
  ent: { label: 'Ear, nose or throat', question: 'Which area is the visit for?', options: ['Ear or hearing', 'Nose or sinuses', 'Throat or voice'], specialty: 'ENT' },
  heart: { label: 'Routine heart care', question: 'What kind of planned visit do you need?', options: ['Cardiology referral', 'Heart check-up', 'Cardiology follow-up'], specialty: 'Cardiology' },
  general: { label: 'General health', question: 'What kind of visit do you need?', options: ['Check-up', 'General consultation'], specialty: 'General Medicine' },
  child: { label: 'Child healthcare', question: 'What kind of visit does the child need?', options: ['Routine check-up', 'General child health', 'Pediatric follow-up'], specialty: 'Pediatrics' },
} as const

type Step = 'safety' | 'age' | 'topic' | 'detail' | 'confirm' | 'specialty' | 'mode' | 'city' | 'budget' | 'date'
export type Answers = Partial<Record<Step, string>>
export type Choice = { value: string; label: string }
type Question = { id: Step; prompt: string; choices: Choice[]; explanation?: string }
export type Turn = { question: Question; answer: Choice }

function choice(value: string, label = value): Choice {
  return { value, label }
}

export function answersFrom(turns: Turn[]): Answers {
  return Object.fromEntries(turns.map(({ question, answer }) => [question.id, answer.value]))
}

export function suggestedSpecialty(answers: Answers): Specialty {
  if (answers.age === 'child') return 'Pediatrics'
  if (answers.detail === 'unsure' || !answers.topic) return 'General Medicine'
  return topics[answers.topic as keyof typeof topics]?.specialty ?? 'General Medicine'
}

export function nextQuestion(a: Answers): Question | 'emergency' | 'results' {
  if (!a.safety) return {
    id: 'safety', prompt: 'Do you need emergency help right now?',
    choices: [choice('routine', 'No, help me book'), choice('emergency', 'Yes or unsure')],
  }
  if (a.safety !== 'routine') return 'emergency'
  if (!a.age) return {
    id: 'age', prompt: 'Who needs care?', choices: [choice('adult', 'Adult'), choice('child', 'Child')],
  }
  if (a.age === 'adult' && !a.topic) return {
    id: 'topic', prompt: 'What’s the main reason for your visit?',
    choices: [...Object.entries(topics).filter(([id]) => id !== 'child').map(([id, topic]) => choice(id, topic.label)), choice('unsure', 'Not sure')],
  }
  const topic = a.age === 'child' ? topics.child : topics[a.topic as keyof typeof topics]
  if (topic && !a.detail) return {
    id: 'detail', prompt: topic.question,
    choices: [...topic.options.map(label => choice(label)), choice('unsure', 'Not sure')],
  }
  if (!a.confirm) {
    const specialty = suggestedSpecialty(a)
    const explanation = a.age === 'child' ? 'You’re looking for care for a child.'
      : !topic || a.detail === 'unsure' ? 'You’re unsure which service to choose. You can start with a general consultation.'
      : `You chose “${a.detail}” under “${topic.label}”.`
    return {
      id: 'confirm', prompt: `Would you like to see doctors in ${specialty}?`, explanation,
      choices: [choice(specialty, `Yes, ${specialty}`), choice('change', 'Change specialty')],
    }
  }
  if (a.confirm === 'change' && !a.specialty) return {
    id: 'specialty', prompt: 'Which specialty would you prefer?', choices: specialties.map(name => choice(name)),
  }
  if (!a.mode) return {
    id: 'mode', prompt: 'How would you like to meet the doctor?',
    choices: [choice('clinic', 'Clinic visit'), choice('online', 'Video consultation'), choice('either', 'Either')],
  }
  if (a.city === undefined) return {
    id: 'city', prompt: 'Which city should the doctor be based in?', choices: [choice('', 'Any city')],
  }
  if (!a.budget) return {
    id: 'budget', prompt: 'What’s your consultation budget?',
    choices: [choice('499', 'Under ₹500'), choice('1000', 'Up to ₹1,000'), choice('1500', 'Up to ₹1,500'), choice('any', 'Any budget')],
  }
  if (!a.date) return {
    id: 'date', prompt: 'When would you like an appointment?', choices: [choice('earliest', 'Earliest available')],
  }
  return 'results'
}
