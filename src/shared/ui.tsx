import { useEffect, useLayoutEffect, useRef, useState, type ReactNode, type ComponentProps } from 'react'
import { createPortal } from 'react-dom'
import { Check, Search, X, type LucideIcon } from 'lucide-react'

export function IconButton({ label, icon: Icon, size = 17, className = '', ...rest }:
  { label: string; icon: LucideIcon; size?: number } & ComponentProps<'button'>) {
  return <button aria-label={label} title={label} className={'icon-button ' + className} {...rest}>
    <Icon size={size} />
  </button>
}

export function Dialog({ label, children, dismiss, className = '' }:
  { label: string; children: ReactNode; dismiss: () => void; className?: string }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const el = ref.current!
    el.showModal()
    el.querySelector('input')?.focus()
    return () => el.close()
  }, [])
  return <dialog ref={ref} aria-label={label} className={className}
    onCancel={dismiss} onClick={event => {
      if (event.target === ref.current) dismiss()
    }}>
    <div className="dialog-body">
      <div className="dialog-title"><h2>{label}</h2><IconButton icon={X} label="关闭对话框" onClick={dismiss} /></div>
      {children}
    </div>
  </dialog>
}

interface Choice {
  separator?:boolean
  key?:string
  search?:string
  disabled?:boolean
  label: string
  action: () => void
  icon?: LucideIcon
  selected?: boolean
}

export function Menu({ label, children, choices, className = '', align = 'right', filterLabel, multiple }: {
  multiple?:boolean
  label: string; children: ReactNode; choices: Choice[]; className?: string; align?: 'left' | 'right'
  filterLabel?:string
}) {
  const [open, setOpen] = useState(false)
  const [text,search]=useState('')
  const filter=filterLabel&&choices.length>12?filterLabel:undefined
  const tokens=filter&&open?text.toLowerCase().trim().split(/\s+/):[]
  const matches=!tokens[0]?choices:choices.filter(item=>{
    const haystack=(item.label+' '+(item.search??'')).toLowerCase()
    return tokens.every(t=>haystack.includes(t))
  })
  const anchor = useRef<HTMLButtonElement>(null)
  const box = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    if (!open) return
    const menu = box.current!
    const toggle = anchor.current!
    const rect = toggle.getBoundingClientRect()
    const { offsetWidth: width, offsetHeight: height } = menu
    const left = align === 'left' ? rect.left : rect.right - width
    const top = rect.bottom + height + 12 <= innerHeight ? rect.bottom + 6 : rect.top - 6 - height
    menu.style.left = Math.max(8, Math.min(innerWidth - width - 8, left)) + 'px'
    menu.style.top = Math.max(8, top) + 'px'
    const focus = menu.querySelector('input')??menu.querySelector<HTMLButtonElement>('button:enabled[aria-checked=true]') ?? menu.querySelector<HTMLButtonElement>('button[role]:enabled')
    focus?.focus({ preventScroll: true })
    if(focus&&focus.offsetTop+focus.offsetHeight>menu.clientHeight)menu.scrollTop=focus.offsetTop-menu.clientHeight/2
    const outside = (e: Event) => {
      if (!menu.contains(e.target as Node) && !toggle.contains(e.target as Node)) setOpen(false)
    }
    const close = () => setOpen(false)
    document.addEventListener('pointerdown', outside)
    document.addEventListener('focusin', outside)
    window.addEventListener('resize', close)
    const frame=requestAnimationFrame(()=>window.addEventListener('scroll', outside, true))
    return () => {
      document.removeEventListener('pointerdown', outside)
      document.removeEventListener('focusin', outside)
      cancelAnimationFrame(frame)
      window.removeEventListener('resize', close)
      window.removeEventListener('scroll', outside, true)
    }
  }, [open, align])
  return <>
    <button ref={anchor} aria-haspopup="menu" aria-expanded={open} title={label}
      aria-label={label} className={className} onClick={() => {search('');setOpen(!open)}}>{children}</button>
    {open && createPortal(<div className="popup" role="menu" aria-label={label} ref={box} data-searchable={!!filter}
      onKeyDown={e => {
        if(e.nativeEvent.isComposing||e.keyCode===229)return
        if(e.key==='Enter'&&e.target instanceof HTMLInputElement) {
          e.preventDefault()
          box.current?.querySelector<HTMLButtonElement>('button[role]:enabled')?.click()
          return
        }
        if (e.key === 'Escape' || e.key === 'Tab') {
          e.stopPropagation()
          if(e.key==='Escape')e.preventDefault()
          setOpen(false)
          anchor.current?.focus({ preventScroll: true })
        } else if (['ArrowUp','ArrowDown'].includes(e.key)) {
          e.preventDefault()
          const items = Array.from(box.current!.querySelectorAll<HTMLButtonElement>('button[role]:enabled'))
          if(!items.length)return
          const index = items.indexOf(document.activeElement as HTMLButtonElement)
          const next=e.key==='ArrowUp'?(index<1?items.length-1:index-1):(index+1)%items.length
          items[next].focus({preventScroll:true})
          items[next].scrollIntoView({block:'nearest'})
        }
      }}>
      {filter&&<div className="choice-filter"><Search size={14}/>
        <input type="search" value={text} aria-label={filter} placeholder={filter}
          onChange={e=>{search(e.target.value);if(box.current)box.current.scrollTop=0}}/>
        {text&&<IconButton icon={X} size={13} label="清空菜单搜索" onClick={()=>{
          search('')
          box.current?.querySelector('input')?.focus({preventScroll:true})
        }}/>}
        <span>{matches.length}</span>
      </div>}
      {filter&&!matches.length&&<div className="choice-empty" role="status">没有匹配项</div>}
      {matches.map(({ key, label: title, icon: Icon, selected, action,disabled,separator },index) => <button key={key??title+'-'+index} disabled={disabled} data-separate={separator||undefined}
        role={selected === undefined ? 'menuitem' : multiple?'menuitemcheckbox':'menuitemradio'} aria-checked={selected}
        onClick={() => { setOpen(false); anchor.current?.focus({ preventScroll: true }); action() }}>
        {Icon && <Icon size={16}/>}<span>{title}</span>{selected && <Check size={15}/>}
      </button>)}
    </div>, anchor.current?.closest('dialog[open]')??document.body)}
  </>
}
