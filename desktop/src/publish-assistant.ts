import { createApp } from 'vue'
import { startAppearance } from './appearance'
import PublishAssistantView from './views/PublishAssistantView.vue'
import './style.css'

const stopAppearance = startAppearance()
if (import.meta.hot) import.meta.hot.dispose(stopAppearance)

const params = new URLSearchParams(window.location.search)
const accountId = params.get('account_id') || ''
const initialVideoKey = params.get('video_key') || ''

createApp(PublishAssistantView, { accountId, initialVideoKey }).mount('#app')
