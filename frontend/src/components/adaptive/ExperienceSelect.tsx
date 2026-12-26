import { useId } from 'react'
import type { Experience } from '../../api'
import { EXPERIENCES, type ExperienceChoice } from './experiences'

export default function ExperienceSelect({ label = 'Experience', value, onChange, effective, recommendation, inherit = false, disabled = false }: {
  label?: string
  value: ExperienceChoice
  onChange: (choice: ExperienceChoice) => void
  effective?: Experience
  recommendation?: Experience | null
  inherit?: boolean
  disabled?: boolean
}) {
  const id = useId()
  const manual = value !== 'inherit' && value !== 'auto' ? EXPERIENCES[value] : undefined
  const detail = manual?.description ?? (value === 'inherit' && effective ? EXPERIENCES[effective].description : 'Use the story’s automatic or original experience instead of a manual choice.')
  return <div className="experience-choice">
    <label className="label" htmlFor={id}>{label}</label>
    <select id={id} className="field" aria-describedby={`${id}-help`} value={value} disabled={disabled} onChange={(e) => onChange(e.target.value as ExperienceChoice)}>
      {inherit && <option value="inherit">Use scenario choice{effective ? ` · ${EXPERIENCES[effective].label}` : ''}</option>}
      <option value="auto">Automatic</option>
      {(Object.keys(EXPERIENCES) as Experience[]).map((key) => <option key={key} value={key}>{EXPERIENCES[key].label}</option>)}
    </select>
    <div id={`${id}-help`} className="experience-choice-help">
      <p>{detail}</p>
      {recommendation && <p>Suggested by setup: <strong>{EXPERIENCES[recommendation].label}</strong></p>}
    </div>
  </div>
}
