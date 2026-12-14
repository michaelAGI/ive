import { useEffect, useRef, useState } from 'react'
import { api } from '../../lib/api'
import { AGENTS, readyAccounts } from '../../lib/welcome'
import useExperienceMode from '../../state/experienceMode'

export default function useWelcomeAgent(active) {
  const [cli, setCli] = useState(() => useExperienceMode.getState().provider)
  const [accounts, setAccounts] = useState([])
  const [choices, setChoices] = useState(() => useExperienceMode.getState().chatAccounts)
  const [installed, setInstalled] = useState({})
  const [loading, setLoading] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const [local, setLocal] = useState({})
  const [login, setLogin] = useState(null)
  const [checking, setChecking] = useState(false)
  const [accountError, setAccountError] = useState(false)
  const chosen = useRef(false)
  const mounted = useRef(false)
  const busy = useRef(false)
  const created = useRef({})

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  useEffect(() => {
    if (!active) return
    let disposed = false
    setLoading(true)
    const signal = AbortSignal.timeout(10000)
    Promise.allSettled([api.getCliInfo(signal), api.getAccounts(signal)]).then(([info, saved]) => {
      if (disposed) return
      const available = info.value?.available_clis || {}
      setInstalled(available)
      if (!chosen.current) {
        setCli(current => available[current] === false
          ? Object.keys(AGENTS).find(id => available[id]) || current : current)
      }
      setAccounts(Array.isArray(saved.value) ? saved.value : [])
      setAccountError(saved.status === 'rejected')
      setLoading(false)
    })
    return () => { disposed = true }
  }, [active, refresh])

  const selectAccount = id => setChoices(previous => ({ ...previous, [cli]: id || null }))
  const checkLocal = async () => {
    if (busy.current) return
    busy.current = true
    setChecking(true)
    setLogin(null)
    let status
    try { status = (await api.checkLocalLogin(cli)).status }
    catch { status = 'unknown' }
    if (status === 'missing') setInstalled(value => ({ ...value, [cli]: false }))
    if (status === 'signed_in') setInstalled(value => ({ ...value, [cli]: true }))
    setLocal(value => ({ ...value, [cli]: status }))
    setChecking(false)
    busy.current = false
  }

  // This is the same account-scoped browser login as Settings. Never touch
  // the normal terminal login or re-authenticate a different saved account.
  const signIn = async () => {
    if (busy.current) return
    busy.current = true
    setLogin({ cli, phase: 'opening' })
    try {
      let account = created.current[cli]
      if (!account) {
        account = await api.createAccount({
          name: AGENTS[cli].name + ' · IVE', type: 'oauth', cli_type: cli, is_default: false,
        })
        if (!account?.id) throw new Error('Missing account')
        created.current[cli] = account
      }
      if (!mounted.current) return
      const result = await api.setupBrowser(account.id, cli, { driver: 'ive' })
      if (!result?.ok) throw new Error('Login failed')
      setLogin({
        cli, account, phase: 'waiting',
        manualUrl: result.status === 'action_required' && result.auth_url?.startsWith('https://')
          ? result.auth_url : null,
      })
    } catch (error) {
      if (error.body?.status === 'in_progress' && created.current[cli]) {
        setLogin({ cli, phase: 'waiting', account: created.current[cli] })
      } else setLogin({ cli, phase: 'failed' })
    } finally { busy.current = false }
  }

  useEffect(() => {
    if (login?.phase !== 'waiting') return
    const { account, cli: provider } = login
    let disposed = false
    let timer
    const deadline = Date.now() + 180000
    async function check() {
      const result = await api.getAuthStatus(account.id, provider).catch(() => null)
      if (disposed) return
      if (result?.credentials_verified && result.account_id === account.id && result.cli_type === provider) {
        const ready = { ...account, status: 'active', credentials_present: true, credentials_verified_at: result.credentials_verified_at }
        setAccounts(list => [ready, ...list.filter(a => a.id !== ready.id)])
        setChoices(previous => ({ ...previous, [provider]: ready.id }))
        setLogin(null)
        delete created.current[provider]
      } else if (['auth_failed', 'duplicate'].includes(result?.account_status) || Date.now() >= deadline) {
        setLogin({ cli: provider, phase: 'failed' })
      } else timer = setTimeout(check, 2000)
    }
    check()
    return () => { disposed = true; clearTimeout(timer) }
  }, [login])

  const saved = readyAccounts(accounts, cli)
  const accountId = choices[cli] || null
  const account = saved.find(a => a.id === accountId)
  const ready = installed[cli] === true && (accountId ? !!account : local[cli] === 'signed_in')
  return {
    cli, tool: AGENTS[cli], available: installed[cli], saved, account, accountId,
    ready, loading, checking, local: local[cli], accountError, pending: ['opening', 'waiting'].includes(login?.phase),
    login: login?.cli === cli ? login : null,
    selectAgent(id) { chosen.current = true; setCli(id) },
    refresh() { setRefresh(n => n + 1) },
    stopWaiting() { setLogin(null) },
    selectAccount, checkLocal, signIn,
  }
}
