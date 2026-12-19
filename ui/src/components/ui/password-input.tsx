import { useState, type ComponentProps } from 'react'
import { Eye, EyeOff } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { cn } from '@/lib/utils'

type PasswordInputProps = Omit<ComponentProps<typeof Input>, 'type' | 'ref'> & {
  fieldName: string
}

export function PasswordInput({ fieldName, className, disabled, ...props }: PasswordInputProps) {
  const [visible, setVisible] = useState(false)
  const Icon = visible ? EyeOff : Eye

  return (
    <div className="relative">
      <Input {...props} type={visible ? 'text' : 'password'} disabled={disabled} className={cn('pr-11', className)} />
      <Button
        type="button"
        variant="ghost"
        size="icon"
        className="absolute inset-y-0 right-0 h-full text-muted-foreground"
        aria-label={`${visible ? 'Hide' : 'Show'} ${fieldName}`}
        disabled={disabled}
        onClick={() => setVisible(value => !value)}
      >
        <Icon aria-hidden="true" />
      </Button>
    </div>
  )
}
