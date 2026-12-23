import type { FolderAnchor } from '../files/folderAnchors'
import type { FileAnchor } from '../files/fileAnchors'

// Only identifiers and coordinates travel with a quote. File bytes stay in the file store.
export type ReferenceOrigin =
  | {kind:'message'; key:string; offset?:number}
  | ({kind:'file'; fileId:string; folder?:FolderAnchor; runId?:string; workerId?:string} & FileAnchor)
  | {kind:'preview'; runId:string; path?:string; selector?:string}
  | {kind:'git'; runId:string; path:string; branch:string; commit?:string}

export type Draft={
  text:string; reference:string; source?:string; referenceText?:string; parentId?:string
  revise?:string; citedAttachmentId?:string; referenceOrigin?:ReferenceOrigin
  skipRevision?:boolean
}
export type OutputFocus={runId:string;fileId:string;name:string;category:string}
export type EntryFocus={key:string;term?:string;offset?:number;output?:OutputFocus}
