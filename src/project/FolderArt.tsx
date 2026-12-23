// One shared folder silhouette. The insert identifies the kind of project.
export function FolderArt({ id }: { id: string }) {
  return <svg aria-hidden="true" className="folder-art" viewBox="0 0 84 80" fill="var(--face)"
    stroke="var(--graph-ink)" strokeWidth="1.85" strokeLinejoin="round" strokeLinecap="round">
    <path fill="var(--mid)" stroke="none" opacity=".42" d="m3 59 44-17 35 13-45 22Z"/>
    <path fill="var(--side)" d="M10 51V20q0-3 3-2l15 6 6 7 25 10v30q0 4-5 2L15 57q-5-2-5-6Z"/>
    <path fill="var(--mid)" d="m11 18 18-7 17 6 6 7 23 9-16 8-26-10-6-7Z"/>
    <path fill="var(--edge)" d="m54 73 20-9 1-31-17 8-4 31Z"/>
    <g transform="matrix(1 .4 -.06 1 26 4)">
      <path d="M0 0h32l9 9v35H0Z"/>
      <path d="M32 0v9h9" fill="var(--side)"/>
      <path d="M6 8h18M6 13h25M6 18h27" stroke="var(--edge)"/>
    </g>
    <g transform="matrix(1 .4 -.09 1 21 14)">
      <rect width="42" height="38" rx="2.2"/>
      <path d="M6 6h17m-17 5h28m-28 5h17" strokeWidth="1.4"/>
    </g>
    <path d="M10 52V20q0-3 3-2l15 6 6 7 22 9q3 1 3 5v25q0 5-5 3L14 57q-4-1-4-5Z" fill="var(--mid)"/>
    <path d="M11 53 4 29q-1-5 4-3l39 16q4 1 5 6l6 21q1 6-5 4L15 58q-3-1-4-5Z"/>
    <g transform="matrix(1 .4 .21 1 18 36)" fill="none" strokeWidth="2.5">
      {id === 'echo' ? <path d="M0 10v4m5-10v16M10 0v24m5-17v10M20 3v18m5-12v6"/> :
       id === 'harbor' ? <path d="M0 19q6-2 12 3 6-5 12-3V3q-7-2-12 3Q6 1 0 3Zm12-13v16"/> :
       id === 'notes' ? <path d="M0 5h17M0 12h23M0 19h13"/> :
       <path d="M1 3h23v19H1ZM1 15h23M8 3v12"/>}
    </g>
  </svg>
}

