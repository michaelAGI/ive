import { ChevronDown } from 'lucide-react'
import license from '../../../../LICENSE?raw'
import notice from '../../../../NOTICE?raw'
import { useT } from '../../lib/i18n'
import '../../lib/i18n/shell'
import './desktop-start.css'

// Read the same files that ship with the source, even on an offline first launch.
export function LicenseText() {
  const t = useT()
  return (
    <details className="ive-start-info">
      <summary><ChevronDown size={14} aria-hidden="true" />{t('activity.readTerms')}</summary>
      <div className="ive-start-document" role="region" aria-label={t('activity.readTerms')} tabIndex={0} lang="en">
        <pre>{license.trim()}</pre>
        <pre>{notice.trim()}</pre>
      </div>
    </details>
  )
}

export function UsagePrivacy() {
  const t = useT()
  return (
    <details className="ive-start-info">
      <summary><ChevronDown size={14} aria-hidden="true" />{t('activity.readPrivacy')}</summary>
      <div className="ive-start-document" role="region" aria-label={t('activity.readPrivacy')} tabIndex={0}>
        {['operator', 'confirmation', 'scope', 'transport', 'retention', 'rights'].map(key =>
          <p key={key}>{t('activity.' + key)}</p>
        )}
      </div>
    </details>
  )
}
