import { TYPEFACES, validTypeface, type Typeface } from '../usePassageTypeface'

export default function PassageTypeface({ value, onChange }: { value: Typeface; onChange: (value: Typeface) => void }) {
  return (
    <label className="reader-size passage-typeface">
      Font
      <select className="field" aria-label="Passage typeface" value={value} onChange={(event) => onChange(validTypeface(event.target.value))}>
        {TYPEFACES.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      </select>
    </label>
  )
}
