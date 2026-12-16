import { Component, type ErrorInfo, type ReactNode } from 'react';

interface Props {
  children: ReactNode;
  resetKey?: string;
}

interface State {
  error: Error | null;
}

/** Route-aware React ErrorBoundary preventing single-widget exceptions from blanking the SPA. */
export class ErrorBoundary extends Component<Props, State> {
  override state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  override componentDidUpdate(prevProps: Props) {
    if (this.state.error && prevProps.resetKey !== this.props.resetKey) {
      this.setState({ error: null });
    }
  }

  override componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('[Pulse ErrorBoundary]', error, info.componentStack);
  }

  reset = () => this.setState({ error: null });

  override render() {
    if (!this.state.error) return this.props.children;
    return (
      <section className="card" role="alert" style={{ margin: '24px auto', maxWidth: 640 }}>
        <div className="state state-error">
          <strong>页面渲染出现异常</strong>
          <div className="small">
            当前视图遇到未预期错误（{this.state.error.message || '未知错误'}），不影响后端数据安全。
          </div>
          <div className="chips" style={{ marginTop: 8 }}>
            <button type="button" className="btn btn-small btn-on" onClick={this.reset}>
              重新渲染
            </button>
            <a href="/" className="btn btn-small">
              返回首页
            </a>
          </div>
        </div>
      </section>
    );
  }
}
