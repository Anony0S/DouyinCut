import { createApp } from 'vue'
import { createPinia } from 'pinia'
import { startAppearance } from './appearance'
import FloatingActivityView from './views/FloatingActivityView.vue'
import './style.css'

const stopAppearance = startAppearance()
if (import.meta.hot) import.meta.hot.dispose(stopAppearance)

createApp(FloatingActivityView).use(createPinia()).mount('#app')
