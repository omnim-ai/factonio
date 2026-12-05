import type { ReactNode } from 'react'
import { Icon } from './Icons'

// One-line amber governance row (shared by GovernanceAlertBar and the Settings page).
export function GovRow({ kind, title, message, chips, action }: { kind: string; title: ReactNode; message?: string | null; chips?: readonly ReactNode[] | null; action?: ReactNode }) {
  return <div className="fc-gov-row" data-kind={kind} role="status">
    <Icon key="i" name="attention" size={13} />
    <span key="m" className="fc-gov-msg">
      {[
          <b key="b">{title}</b>,
          ...(chips || []),
          message ? <span key="t" className="fc-trunc" title={message}>{message}</span> : null
        ]}
    </span>
    {action || null}
  </div>
}

export interface BannerProps {
  tone: string
  icon?: string
  role?: string
  title?: ReactNode
  children?: ReactNode
  action?: ReactNode
}

export function Banner({ tone, icon = 'attention', role, title, children, action }: BannerProps) {
  return <div className="fc-banner" data-tone={tone} role={role || (tone === 'bad' ? 'alert' : 'status')}>
    <Icon key="i" name={icon} size={13} />
    <div key="b" className="fc-banner-body">
      {title ? <b>{title}</b> : null}
      {title && children ? ' ' : null}
      {children}
    </div>
    {action || null}
  </div>
}
