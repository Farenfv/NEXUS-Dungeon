import type { AidIssue } from '../api'

const STATUS = {
  supported: 'Supported',
  translated: 'Translated',
  partial: 'Partially supported',
  unsupported: 'Unsupported',
} as const

const SEVERITY_STYLE: Record<AidIssue['severity'], string> = {
  info: 'border-gray-700 text-gray-300',
  warning: 'border-amber-800 bg-amber-950/30 text-amber-200',
  blocked: 'border-red-800 bg-red-950/40 text-red-200',
}

// The compatibility status is an additive field on the import endpoints.
// Older backend responses still display their original notices unchanged.
type Issue = AidIssue & { status?: keyof typeof STATUS | null }

export default function AidDiagnostics({ issues, testId }: { issues: Issue[]; testId: string }) {
  if (!issues.length) return null
  return (
    <section className="space-y-1.5" data-testid={testId} aria-label="Import compatibility">
      <h4 className="label">Import compatibility</h4>
      <ul className="space-y-1.5">
        {issues.map((issue, n) => (
          <li key={`${issue.code}-${n}`} className={`rounded border px-3 py-1.5 text-xs ${SEVERITY_STYLE[issue.severity]}`}>
            {issue.status && Object.hasOwn(STATUS, issue.status) && <strong className="mr-1.5">{STATUS[issue.status]}</strong>}
            {issue.message}
          </li>
        ))}
      </ul>
    </section>
  )
}
