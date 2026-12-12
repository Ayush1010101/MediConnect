import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { HashRouter } from 'react-router-dom'
import App from '../../LuMIAQ/review-bridge-frontend/src/App.jsx'
import '../../LuMIAQ/review-bridge-frontend/src/index.css'

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <HashRouter>
      <App />
    </HashRouter>
  </StrictMode>,
)
