import React from 'react';
import { createRoot } from 'react-dom/client';
import App from './LiveApp.jsx';
import DemoApp from './App.jsx';
import { DEMO_MODE } from './services/api.js';
import './styles.css';

createRoot(document.getElementById('root')).render(<React.StrictMode>{DEMO_MODE ? <DemoApp/> : <App/>}</React.StrictMode>);
import './brand.css';
import './pages.css';
import './integration.css';
import './camera-settings.css';
import './settings-polish.css';
import './ai-status.css';
import './recent-events.css';

import './operational-reset.css';

import './security-retention.css';
