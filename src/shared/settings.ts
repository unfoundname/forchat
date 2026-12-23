import { createContext } from 'react'

export type Theme = 'system' | 'light' | 'dark'
export type Density = 'compact' | 'standard' | 'relaxed'
export interface Preferences {
  theme: Theme
  density: Density
  dots: boolean
  listFirst: boolean
  ctrlSend: boolean
  showPreview: boolean
  previewZoom: number
  model: string
  reduceMotion: boolean
  shortcutSearch: boolean
}
export const defaults: Preferences = {
  theme:'light', density:'standard', dots:true, listFirst:false, ctrlSend:false, showPreview:true,
  previewZoom:100, model:'通用模型', reduceMotion:false, shortcutSearch:true,
}
export const SettingsContext = createContext<Preferences>(defaults)

