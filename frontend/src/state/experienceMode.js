import { create } from 'zustand'

export const EXPERIENCE_KEY = 'ive.experience-mode.v1'

export function readExperience(storage = globalThis.localStorage) {
  try {
    const saved = JSON.parse(storage?.getItem(EXPERIENCE_KEY) || 'null') || {}
    const previousTerminalPreference = storage?.getItem('cc-terminalBoardMode') === '1'
    return {
      mode: saved.mode === 'dev' || (!saved.mode && previousTerminalPreference) ? 'dev' : 'chat',
      provider: saved.provider === 'codex' ? 'codex' : 'claude',
      homeDraft: typeof saved.homeDraft === 'string' ? saved.homeDraft : '',
      workspaceId: typeof saved.workspaceId === 'string' ? saved.workspaceId : null,
      firstChat: saved.setupPending && saved.homeDraft ? { ready: false } : null,
      chatAccounts: Object.fromEntries(['claude', 'codex']
        .filter(id => typeof saved.chatAccounts?.[id] === 'string' && saved.chatAccounts[id])
        .map(id => [id, saved.chatAccounts[id]])),
    }
  } catch { return { mode: 'chat', provider: 'claude', homeDraft: '', workspaceId: null, chatAccounts: {} } }
}

// Choices for new chats only. Never start/stop a process, change permission
// policy, switch a running session's provider, or overwrite its layout here.
const useExperienceMode = create((set, get) => {
  const update = (patch) => {
    set(patch)
    const { mode, provider, homeDraft, workspaceId, chatAccounts, firstChat } = get()
    const setupPending = !!firstChat && (!firstChat.ready || firstChat.provider !== provider)
    try { localStorage.setItem(EXPERIENCE_KEY, JSON.stringify({ mode, provider, homeDraft, workspaceId, chatAccounts, setupPending })) } catch { /* private mode */ }
  }
  return {
    ...readExperience(),
    firstSessionId: null,
    prepareFirstChat: ({ provider, workspaceId, text, accountId, ready }) => update({
      mode: 'chat', provider, workspaceId, homeDraft: text,
      chatAccounts: { ...get().chatAccounts, [provider]: accountId || null },
      firstChat: { provider, ready },
    }),
    leaveFirstChat: (sessionId = null) => update({ firstChat: null, firstSessionId: sessionId }),
    dismissFirstSession: () => set({ firstSessionId: null }),
    setChatAccount: (provider, id) => update({
      chatAccounts: { ...get().chatAccounts, [provider]: id || null },
      firstChat: get().firstChat ? { provider, ready: !!id } : null,
    }),
    setMode: (mode) => update({ mode: mode === 'dev' ? 'dev' : 'chat' }),
    setProvider: (provider) => update({ provider: provider === 'codex' ? 'codex' : 'claude' }),
    setHomeDraft: (homeDraft) => update({ homeDraft: String(homeDraft || '') }),
    setWorkspaceId: (workspaceId) => update({ workspaceId: workspaceId || null }),
  }
})

export default useExperienceMode
