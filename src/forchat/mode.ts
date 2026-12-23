declare global {const __FORCHAT_HOST__:boolean}

// The production renderer has no demo entry, even on an unexpected URL.
export function isForChat() {
  return typeof __FORCHAT_HOST__!=='undefined'&&__FORCHAT_HOST__||
    typeof window!=='undefined'&&(window.forchat?.isElectron===true||
    (['http:','https:'].includes(location.protocol)&&/^\/ui(?:\/|$)/.test(location.pathname)))
}
