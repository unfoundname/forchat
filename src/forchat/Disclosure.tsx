import type {ComponentProps} from 'react'

export function DisclosureMark() {
  return <svg className="fc-disclosure" aria-hidden="true" width="14" height="14"
    viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeLinecap="round" strokeWidth="1.35">
    <path d="M3 8h10"/><path d="M8 3v10"/>
  </svg>
}

export function DisclosureSummary({children,...props}:ComponentProps<'summary'>) {
  return <summary {...props}><DisclosureMark/>{children}</summary>
}
