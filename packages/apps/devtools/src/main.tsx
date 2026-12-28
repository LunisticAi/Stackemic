import React from 'react';
import { createRoot } from 'react-dom/client';
import './index.css';
import App from './App';
import { applyTheme, resolveEffectiveTheme, resolveInitialTheme, resolveSystemTheme } from './theme';

const initialThemeMode = resolveInitialTheme();
applyTheme(resolveEffectiveTheme(initialThemeMode, resolveSystemTheme()));

createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
