import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
// 拉丁字形用自带的 Inter Variable（Linear/Vercel 同款），中文落系统字体；
// unicode-range 分包，浏览器只下载用到的子集。
import '@fontsource-variable/inter'
// 顺序即层叠顺序：参数 → 基础 → 应用 → 登录页。不要调换。
import './styles/tokens.css'
import './styles/base.css'
import './styles/app.css'
import './styles/auth.css'
import './styles/research.css'
import App from './App.tsx'
import ErrorBoundary from './components/ErrorBoundary.tsx'
import { initTheme } from './theme.ts'

initTheme() // 渲染前同步应用已保存主题，避免首帧闪烁

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ErrorBoundary>
      <App />
    </ErrorBoundary>
  </StrictMode>,
)
