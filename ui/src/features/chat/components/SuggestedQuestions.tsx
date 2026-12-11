import { BrainCircuit, GitFork, Bug, Blocks } from 'lucide-react'

const suggestions = [
  {
    icon: <BrainCircuit className="h-5 w-5 text-primary" />,
    question: 'Explain the architecture of this project',
  },
  {
    icon: <GitFork className="h-5 w-5 text-orange-500" />,
    question: 'Are there cyclic dependencies?',
  },
  {
    icon: <Bug className="h-5 w-5 text-red-500" />,
    question: 'What are the main code smells?',
  },
  {
    icon: <Blocks className="h-5 w-5 text-green-500" />,
    question: 'What design patterns are used?',
  },
]

interface SuggestedQuestionsProps {
  onSelect: (question: string) => void
}

export function SuggestedQuestions({ onSelect }: SuggestedQuestionsProps) {
  return (
    <div className="mx-auto max-w-2xl space-y-6 px-4 py-12">
      <div className="text-center">
        <h2 className="text-xl font-semibold">Ask about your project</h2>
        <p className="mt-1 text-sm text-muted-foreground">
          Choose a question or type your own
        </p>
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        {suggestions.map((s) => (
          <button
            key={s.question}
            onClick={() => onSelect(s.question)}
            className="flex items-start gap-3 rounded-lg border bg-card p-4 text-left transition-colors hover:bg-accent"
          >
            {s.icon}
            <span className="text-sm">{s.question}</span>
          </button>
        ))}
      </div>
    </div>
  )
}
