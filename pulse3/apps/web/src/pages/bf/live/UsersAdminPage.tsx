/**
 * Account Profile, Password Management & Role-Based User Administration (/users).
 *
 * - Every signed-in user sees their current role, allowed permissions, and a self-service password change form.
 * - Administrators (role === "admin") additionally manage sub-accounts: create member/admin accounts,
 *   auto-generate high-strength 16-character passwords (shown once with one-click copy), reset passwords
 *   (revoking old sessions immediately), enable/disable accounts, or delete sub-accounts.
 */
import { useState } from 'react';
import { Badge } from '../../../components/Badges';
import { Loading, SectionTitle } from '../../../components/States';
import { useToast } from '../../../components/Toast';
import { fmtTime } from '../../../lib/format';
import { liveOps, useAdminUsers, useAuthMe } from './api';
import './bf-live.css';

export function UsersAdminPage() {
  const toast = useToast();
  const meQ = useAuthMe();
  const me = meQ.data?.data;
  const isAdmin = !!me?.is_admin;
  const usersQ = useAdminUsers(isAdmin);
  const users = usersQ.data?.data?.users ?? [];
  const minLen = usersQ.data?.data?.min_password_len ?? 12;

  // Self password change form
  const [curPw, setCurPw] = useState('');
  const [newPw, setNewPw] = useState('');
  const [confirmPw, setConfirmPw] = useState('');
  const [savingOwnPw, setSavingOwnPw] = useState(false);

  // Admin create user form
  const [username, setUsername] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [role, setRole] = useState<'member' | 'admin'>('member');
  const [autoGenPw, setAutoGenPw] = useState(true);
  const [manualPw, setManualPw] = useState('');
  const [creating, setCreating] = useState(false);

  // One-time revealed password banner after create/reset
  const [revealed, setRevealed] = useState<{ username: string; password: string; note: string } | null>(null);
  const [busyUser, setBusyUser] = useState<string | null>(null);

  async function handleChangeOwnPassword(e: React.FormEvent) {
    e.preventDefault();
    if (newPw.length < minLen) {
      toast.push('bad', `新密码长度不能少于 ${minLen} 位`);
      return;
    }
    if (newPw !== confirmPw) {
      toast.push('bad', '两次输入的新密码不一致');
      return;
    }
    setSavingOwnPw(true);
    try {
      const res = await liveOps.changeOwnPassword(curPw, newPw);
      toast.push('good', res.data?.message || '密码修改成功');
      setCurPw('');
      setNewPw('');
      setConfirmPw('');
    } catch (err: unknown) {
      toast.push('bad', err instanceof Error ? err.message : '修改密码失败');
    } finally {
      setSavingOwnPw(false);
    }
  }

  async function handleCreateUser(e: React.FormEvent) {
    e.preventDefault();
    const u = username.trim();
    if (!u) {
      toast.push('bad', '请填写要创建的账号名');
      return;
    }
    if (!autoGenPw && manualPw.length < minLen) {
      toast.push('bad', `密码长度不能少于 ${minLen} 位`);
      return;
    }
    setCreating(true);
    try {
      const res = await liveOps.adminCreateUser({
        username: u,
        display_name: displayName.trim() || u,
        role,
        password: autoGenPw ? undefined : manualPw,
        generate_password: autoGenPw,
      });
      toast.push('good', res.data?.message || `已创建账号 ${u}`);
      if (res.data?.generated_password) {
        setRevealed({
          username: res.data.user?.username ?? u,
          password: res.data.generated_password,
          note: '系统只加密保存哈希，此初始密码仅展示这一次，请立刻复制发给对应成员。',
        });
      }
      setUsername('');
      setDisplayName('');
      setManualPw('');
      await usersQ.refetch();
    } catch (err: unknown) {
      toast.push('bad', err instanceof Error ? err.message : '创建账号失败');
    } finally {
      setCreating(false);
    }
  }

  async function handleResetPassword(targetUser: string) {
    setBusyUser(targetUser);
    try {
      const res = await liveOps.adminResetPassword(targetUser, { generate_password: true });
      toast.push('good', res.data?.message || `已重置 ${targetUser} 密码`);
      if (res.data?.generated_password) {
        setRevealed({
          username: targetUser,
          password: res.data.generated_password,
          note: `已重置「${targetUser}」密码并强制退出其旧登录会话；此新密码仅显示这一次，请立即复制保存。`,
        });
      }
      await usersQ.refetch();
    } catch (err: unknown) {
      toast.push('bad', err instanceof Error ? err.message : '重置密码失败');
    } finally {
      setBusyUser(null);
    }
  }

  async function handleToggleStatus(targetUser: string, nextEnabled: boolean) {
    setBusyUser(targetUser);
    try {
      const res = await liveOps.adminSetUserStatus(targetUser, nextEnabled);
      toast.push('good', res.data?.message || '状态已更新');
      await usersQ.refetch();
    } catch (err: unknown) {
      toast.push('bad', err instanceof Error ? err.message : '状态修改失败');
    } finally {
      setBusyUser(null);
    }
  }

  async function handleDeleteUser(targetUser: string) {
    if (!window.confirm(`确定要永久删除账号「${targetUser}」吗？删除后该账号将立即无法登录。`)) return;
    setBusyUser(targetUser);
    try {
      const res = await liveOps.adminDeleteUser(targetUser);
      toast.push('good', res.data?.message || `已删除 ${targetUser}`);
      await usersQ.refetch();
    } catch (err: unknown) {
      toast.push('bad', err instanceof Error ? err.message : '删除账号失败');
    } finally {
      setBusyUser(null);
    }
  }

  async function copyText(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      toast.push('good', '已复制到剪贴板');
    } catch {
      toast.push('info', '浏览器未开放自动复制，请手动选中复制');
    }
  }

  return (
    <div className="page">
      <SectionTitle
        title="账号与权限管理"
        hint="管理员拥有全站所有控制与账号分配权限；普通子账号可查看全站行情、选股、深度诊股与维护个人自选，但无权修改用户、调用付费大模型或操作后台自愈同步。"
        right={
          <a className="btn btn-small" href="/logout">
            退出当前登录
          </a>
        }
      />

      {meQ.isLoading && !me && <Loading label="读取当前账号权限信息…" />}

      {me && (
        <div className="nx-grid-2" style={{ marginBottom: 14 }}>
          {/* 当前登录账号卡片 */}
          <section className="card" aria-label="当前账号与权限">
            <div className="ls-hero-top" style={{ marginBottom: 8 }}>
              <div>
                <div className="eyebrow">当前已登录身份</div>
                <h3 style={{ margin: '2px 0' }}>
                  {me.display_name} <span className="muted mono">({me.username})</span>
                </h3>
              </div>
              <Badge tone={me.is_admin ? 'good' : 'neutral'}>{me.role_label_cn}</Badge>
            </div>
            <div className="small muted" style={{ marginBottom: 8 }}>当前账号已授权范围：</div>
            <div className="chips">
              {me.permissions_cn.map((p) => (
                <Badge key={p} tone={me.is_admin ? 'good' : 'neutral'}>{p}</Badge>
              ))}
            </div>
          </section>

          {/* 本人修改密码 */}
          <section className="card" aria-label="修改本人登录密码">
            <h3 style={{ marginTop: 0, marginBottom: 8 }}>修改本人登录密码</h3>
            <form onSubmit={(e) => void handleChangeOwnPassword(e)} style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              <input
                type="password"
                value={curPw}
                onChange={(e) => setCurPw(e.target.value)}
                placeholder="请输入当前密码"
                autoComplete="current-password"
                required
              />
              <input
                type="password"
                value={newPw}
                onChange={(e) => setNewPw(e.target.value)}
                placeholder={`请输入新密码（至少 ${minLen} 位，建议字母+数字+英文符号）`}
                autoComplete="new-password"
                minLength={minLen}
                required
              />
              <input
                type="password"
                value={confirmPw}
                onChange={(e) => setConfirmPw(e.target.value)}
                placeholder="请再次确认新密码"
                autoComplete="new-password"
                minLength={minLen}
                required
              />
              <div>
                <button className="btn btn-small" type="submit" disabled={savingOwnPw}>
                  {savingOwnPw ? '保存中…' : '保存新密码（旧设备自动退出）'}
                </button>
              </div>
            </form>
          </section>
        </div>
      )}

      {/* 一次性初始/重置密码提示框 */}
      {revealed && (
        <section
          className="card"
          aria-label="一次性生成安全密码"
          style={{ marginBottom: 14, border: '2px solid var(--accent)' }}
        >
          <div className="ls-hero-top">
            <div>
              <b>账号「{revealed.username}」的安全密码已生成（仅展示一次）：</b>
              <div style={{ marginTop: 6, display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
                <code style={{ fontSize: '1.15rem', padding: '4px 10px', borderRadius: 6, background: 'var(--bg-subtle, rgba(127,127,127,0.12))' }}>
                  {revealed.password}
                </code>
                <button className="btn btn-small" onClick={() => void copyText(revealed.password)}>一键复制密码</button>
                <button className="btn btn-small btn-ghost" onClick={() => setRevealed(null)}>我已保存，关闭提示</button>
              </div>
              <div className="small muted" style={{ marginTop: 6 }}>{revealed.note}</div>
            </div>
          </div>
        </section>
      )}

      {/* 管理员专属：新增账号 + 账号列表 */}
      {me && !isAdmin && (
        <section className="card">
          <div className="small muted">
            您当前登录的是普通子账号（<b>{me.username}</b>），仅管理员账号可查看和管理全站子账号、触发付费大模型及后台系统操作。
          </div>
        </section>
      )}

      {isAdmin && (
        <>
          <section className="card" aria-label="新增子账号或管理员" style={{ marginBottom: 14 }}>
            <h3 style={{ marginTop: 0, marginBottom: 8 }}>新增网站账号（仅管理员可见）</h3>
            <form onSubmit={(e) => void handleCreateUser(e)} style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 10, alignItems: 'end' }}>
              <label className="small">
                登录账号名（必填）
                <input
                  type="text"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  placeholder="例如 DemoMember"
                  required
                  style={{ width: '100%', marginTop: 4 }}
                />
              </label>
              <label className="small">
                显示昵称
                <input
                  type="text"
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                  placeholder="例如 DemoMember（可留空）"
                  style={{ width: '100%', marginTop: 4 }}
                />
              </label>
              <label className="small">
                角色权限
                <select
                  value={role}
                  onChange={(e) => setRole(e.target.value as 'member' | 'admin')}
                  style={{ width: '100%', marginTop: 4 }}
                >
                  <option value="member">普通子账号（看行情/选股/诊股/个人自选）</option>
                  <option value="admin">管理员（拥有全部系统与用户管理权限）</option>
                </select>
              </label>
              <label className="small check" style={{ paddingBottom: 6 }}>
                <input
                  type="checkbox"
                  checked={autoGenPw}
                  onChange={(e) => setAutoGenPw(e.target.checked)}
                />
                自动生成 16 位高强度随机密码（推荐）
              </label>
              {!autoGenPw && (
                <label className="small">
                  自定义初始密码（至少 {minLen} 位）
                  <input
                    type="password"
                    value={manualPw}
                    onChange={(e) => setManualPw(e.target.value)}
                    minLength={minLen}
                    required
                    style={{ width: '100%', marginTop: 4 }}
                  />
                </label>
              )}
              <div>
                <button className="btn btn-small" type="submit" disabled={creating}>
                  {creating ? '创建中…' : '+ 创建账号'}
                </button>
              </div>
            </form>
          </section>

          <section className="card" aria-label="全站账号列表">
            <div className="ls-hero-top" style={{ marginBottom: 10 }}>
              <div>
                <h3 style={{ margin: 0 }}>全站已配置账号清单（共 {users.length} 个）</h3>
                <div className="small muted">所有密码均只保存 scrypt 单向加密哈希；重置密码或停用子账号后，其已登录浏览器会在下一次请求立即失效。</div>
              </div>
              <button className="btn btn-small" onClick={() => void usersQ.refetch()} disabled={usersQ.isFetching}>
                {usersQ.isFetching ? '刷新中…' : '刷新列表'}
              </button>
            </div>

            {usersQ.isLoading && users.length === 0 && <Loading label="读取账号清单…" />}

            <div className="ls-table-wrap">
              <table className="ls-table small">
                <thead>
                  <tr>
                    <th>登录账号名</th>
                    <th>显示昵称</th>
                    <th>角色权限</th>
                    <th>账号状态</th>
                    <th>创建时间</th>
                    <th>最近登录</th>
                    <th>管理员操作</th>
                  </tr>
                </thead>
                <tbody>
                  {users.map((u) => {
                    const isSelf = me && u.username.toLowerCase() === me.username.toLowerCase();
                    const busy = busyUser === u.username;
                    return (
                      <tr key={u.username}>
                        <td>
                          <b className="mono">{u.username}</b>
                          {isSelf && <span className="muted">（当前账号）</span>}
                        </td>
                        <td>{u.display_name}</td>
                        <td><Badge tone={u.is_admin ? 'good' : 'neutral'}>{u.role_label_cn}</Badge></td>
                        <td><Badge tone={u.enabled ? 'good' : 'bad'}>{u.enabled ? '正常启用' : '已停用'}</Badge></td>
                        <td className="muted">{u.created_at ? fmtTime(u.created_at) : '—'}</td>
                        <td className="muted">{u.last_login_at ? fmtTime(u.last_login_at) : '尚未登录'}</td>
                        <td>
                          <div className="chips">
                            <button
                              className="btn btn-small"
                              disabled={busy}
                              onClick={() => void handleResetPassword(u.username)}
                            >
                              重置随机密码
                            </button>
                            {!isSelf && (
                              <>
                                <button
                                  className="btn btn-small btn-ghost"
                                  disabled={busy}
                                  onClick={() => void handleToggleStatus(u.username, !u.enabled)}
                                >
                                  {u.enabled ? '停用' : '重新启用'}
                                </button>
                                <button
                                  className="btn btn-small btn-ghost"
                                  disabled={busy}
                                  onClick={() => void handleDeleteUser(u.username)}
                                >
                                  删除
                                </button>
                              </>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </div>
  );
}
