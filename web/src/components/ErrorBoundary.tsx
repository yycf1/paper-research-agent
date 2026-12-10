import React from 'react'

/**
 * 全局错误边界：渲染期异常不再白屏，给出可读的错误与刷新出口。
 * 事件回调与异步错误（Promise rejection）不在 React 边界覆盖范围内，
 * 那些由 api 层的统一错误提示处理。
 */
interface State {
  error: Error | null
}

export default class ErrorBoundary extends React.Component<{ children: React.ReactNode }, State> {
  state: State = { error: null }

  static getDerivedStateFromError(error: Error): State {
    return { error }
  }

  componentDidCatch(error: Error, info: React.ErrorInfo) {
    // eslint-disable-next-line no-console -- 边界兜底必须留痕，便于从控制台定位
    console.error('界面渲染异常：', error, info.componentStack)
  }

  render() {
    if (this.state.error) {
      return (
        <div className="error-boundary" role="alert">
          <h2>界面出现异常</h2>
          <p>
            页面渲染遇到未处理的错误：{this.state.error.message || String(this.state.error)}
          </p>
          <p className="error-boundary-hint">数据不会丢失；刷新通常可以恢复。</p>
          <button type="button" onClick={() => window.location.reload()}>刷新页面</button>
        </div>
      )
    }
    return this.props.children
  }
}
