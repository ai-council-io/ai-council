import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { AskUserQuestionCard } from './AskUserQuestionCard'
import {
  parseStructuredQuestions,
  type StructuredQuestion,
} from './ask-user-question'

const COLOR: StructuredQuestion[] = [
  {
    question: 'Pick a color',
    options: [{ label: 'Red' }, { label: 'Blue', description: 'the cool one' }],
  },
]

describe('parseStructuredQuestions', () => {
  it('parses a kind:question payload', () => {
    const raw = JSON.stringify({ kind: 'question', questions: COLOR })
    expect(parseStructuredQuestions(raw)).toEqual(COLOR)
  })

  it('returns null for non-structured / non-JSON payloads', () => {
    expect(parseStructuredQuestions('just text?')).toBeNull()
    expect(parseStructuredQuestions(JSON.stringify({ kind: 'plan', plan: 'x' }))).toBeNull()
  })
})

describe('AskUserQuestionCard', () => {
  it('submits the chosen label as the answers JSON the backend expects', () => {
    const onAnswer = vi.fn()
    render(<AskUserQuestionCard questionId="q1" questions={COLOR} onAnswer={onAnswer} />)

    expect(screen.getByTestId('opt-0-Red')).toBeInTheDocument()
    // Submit is disabled until a selection is made.
    expect(screen.getByTestId('question-submit-q1')).toBeDisabled()

    fireEvent.click(screen.getByTestId('opt-0-Blue'))
    fireEvent.click(screen.getByTestId('question-submit-q1'))

    expect(onAnswer).toHaveBeenCalledWith(
      'q1',
      JSON.stringify({ answers: { 'Pick a color': 'Blue' } }),
    )
  })

  it('routes a free-text "Other…" answer', () => {
    const onAnswer = vi.fn()
    const q: StructuredQuestion[] = [{ question: 'Which db?', options: [{ label: 'PG' }] }]
    render(<AskUserQuestionCard questionId="q1" questions={q} onAnswer={onAnswer} />)

    fireEvent.click(screen.getByTestId('opt-0-other'))
    fireEvent.change(screen.getByTestId('other-input-0'), { target: { value: 'SQLite' } })
    fireEvent.click(screen.getByTestId('question-submit-q1'))

    expect(onAnswer).toHaveBeenCalledWith(
      'q1',
      JSON.stringify({ answers: { 'Which db?': 'SQLite' } }),
    )
  })

  it('renders the resolved badge instead of inputs once answered', () => {
    render(
      <AskUserQuestionCard
        questionId="q1"
        questions={COLOR}
        resolution="Blue"
        onAnswer={vi.fn()}
      />,
    )
    expect(screen.getByText('Answered')).toBeInTheDocument()
    expect(screen.queryByTestId('question-submit-q1')).not.toBeInTheDocument()
  })

  it('shows each question beside the answer chosen for it, not the answer JSON', () => {
    // Task 6a5c67d4 (2026-11-16): two answered questions read as one line of
    // `{"answers":{…}}`, and the questions themselves were gone.
    const questions: StructuredQuestion[] = [
      { header: 'Test', question: 'How to treat the red test?', options: [{ label: 'Fix the setup' }] },
      { header: 'UI', question: 'Which container to rebuild?', options: [{ label: 'Shared ui' }] },
    ]
    const resolution = JSON.stringify({ answers: {
      'How to treat the red test?': 'Fix the setup',
      'Which container to rebuild?': 'Shared ui',
    } })
    render(<AskUserQuestionCard questionId="q1" questions={questions} resolution={resolution} />)
    const answered = screen.getByTestId('question-answered-q1')
    expect(answered).toHaveTextContent('How to treat the red test?')
    expect(answered).toHaveTextContent('Fix the setup')
    expect(answered).toHaveTextContent('Which container to rebuild?')
    expect(answered).toHaveTextContent('Shared ui')
    expect(answered).not.toHaveTextContent('"answers"')
  })

  it('shows an answer it cannot read as the text that was sent', () => {
    render(<AskUserQuestionCard questionId="q1" questions={COLOR} resolution="Blue" />)
    expect(screen.getByTestId('question-answered-q1')).toHaveTextContent('Blue')
  })
})
