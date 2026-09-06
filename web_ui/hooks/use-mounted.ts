import { useEffect, useState } from "react"

/** True after the component has mounted (client-only). Use to gate DOM-dependent UI. */
export function useMounted(): boolean {
  const [mounted, setMounted] = useState(false)
  useEffect(() => {
    setMounted(true)
  }, [])
  return mounted
}
