import { useState } from 'react'

export const TYPEFACES = [
  ['inherit', 'Reading settings'], ['literary', 'Literary'], ['modern', 'Modern'], ['classic', 'Classic'], ['system', 'System'],
] as const
export type Typeface = (typeof TYPEFACES)[number][0]
const TYPEFACE_KEY = 'nexus-passage-typeface'
export const validTypeface = (value: string | null): Typeface => TYPEFACES.find(([id]) => id === value)?.[0] ?? 'inherit'

export default function usePassageTypeface() {
  const [typeface, setTypeface] = useState(() => {
    try { return validTypeface(localStorage.getItem(TYPEFACE_KEY)) } catch { return 'inherit' as const }
  })
  const changeTypeface = (value: Typeface) => {
    setTypeface(value)
    try {
      if (value === 'inherit') localStorage.removeItem(TYPEFACE_KEY)
      else localStorage.setItem(TYPEFACE_KEY, value)
    } catch { /* Keep the selection for this read even when storage is blocked. */ }
  }
  return { typeface, changeTypeface }
}
