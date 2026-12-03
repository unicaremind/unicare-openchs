"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { codes, packageSchema, resultSchema, statusLabels, submissionSchema, type GroupResult, type PackageInfo } from "../lib/contracts";

const outcomeLabels = { matched: "命中", not_matched: "未命中", unknown: "未知", skipped: "跳过" };

async function jsonResponse(response: Response) {
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || "请求失败，请稍后重试。");
  return body;
}

export default function Workbench() {
  const [pkg, setPackage] = useState<PackageInfo | null>(null);
  const [packageError, setPackageError] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<GroupResult | null>(null);
  const [tab, setTab] = useState<"summary" | "trace" | "json">("summary");
  const resultPanel = useRef<HTMLElement>(null);
  useEffect(() => {
    if (result || error) resultPanel.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [result, error]);

  async function refreshPackage() {
    setLoading(true); setPackage(null); setPackageError(""); setResult(null); setError("");
    try { setPackage(packageSchema.parse(await jsonResponse(await fetch("/api/package", { cache: "no-store" })))); }
    catch { setPackageError("无法读取规则包。请确认 Python 分组服务已启动，然后重试。"); }
    finally { setLoading(false); }
  }
  useEffect(() => { void refreshPackage(); }, []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!pkg || busy) return;
    const data = new FormData(event.currentTarget);
    const value = (key: string) => String(data.get(key) ?? "");
    const number = (key: string) => value(key) === "" ? null : Number(value(key));
    const diagnosisComplete = data.has("diagnoses_complete");
    const procedureComplete = data.has("procedures_complete");
    const input = submissionSchema.safeParse({ package: pkg, case: {
      principal_diagnosis: value("principal_diagnosis"),
      secondary_diagnoses: codes(value("secondary_diagnoses"), diagnosisComplete),
      diagnoses_complete: diagnosisComplete,
      principal_procedure: value("principal_procedure") || null,
      secondary_procedures: codes(value("secondary_procedures"), procedureComplete),
      procedures_complete: procedureComplete,
      age: number("age"), age_days: number("age_days"), birth_weight: number("birth_weight"), sex: value("sex"),
      diagnosis_code_system: pkg.dictionary_systems.diagnosis,
      diagnosis_code_system_version: pkg.dictionary_versions.diagnosis,
      procedure_code_system: pkg.dictionary_systems.procedure,
      procedure_code_system_version: pkg.dictionary_versions.procedure,
    }});
    setResult(null); setError(""); setTab("summary");
    if (!input.success) {
      setError("请检查编码和数值：编码不能含空格或空行；年龄、日龄、出生体重须为非负整数。"); return;
    }
    setBusy(true);
    try {
      setResult(resultSchema.parse(await jsonResponse(await fetch("/api/group", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(input.data),
      }))));
    } catch (cause) { setError(cause instanceof Error ? cause.message : "分组失败，请重试。"); }
    finally { setBusy(false); }
  }

  return <div className="shell">
    <aside className="sidebar">
      <a className="brand" href="/" aria-label="OpenCHS 首页"><span className="brand-mark">＋</span><span>OpenCHS<small>分组研究工作台</small></span></a>
      <div className="nav-heading">工作空间</div>
      <a className="nav-item active" href="#workspace"><span aria-hidden="true">▦</span> 病例分组 <span className="nav-dot" /></a>
      <div className="sidebar-note"><span className="eyebrow">OPEN CLINICAL GROUPING</span><p>从病例到规则，<br />让每一步分组可追溯。</p><span className="subtle">DRG / DIP · Research</span></div>
    </aside>
    <div className="main">
      <header className="topbar"><span>工作空间 <span className="slash">/</span> <strong>病例分组</strong></span><span className="research-badge"><i />研究环境</span></header>
      <main id="workspace">
        <div className="page-heading"><div><div className="eyebrow">CASE GROUPING</div><h1>病例分组</h1><p>输入病例信息，查看分组结果与规则执行路径。</p></div><div className="heading-label">单病例研究 <span>01</span></div></div>
        <div className="notice"><span aria-hidden="true">ⓘ</span><span>当前仅用于研究验证。入组结果不代表临床审核通过或生产发布授权。</span></div>
        <section className="package-strip" aria-label="当前规则包">
          <div><span className="field-caption">当前规则包</span><strong>{loading ? "正在连接…" : pkg ? `${pkg.system} · ${pkg.version}` : "服务未连接"}</strong></div>
          <div><span className="field-caption">规则修订</span><span>{pkg?.package_revision || "—"}</span></div>
          <div><span className="field-caption">执行模式</span><span>Research / 研究</span></div>
          <button className="button secondary" onClick={refreshPackage} disabled={loading || busy}>刷新规则包</button>
        </section>
        {packageError && <p className="error" role="alert">{packageError}</p>}
        <div className="workspace-grid">
          <section className="panel input-panel">
            <div className="panel-heading"><h2><span className="step">01</span> 病例信息</h2><span className="subtle">* 为必填</span></div>
            <form onSubmit={submit} onChange={() => { setResult(null); setError(""); }}>
              <fieldset disabled={busy}>
                <div className="section-title">基本信息<span>未知项可留空</span></div>
                <div className="form-grid">
                  <label>年龄（周岁）<input name="age" type="number" min="0" step="1" placeholder="未提供" /></label>
                  <label>性别<select name="sex" defaultValue="unknown"><option value="unknown">未知</option><option value="male">男</option><option value="female">女</option><option value="other">其他</option></select></label>
                  <label>年龄（日龄）<input name="age_days" type="number" min="0" step="1" placeholder="未提供" /></label>
                  <label>出生体重（克）<input name="birth_weight" type="number" min="0" step="1" placeholder="未提供" /></label>
                </div>
                <div className="section-title separated">诊断信息<span>保留主次顺序</span></div>
                <label>主要诊断编码 <em>*</em><input name="principal_diagnosis" required maxLength={128} placeholder="输入主要诊断编码" autoComplete="off" spellCheck={false} /></label>
                <label>其他诊断编码<textarea name="secondary_diagnoses" rows={3} placeholder="每行一个编码，也可用逗号分隔" spellCheck={false} /></label>
                <label className="checkbox"><input name="diagnoses_complete" type="checkbox" /><span>已确认诊断列表完整（空白表示无其他诊断）</span></label>
                <div className="section-title separated">手术与操作<span>按原始病例录入</span></div>
                <label>主要操作编码<input name="principal_procedure" maxLength={128} placeholder="未提供 / 无主要操作" autoComplete="off" spellCheck={false} /></label>
                <label>其他操作编码<textarea name="secondary_procedures" rows={3} placeholder="每行一个编码，也可用逗号分隔" spellCheck={false} /></label>
                <label className="checkbox"><input name="procedures_complete" type="checkbox" /><span>已确认操作列表完整（空白表示无操作记录）</span></label>
                <p className="help">未勾选完整性时，空列表按未知处理。编码不会自动替换或去重。</p>
                <div className="form-footer"><button type="reset" className="button secondary" onClick={() => { setResult(null); setError(""); }}>清空</button><button className="button primary" type="submit" disabled={!pkg || loading || busy}>{busy ? "正在执行分组…" : "开始研究分组 →"}</button></div>
              </fieldset>
            </form>
          </section>
          <div className="result-column">
            <section ref={resultPanel} className="panel results" aria-busy={busy}>
              <div className="panel-heading"><h2><span className="step">02</span> 分组结果</h2><span className="subtle">{pkg?.system || "DRG / DIP"}</span></div>
              <div className="tabs" role="tablist" aria-label="结果视图">{([['summary', '结果概览'], ['trace', '执行路径'], ['json', '原始结果']] as const).map(([key, label]) => <button key={key} role="tab" aria-selected={tab === key} aria-controls="result-content" id={`tab-${key}`} onClick={() => setTab(key)}>{label}{key === "trace" && result ? ` · ${result.trace.length}` : ""}</button>)}</div>
              {error && <div className="error result-error" role="alert">{error}</div>}
              <div id="result-content" role="tabpanel" aria-labelledby={`tab-${tab}`} aria-live="polite">
                {!result ? <div className="empty-state"><div className="empty-icon" aria-hidden="true">⌘</div><h3>{busy ? "正在执行规则" : "等待病例分组"}</h3><p>{busy ? "正在调用 OpenCHS 引擎，请稍候。" : "在左侧填写病例信息并开始分组，\n这里将展示结果与可追溯的执行依据。"}</p><span className="empty-tag">规则包绑定 · 真实引擎执行</span></div>
                : tab === "summary" ? <div className="summary">
                  <span className={`status status-${result.status}`}>{statusLabels[result.status]}</span>
                  <h3 className="group-code">{result.group || "暂无确定病组"}</h3>
                  <p className="help">本次为研究模式执行结果</p>
                  {result.hierarchy && <div className="hierarchy"><span>MDC <strong>{result.hierarchy.mdc || "—"}</strong></span><span>ADRG <strong>{result.hierarchy.adrg || "—"}</strong></span></div>}
                  <ResultList title="原因代码" values={result.reason_codes} />
                  <ResultList title="缺失信息" values={result.missing_paths} />
                  <ResultList title="候选分组" values={result.candidates} />
                  {result.trace_truncated && <p className="notice">执行路径已截断，决定事件可能不完整；请勿将当前路径视为完整证据。</p>}
                  <div className="result-binding"><span>规则修订：{result.package_revision}</span><code>SHA-256 {result.artifact_hash}</code></div>
                </div> : tab === "trace" ? <div className="trace-list">
                  {result.trace_truncated && <p className="notice">路径已截断，决定事件可能不完整。</p>}
                  {!result.trace.length && <p className="help">后端未返回执行路径事件。</p>}
                  {result.trace.map((event, index) => <details className="trace-event" key={`${event.sequence}-${index}`}>
                    <summary><span className={`outcome ${event.outcome}`}>{outcomeLabels[event.outcome]}</span><strong>{event.rule_id}</strong><span className="subtle">{event.phase}</span></summary>
                    <p>{event.reason}</p><p className="source">{event.source.workbook} · {event.source.sheet}!{event.source.cells.join(", ")}</p>
                    <code className="source-hash">SHA-256 {event.source.sha256}</code>
                    {event.evidence.map((item, i) => <p key={i} className="help"><code>{item.case_path}</code>：{item.reason}</p>)}
                  </details>)}
                </div> : <pre className="json-result">{JSON.stringify(result, null, 2)}</pre>}
              </div>
            </section>
            <section className="panel identity-panel"><h2>规则与字典绑定</h2><p className="help">请求使用当前服务加载的固定版本；服务切换规则包后请刷新。</p>
              <dl><dt>诊断字典</dt><dd>{pkg ? `${pkg.dictionary_systems.diagnosis} / ${pkg.dictionary_versions.diagnosis}` : "—"}</dd><dt>操作字典</dt><dd>{pkg ? `${pkg.dictionary_systems.procedure} / ${pkg.dictionary_versions.procedure}` : "—"}</dd><dt>包声明 / 生产准入</dt><dd>{pkg ? `${pkg.production_ready ? "生产就绪声明" : "未声明生产就绪"} / ${pkg.production_admitted ? "已准入" : "未准入"}` : "—"}</dd><dt>包 SHA-256</dt><dd><code>{pkg?.artifact_hash || "—"}</code></dd></dl>
            </section>
          </div>
        </div>
        <footer className="page-footer">OpenCHS <span>病例数据仅用于本次请求，页面不保存病例历史。</span></footer>
      </main>
    </div>
  </div>;
}

function ResultList({ title, values }: { title: string; values: string[] }) {
  if (!values.length) return null;
  return <div className="result-list"><h4>{title}</h4><ul>{values.map((value, index) => <li key={index}><code>{value}</code></li>)}</ul></div>;
}
