import { createApp } from 'vue'
import { startAppearance } from './appearance'
import LiveProductSearchView from './views/LiveProductSearchView.vue'
import './style.css'

const stopAppearance = startAppearance()
if (import.meta.hot) import.meta.hot.dispose(stopAppearance)

const monitorId = new URLSearchParams(window.location.search).get('monitor_id') || ''
createApp(LiveProductSearchView, { monitorId }).mount('#app')
