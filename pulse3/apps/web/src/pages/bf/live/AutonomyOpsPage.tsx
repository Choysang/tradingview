/**
 * Closed-Loop Autonomous Patrol & Self-Healing Ops Console (/ops).
 *
 * Unifies the 5-stage closed-loop automation pipeline, live health checks, Windows scheduled tasks,
 * 11 canonical data source monitors, and durable auto-healing patrol history into one clean screen.
 */
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { ApiError } from '../../../api/client';
import { Badge } from '../../../components/Badges';
import { EmptyState, ErrorState, Loading, SectionTitle } from '../../../components/States';
import { useToast } from '../../../components/Toast';
import { useOptionalUpdatesStatus } from '../../../hooks/useUpdates';
import { fmtTime } from '../../../lib/format';
import {
  plainActionText,
  plainFreshnessState,
  plainRegimeCode,
  plainRuntimeState,
  plainSourceName,
  plainTaskName,
} from '../../../lib/plainChinese';
import { liveOps, useAutonomyOverview } from './api';
import './bf-live.css';

const STATUS_META = {
  healthy: { label: '全链路闭环正常', tone: 'good' as const },
  attention: { label: '运行中 · 有待关注项', tone: 'warn' as const },
  degraded: { label: '存在异常项 · 建议核查', tone: 'bad' as const },
};

const CHECK_TONE = {
  ok: { label: '正常', tone: 'good' as const },
  warn: { label: '关注', tone: 'warn' as const },
  fail: { label: '异常', tone: 'bad' as const },
};

export function AutonomyOpsPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const upd = useOptionalUpdatesStatus();
  const q = useAutonomyOverview();
  const d = q.data?.data;

  const healNow = useMutation({
    mutationFn: () => liveOps.healNow(),
    onSuccess: (res) => {
      const acts = res.data.actions_taken ?? [];
      toast.push('good', `自愈巡检已完成（${res.data.overall_status === 'healthy' ? '全链路正常' : '已留痕'}）：执行动作 ${acts.length} 项`);
      void qc.invalidateQueries({ queryKey: ['bf-live'] });
      upd?.refreshAllNow();
      void q.refetch();
    },
    onError: (err) => toast.push('bad', err instanceof ApiError ? err.message : '自愈巡检触发失败，请稍后重试'),
  });

  const overall = d ? (STATUS_META[d.overall_status] ?? STATUS_META.attention) : STATUS_META.attention;

  return (
    <div className="page">
      <SectionTitle
        title="系统定时巡检与自动修复中心"
        hint="自动监控全A 5,500+ 行情采集、多渠道财经快讯、大盘攻守调权、65套战法历史回测赛马与全天候自动修复的完整运行状态。"
        right={
          <div className="chips">
            <Link className="btn btn-small" to="/data">数据通道明细</Link>
            <Link className="btn btn-small" to="/alerts">盘面提醒中心</Link>
            <button
              className="btn btn-small btn-on"
              onClick={() => healNow.mutate()}
              disabled={healNow.isPending}
            >
              {healNow.isPending ? '正在自动体检与修复…' : '一键自动体检与修复'}
            </button>
            <button
              className="btn btn-small"
              onClick={() => {
                upd?.refreshAllNow();
                void q.refetch();
              }}
              disabled={q.isFetching}
            >
              {q.isFetching ? '读取中…' : '刷新状态'}
            </button>
          </div>
        }
      />

      {q.isLoading && !d && <Loading label="读取系统巡检与后台任务状态…" />}
      {q.error && !d && <ErrorState error={q.error} what="系统巡检状态" onRetry={() => void q.refetch()} />}

      {d && (
        <>
          <section className="ls-hero" aria-label="闭环自运行总览">
            <div className="ls-hero-top">
              <div className="chips">
                <Badge tone={overall.tone}>{overall.label}</Badge>
                <Badge tone={d.session_clock.is_trading ? 'good' : 'neutral'}>{d.session_clock.label}</Badge>
                <Badge tone={upd?.streamState === 'live' ? 'good' : 'neutral'}>
                  {upd?.streamState === 'live' ? '实时行情推送已连接' : '定时自动同步中'}
                </Badge>
                <Badge tone="neutral">当前大盘环境：{d.market_regime.label}</Badge>
              </div>
              <span className="small muted">统计时间：{fmtTime(d.generated_at)}</span>
            </div>

            {(d.recommendations ?? []).length > 0 && (
              <div className="notice notice-warn" role="status">
                <b>巡检建议：</b>
                <span>{(d.recommendations ?? []).join('；')}</span>
              </div>
            )}

            {(d.latest_actions_taken ?? []).length > 0 && (
              <div className="notice notice-info" role="status">
                <b>最近自动修复记录：</b>
                <span>{(d.latest_actions_taken ?? []).map(plainActionText).join('；')}</span>
              </div>
            )}

            {/* 5-Stage Closed-Loop Pipeline */}
            <div className="ops-stage-grid" aria-label="五阶段自我迭代闭环">
              {(d.closed_loop_stages ?? []).map((st) => {
                const ct = CHECK_TONE[st.status] ?? CHECK_TONE.warn;
                return (
                  <div key={st.stage_id} className="ops-stage-card">
                    <div className="ls-hero-top">
                      <b style={{ fontSize: '0.88rem' }}>{st.title}</b>
                      <Badge tone={ct.tone}>{ct.label}</Badge>
                    </div>
                    <div className="small" style={{ marginTop: 4 }}>{st.metric}</div>
                    <div className="small muted" style={{ marginTop: 4 }}>{st.schedule}</div>
                    <div className="small muted mono" style={{ marginTop: 4 }}>最近执行：{fmtTime(st.last_run_at)}</div>
                  </div>
                );
              })}
            </div>
          </section>

          {/* Live Health Checks */}
          <section className="card" aria-label="实时巡检项明细">
            <h3 style={{ marginTop: 0 }}>实时链路巡检项（{(d.checks ?? []).length} 项）</h3>
            <div className="ops-check-grid">
              {(d.checks ?? []).map((c) => {
                const ct = CHECK_TONE[c.status] ?? CHECK_TONE.warn;
                return (
                  <div key={c.check_id} className="ops-check-item">
                    <div className="ls-hero-top">
                      <b>{c.label}</b>
                      <Badge tone={ct.tone}>{ct.label}</Badge>
                    </div>
                    <div className="small muted" style={{ marginTop: 4 }}>{c.detail}</div>
                  </div>
                );
              })}
            </div>
          </section>

          {/* Windows Scheduled Tasks + 11 Canonical Sources side by side */}
          <div className="ops-split">
            <section className="card" aria-label="服务器定时任务与常驻服务">
              <h3 style={{ marginTop: 0 }}>后台自动运行任务与常驻服务</h3>
              {(d.scheduled_tasks ?? []).length === 0 ? (
                <EmptyState>尚未收到后台任务状态；系统每 30 分钟自动巡检并更新一次。</EmptyState>
              ) : (
                <div className="ls-table-wrap">
                  <table className="ls-table">
                    <thead>
                      <tr>
                        <th>后台任务说明</th>
                        <th>运行状态</th>
                        <th className="ls-num">上次结果</th>
                        <th>下次计划时间</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(d.scheduled_tasks ?? []).map((t) => {
                        const ok = t.state === 'Running' || t.last_result === 0 || t.last_result === 267009 || t.last_result === 267011 || t.last_result === 267014 || t.last_result === 2147946720 || t.last_result == null;
                        return (
                          <tr key={t.name}>
                            <td><b>{plainTaskName(t.name)}</b></td>
                            <td><Badge tone={t.state === 'Running' ? 'good' : 'neutral'}>{t.state === 'Running' ? '持续运行中' : '定时待命'}</Badge></td>
                            <td className="ls-num">
                              <Badge tone={ok ? 'good' : 'warn'}>{t.state === 'Running' ? '运行正常' : (ok ? '执行成功' : `异常(${t.last_result})`)}</Badge>
                            </td>
                            <td className="small muted">{t.next_run || '全天候常驻'}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            <section className="card" aria-label="核心数据通道健康状态">
              <h3 style={{ marginTop: 0 }}>
                {d.source_health.total_sources} 条核心数据通道（运行正常 {d.source_health.runtime_healthy_count}/{d.source_health.total_sources}）
              </h3>
              <div className="ls-table-wrap">
                <table className="ls-table">
                  <thead>
                    <tr>
                      <th>数据来源</th>
                      <th>通道状态</th>
                      <th>更新情况</th>
                      <th>最近收到数据</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(d.source_health?.sources ?? []).map((s) => (
                      <tr key={s.source_id}>
                        <td>{plainSourceName(s.source_id)}</td>
                        <td><Badge tone={s.runtime_state === 'healthy' ? 'good' : 'warn'}>{plainRuntimeState(s.runtime_state)}</Badge></td>
                        <td><Badge tone={s.freshness_state === 'current' ? 'good' : 'neutral'}>{plainFreshnessState(s.freshness_state)}</Badge></td>
                        <td className="small muted">{fmtTime(s.last_success_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </div>

          {/* Durable Patrol History */}
          <section className="card" aria-label="历史巡检与自愈台账">
            <h3 style={{ marginTop: 0 }}>最近自动巡检与修复记录（每 30 分钟自动留痕）</h3>
            {(d.patrol_history ?? []).length === 0 ? (
              <EmptyState>尚未记录定时巡检快照，系统每 30 分钟自动巡检并持续追加留痕。</EmptyState>
            ) : (
              <div className="ls-table-wrap">
                <table className="ls-table">
                  <thead>
                    <tr>
                      <th>巡检时间</th>
                      <th>体检结论</th>
                      <th>当时大盘环境</th>
                      <th className="ls-num">正常 / 关注 / 异常</th>
                      <th>自动修复动作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(d.patrol_history ?? []).map((p) => {
                      const sm = STATUS_META[p.overall_status] ?? STATUS_META.attention;
                      return (
                        <tr key={p.patrol_id}>
                          <td className="small">{fmtTime(p.checked_at)}</td>
                          <td><Badge tone={sm.tone}>{sm.label}</Badge></td>
                          <td className="small">{plainRegimeCode(p.market_regime_code)}</td>
                          <td className="ls-num">{p.ok_count} / {p.warn_count} / {p.fail_count}</td>
                          <td className="small">{p.actions_taken.length ? p.actions_taken.map(plainActionText).join('；') : '各项正常，无需修复'}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
