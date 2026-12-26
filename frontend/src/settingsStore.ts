import { create } from 'zustand'
import { type AppSettings, api } from './api'

type SettingsState = {
  settings: AppSettings | null
  load: () => Promise<void>
  save: (patch: Partial<AppSettings> & { confirm_adult?: boolean }) => Promise<void>
}

/** App-wide settings shared by the sidebar, settings window and image views. */
export const useSettings = create<SettingsState>((set) => ({
  settings: null,
  load: async () => {
    try {
      set({ settings: await api.settings() })
    } catch {
      /* backend down — callers show their own errors */
    }
  },
  save: async (patch) => {
    set({ settings: await api.putSettings(patch) })
  },
}))
