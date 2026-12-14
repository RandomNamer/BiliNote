import request from '@/utils/request'

export interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
}

export interface ChatSource {
  text: string
  source_type: 'markdown' | 'transcript'
  section_title?: string
  start_time?: number
  end_time?: number
}

/** 服务端保存的一条问答消息（/api/chat/history）。assistant 消息 status 为 pending 时回答还在后台生成。 */
export interface StoredChatMessage {
  id: string
  role: 'user' | 'assistant'
  content: string
  status?: 'pending' | 'done' | 'failed'
  error?: string
  sources?: ChatSource[]
  model_name?: string
  created_at?: string
}

export interface AskResponse {
  message: StoredChatMessage | null
  messages: StoredChatMessage[]
}

export type IndexStatus = 'idle' | 'indexing' | 'indexed' | 'failed'

export interface ChatStatusResponse {
  indexed: boolean
  status: IndexStatus
}

export const indexTask = async (taskId: string): Promise<void> => {
  return await request.post('/chat/index', { task_id: taskId })
}

export const askQuestion = async (data: {
  task_id: string
  question: string
  history: ChatMessage[]
  provider_id: string
  model_name: string
}): Promise<AskResponse> => {
  // 不设超时：回答在服务端后台生成并保存，这里只是等它做完。连接断了也不要紧，刷新后从 /chat/history 取
  return await request.post('/chat/ask', data, { timeout: 0, suppressToast: true })
}

export const getChatHistory = async (taskId: string): Promise<StoredChatMessage[]> => {
  const res: { messages: StoredChatMessage[] } = await request.get(`/chat/history?task_id=${taskId}`, {
    suppressToast: true,
  })
  return res.messages ?? []
}

export const clearChatHistory = async (taskId: string): Promise<void> => {
  return await request.post('/chat/clear', { task_id: taskId })
}

export const getChatStatus = async (taskId: string): Promise<ChatStatusResponse> => {
  return await request.get(`/chat/status?task_id=${taskId}`)
}
