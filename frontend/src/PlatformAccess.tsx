import { useEffect, useState } from 'react'
import './platform-access.css'

const root = '/dios/access/'
const api = '/dios/api/os/runtime/access/'
const path = location.pathname.slice(root.length)
const [kind, id] = path.split('/')
const call = new URLSearchParams(location.search).get('follow')

type Permissions = {enabled: boolean, runs: string[], targets: Record<string, boolean>}
type Grant = {principal: string, subject: string, version: number, permissions: Permissions, maximum: Permissions}
type Target = {agent_id: string, model: string, runtime_state: string, version: string, profile_digest: string, configured: boolean, can_configure: boolean, skills: string[]}
type Run = {id: string, state: string, version: number, profile_id: string, updated_at: number, attempt_id?: string}
type Intent = {nonce: string, expected_version: string, profile_digest: string}
type Data = Target | Run | {items: (Run | Target | Grant)[]}

async function request(route: string, method = 'GET', value?: unknown) {
  const response = await fetch(api + route, { method, headers: {'Content-Type': 'application/json', 'X-CSRF-Token': '1'},
    body: JSON.stringify(value), redirect: 'error', cache: 'no-store' })
  const body = await response.json()
  if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : '请求未完成')
  return body
}

function Binding({row}: {row: Grant}) {
  const [value, set] = useState(row.permissions)
  const [version, revise] = useState(row.version)
  const [message, report] = useState('')
  async function save() {
    try {
      const result = await request('grants/' + encodeURIComponent(row.principal), 'PUT', {version, permissions: value})
      revise(result.version)
      report('授权已保存')
    } catch (e) { report(String(e)) }
  }
  return <section>
    <h2>{row.principal}</h2><p>身份源用户标识 {row.subject}</p>
    <label>启用绑定<input type="checkbox" checked={value.enabled} onChange={e => set({...value, enabled:e.target.checked})}/></label>
    {row.maximum.runs.map(r => <label key={r}>读取运行 {r}
      <input type="checkbox" checked={value.runs.includes(r)} onChange={e => set({...value,
        runs:e.target.checked ? [...value.runs,r] : value.runs.filter(x => x !== r)})}/></label>)}
    {Object.entries(row.maximum.targets).map(([t,write]) => <label key={t}>目标 {t}
      <select value={!(t in value.targets) ? 'none' : value.targets[t] ? 'write' : 'read'}
        onChange={e => {
          const targets = {...value.targets}
          if (e.target.value === 'none') delete targets[t]
          else targets[t] = e.target.value === 'write'
          set({...value, targets})
        }}>
        <option value="none">无权访问</option><option value="read">只读</option>
        {write && <option value="write">读取与配置</option>}
      </select></label>)}
    <button onClick={save}>保存授权</button> <span role="status">{message}</span>
  </section>
}

function Configuration({target, intent}: {target: Target, intent?: Intent}) {
  const [message, report] = useState('')
  const [busy, lock] = useState(false)
  const conflict = intent && (intent.expected_version !== target.version || intent.profile_digest !== target.profile_digest)
  async function submit(cancel: boolean) {
    lock(true)
    const values = {expected_version:target.version, profile_digest:target.profile_digest}
    try {
      if (intent) {
        await request(path + '/follow/' + call, 'POST', {nonce:intent.nonce, values:cancel ? null : values})
        report('已回报，等待平台核验。请以配置状态为准。')
      } else {
        await request(path,'POST',values)
        report('配置已保存')
      }
    } catch (e) { report(cancel ? '已停止确认' : '请核对平台状态。' + String(e)) }
  }
  return <section>
    <h2>{target.agent_id}</h2>
    <p>运行状态 {target.runtime_state}</p>
    <p>批准模型 {target.model}</p><p>技能 {target.skills.join('、') || '无'}</p>
    <label>当前版本<input readOnly value={target.version}/></label>
    <label>批准摘要<input readOnly value={target.profile_digest}/></label>
    <p role="status">{target.configured ? '配置已匹配' : '尚未应用批准配置'}</p>
    {target.can_configure && !target.configured && <div className={intent ? 'intent' : ''}>
      <p>{conflict ? '版本已变化，请取消本次操作。' : call !== null && !intent ? '正在等待本页的配置请求。' : '仅更新停止中的目标，不启动服务。'}</p>
      <button disabled={busy || conflict || (call !== null && !intent)} onClick={() => submit(false)}>应用批准配置</button>
      {intent && <button disabled={busy} onClick={() => submit(true)}>取消</button>}
    </div>}
    <span role="status">{message}</span>
  </section>
}

export default function PlatformAccess() {
  const [data, set] = useState<Data>()
  const [intent, offer] = useState<Intent>()
  const [error, fail] = useState('')
  useEffect(() => {
    let active = true
    let stream: EventSource | undefined
    const stop = (reason: string) => {
      if (!active) return
      stream?.close()
      set(undefined)
      fail(reason)
    }
    request(path).then(value => {
      if (!active) return
      set(value)
      if (!id) return
      stream = new EventSource(api + path + '/events' + (call !== null ? '?call=' + encodeURIComponent(call) : ''))
      stream.addEventListener('snapshot', e => set(JSON.parse(e.data)))
      stream.addEventListener('configure', e => offer(JSON.parse(e.data)))
      stream.addEventListener('denied', e => stop(e.data))
      stream.onerror = () => stop('连接已中断，请刷新并核对结果。')
    }).catch(e => stop(String(e)))
    return () => { active = false; stream?.close() }
  }, [])
  return <main className="platform-access">
    <nav><strong>DiOS</strong>{Object.entries({runs:'运行记录',targets:'服务目标',grants:'授权管理'}).map(([key,title]) =>
      <a key={key} href={root+key} aria-current={kind===key ? 'page' : undefined}>{title}</a>)}</nav>
    {error && <section role="alert">无法访问，请核对登录和对象授权。<p>{error}</p></section>}
    {!data && !error && <p>正在核对访问权限…</p>}
    {data && 'items' in data && <>
      {!data.items.length && <section>暂无可访问的记录</section>}
      {kind === 'grants' && <p>仅可调整已登记的绑定与对象。访问时还会核对平台主体和当前领域权限。</p>}
      {data.items.map(row => 'principal' in row ? <Binding key={row.principal} row={row}/> :
        'id' in row ? <a key={row.id} href={root+'runs/'+encodeURIComponent(row.id)}>{row.id} {row.state}</a> :
        <a key={row.agent_id} href={root+'targets/'+encodeURIComponent(row.agent_id)}>{row.agent_id} {row.can_configure?'可配置':'只读'}</a>)}
    </>}
    {data && 'id' in data && <section>
      <h2>{data.id}</h2><p>状态 {data.state}</p><p>运行版本 {data.version}</p>
      <p>运行配置 {data.profile_id}</p><p>当前尝试 {data.attempt_id || '尚未开始'}</p>
      <p>最近更新 {new Date(data.updated_at*1000).toLocaleString()}</p>
    </section>}
    {data && 'agent_id' in data && <Configuration target={data} intent={intent}/>}
  </main>
}
