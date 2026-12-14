import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { ChatSource } from '@/services/chat'

export interface ChatMessage {
  id?: string
  role: 'user' | 'assistant'
  content: string
  sources?: ChatSource[]
  status?: 'pending' | 'done' | 'failed'
  error?: string
}

interface ChatState {
  chatHistory: Record<string, ChatMessage[]>
  addMessage: (taskId: string, msg: ChatMessage) => void
  setMessages: (taskId: string, msgs: ChatMessage[]) => void
  clearChat: (taskId: string) => void
  getMessages: (taskId: string) => ChatMessage[]
}

export const useChatStore = create<ChatState>()(
  persist(
    (set, get) => ({
      chatHistory: {},

      addMessage: (taskId, msg) =>
        set(state => ({
          chatHistory: {
            ...state.chatHistory,
            [taskId]: [...(state.chatHistory[taskId] || []), msg],
          },
        })),

      // 用服务端记录整体替换（服务端是唯一来源，localStorage 只是缓存）
      setMessages: (taskId, msgs) =>
        set(state => ({ chatHistory: { ...state.chatHistory, [taskId]: msgs } })),

      clearChat: (taskId) =>
        set(state => {
          const { [taskId]: _, ...rest } = state.chatHistory
          return { chatHistory: rest }
        }),

      getMessages: (taskId) => get().chatHistory[taskId] || [],
    }),
    {
      name: 'bilinote-chat-storage',
    },
  ),
)
