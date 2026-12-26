import { type ReactNode, useRef, useState } from 'react'

type Props = {
  label: string
  accept: string
  onFile: (file: File) => Promise<void>
  className?: string
  title?: string
  testId?: string
  /** Optional leading icon; the label stays the accessible name. */
  icon?: ReactNode
  labelClassName?: string
}

/** A button that opens a file chooser and runs `onFile`, showing a busy state. */
export default function FileButton({ label, accept, onFile, className = 'btn', title, testId, icon, labelClassName }: Props) {
  const ref = useRef<HTMLInputElement | null>(null)
  const [busy, setBusy] = useState(false)
  const text = busy ? 'Importing…' : label
  return (
    <>
      <button type="button" className={className} title={title} disabled={busy} aria-busy={busy || undefined} onClick={() => ref.current?.click()}>
        {icon}{labelClassName ? <span className={labelClassName}>{text}</span> : text}
      </button>
      <input
        ref={ref}
        type="file"
        accept={accept}
        className="hidden"
        data-testid={testId}
        aria-label={label}
        onChange={async (e) => {
          const file = e.target.files?.[0]
          e.target.value = '' // allow picking the same file again
          if (!file) return
          setBusy(true)
          try {
            await onFile(file)
          } finally {
            setBusy(false)
          }
        }}
      />
    </>
  )
}
