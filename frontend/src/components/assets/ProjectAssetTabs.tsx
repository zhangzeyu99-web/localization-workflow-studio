import React, { useEffect, useRef, useState } from 'react'
import { WIDE_TABLE_PAGE_SIZE } from '../../assetTableState'
import { ApiRequestError, api } from '../../apiClient'
import { errorText } from '../../appText'
import { ASSETS_CURATE, useAuth } from '../../auth'
import { artifactExists, artifactFileName, artifactPickerLabel, artifactRole } from '../../domain/artifacts'
import { languageSpec, supportedLanguages, type LanguageCode } from '../../languages'
import { useProjectAssetRows } from '../../hooks/useProjectAssetRows'
import { useProjectGlossaryCandidates } from '../../hooks/useProjectGlossaryCandidates'
import { GlossaryCandidateReview } from '../glossary/GlossaryCandidateReview'
import type { ConfirmDialogOptions } from '../modals/ConfirmModal'
import { ActionStatus, GlossaryPreview, LanguageSelector } from '../shared/WorkflowPrimitives'
import { ArchiveProvenanceBadge } from '../shared/StatusPrimitives'
import { ArchiveImportFlow } from './ArchiveImportFlow'
import { PendingGlossaryReview } from './PendingGlossaryReview'
import type { ArchiveImportReadbackOptions } from '../../domain/archiveImport'
import { languageFromValue, rowRecords } from '../../domain/projectAssets'
import type { Artifact, GlossaryPreviewRow, GlossaryTerm, Project, TranslationEntry, WideGlossaryRow, WideTranslationRow } from '../../types'

type GlossaryWideDraft = {
  term_key: string
  source: string
  category: string
  note: string
  targets: Record<LanguageCode, string>
}

type AssetSaveResult = 'saved' | 'conflict' | 'failed'
type GlossaryLatestRow = { row: WideGlossaryRow | null; revision: string }

function glossaryRowDraft(row: WideGlossaryRow): GlossaryWideDraft {
  return {
    term_key: row.term_key || '',
    source: row.source || '',
    category: row.category || '',
    note: row.note || '',
    targets: supportedLanguages.reduce((targets, language) => {
      targets[language.code] = row.translations[language.code]?.target || ''
      return targets
    }, {} as Record<LanguageCode, string>),
  }
}

type TranslationWideDraft = {
  entry_key: string
  source: string
  note: string
  targets: Record<LanguageCode, string>
}

type TranslationLatestRow = { row: WideTranslationRow | null; revision: string }

function translationRowDraft(row: WideTranslationRow): TranslationWideDraft {
  return {
    entry_key: row.entry_key || '',
    source: row.source || '',
    note: row.note || '',
    targets: supportedLanguages.reduce((targets, language) => {
      targets[language.code] = row.translations[language.code]?.target || ''
      return targets
    }, {} as Record<LanguageCode, string>),
  }
}

function isArchiveRevisionConflict(error: unknown): boolean {
  return error instanceof ApiRequestError
    && error.status === 409
    && Boolean(error.detail && typeof error.detail === 'object' && (error.detail as { code?: unknown }).code === 'archive_revision_conflict')
}

export function WideTableSearchBar({
  testId,
  value,
  onChange,
  totalRows,
  filteredRows,
  placeholder
}: {
  testId: string
  value: string
  onChange: (value: string) => void
  totalRows: number
  filteredRows: number
  placeholder: string
}) {
  return (
    <div className="wide-table-search">
      <input
        data-testid={testId}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
      />
      <span>{value.trim() ? `匹配 ${filteredRows} / ${totalRows}` : `共 ${totalRows} 行`}</span>
    </div>
  )
}

export function WideTableLanguageControls({
  testIdPrefix,
  availableLanguages,
  selectedLanguages,
  onToggle
}: {
  testIdPrefix: string
  availableLanguages: LanguageCode[]
  selectedLanguages: LanguageCode[]
  onToggle: (language: LanguageCode) => void
}) {
  if (!availableLanguages.length) return null
  const selected = new Set(selectedLanguages)
  return (
    <div className="wide-table-language-controls">
      <span>EN 始终显示；其他语言：</span>
      {availableLanguages.map((code) => {
        const lang = languageSpec(code)
        return (
          <button
            key={code}
            type="button"
            data-testid={`${testIdPrefix}-display-lang-${code}`}
            className={`lang-chip ${selected.has(code) ? 'selected' : ''}`}
            aria-pressed={selected.has(code)}
            onClick={() => onToggle(code)}
          >
            {lang.short} {lang.label.replace(`${lang.short} `, '')}
          </button>
        )
      })}
    </div>
  )
}

export function WideTablePager({
  testIdPrefix,
  page,
  totalRows,
  onPageChange,
  pageSize = WIDE_TABLE_PAGE_SIZE
}: {
  testIdPrefix: string
  page: number
  totalRows: number
  onPageChange: (page: number) => void
  pageSize?: number
}) {
  const totalPages = Math.max(1, Math.ceil(totalRows / pageSize))
  const currentPage = Math.min(page, totalPages)
  if (totalRows <= pageSize) {
    return <div className="wide-table-pager muted-left">第 1 页 / 共 1 页</div>
  }
  return (
    <div className="wide-table-pager">
      <span>{totalRows} 行 · 第 {currentPage} / {totalPages} 页</span>
      <div className="row-actions compact-actions">
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          data-testid={`${testIdPrefix}-page-prev`}
          disabled={currentPage <= 1}
          onClick={() => onPageChange(Math.max(1, currentPage - 1))}
        >
          上一页
        </button>
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          data-testid={`${testIdPrefix}-page-next`}
          disabled={currentPage >= totalPages}
          onClick={() => onPageChange(Math.min(totalPages, currentPage + 1))}
        >
          下一页
        </button>
      </div>
    </div>
  )
}

function GlossaryTabImpl({
  project,
  termArtifact,
  glossaryPreview,
  busy,
  status,
  onGlossaryImport,
  onAddTerm,
  onUpdateTerm,
  onDeleteTerm,
  selectedLanguage,
  setSelectedLanguage,
  confirm
}: {
  project: Project
  termArtifact: Artifact | null
  setTermArtifact: (artifact: Artifact | null) => void
  glossaryPreview: GlossaryPreviewRow[]
  busy: boolean
  status: string
  onUploadTerm: (file: File) => void
  onGlossaryPreview: () => void
  onGlossaryImport: (options?: ArchiveImportReadbackOptions) => void | Promise<boolean>
  onAddTerm: (form: FormData) => Promise<boolean>
  onUpdateTerm: (term: GlossaryTerm, updates: Partial<GlossaryTerm>) => Promise<void>
  onDeleteTerm: (term: GlossaryTerm) => Promise<boolean>
  selectedLanguage: LanguageCode
  setSelectedLanguage: (language: LanguageCode) => void
  confirm: (message: string, options?: ConfirmDialogOptions) => Promise<boolean>
}) {
  const { can } = useAuth()
  const canCurate = can(ASSETS_CURATE)
  const [toolsOpen, setToolsOpen] = useState(false)
  const [exportOpen, setExportOpen] = useState(false)
  const [confirmedImportOpen, setConfirmedImportOpen] = useState(false)
  const confirmedImportTriggerRef = useRef<HTMLButtonElement | null>(null)
  const [reviewFilter, setReviewFilter] = useState<'confirmed' | 'pending'>('confirmed')
  const [pendingCount, setPendingCount] = useState<number | null>(null)
  const [pendingRevision, setPendingRevision] = useState(0)
  const [pendingEditing, setPendingEditing] = useState(false)
  const [searchQuery, setSearchQuery] = useState('')
  const [displayLanguages, setDisplayLanguages] = useState<LanguageCode[]>([])
  const [page, setPage] = useState(1)
  const [unfilteredTotal, setUnfilteredTotal] = useState(0)
  const [mutationStatus, setMutationStatus] = useState('')
  const [mutationError, setMutationError] = useState('')
  const [manualAddPending, setManualAddPending] = useState(false)
  const [manualAddError, setManualAddError] = useState('')
  const manualAddRequestRef = useRef<object | null>(null)
  const lang = languageSpec(selectedLanguage)
  const requestedLanguages = supportedLanguages
    .map((language) => language.code)
    .filter((code) => code === 'en' || code === selectedLanguage || displayLanguages.includes(code))
  const assetRows = useProjectAssetRows(
    project.id,
    'glossary',
    reviewFilter === 'confirmed',
    page,
    WIDE_TABLE_PAGE_SIZE,
    searchQuery,
    requestedLanguages,
  )
  const rows = assetRows.rows as WideGlossaryRow[]
  const availableDisplayLanguages = assetRows.recordLanguages.filter((code) => code !== 'en')
  const visibleLanguages = supportedLanguages
    .map((language) => language.code)
    .filter((code) => code === 'en' || (availableDisplayLanguages.includes(code) && displayLanguages.includes(code)))
  const colSpan = 5 + visibleLanguages.length

  useEffect(() => {
    if (reviewFilter === 'confirmed' && !searchQuery.trim() && !assetRows.loading) setUnfilteredTotal(assetRows.totalRows)
  }, [assetRows.loading, assetRows.totalRows, searchQuery, reviewFilter])

  useEffect(() => {
    const controller = new AbortController()
    void api<{ project_id: string; total_rows: number }>(`/api/projects/${project.id}/glossary/pending?page_size=1`, { signal: controller.signal })
      .then((result) => { if (!controller.signal.aborted && result.project_id === project.id) setPendingCount(result.total_rows) })
      .catch(() => { if (!controller.signal.aborted) setPendingCount(null) })
    return () => controller.abort()
  }, [project.id, pendingRevision])

  useEffect(() => {
    setToolsOpen(false)
    setExportOpen(false)
    setConfirmedImportOpen(false)
    setSearchQuery('')
    setDisplayLanguages([])
    setPage(1)
    setUnfilteredTotal(0)
    setMutationStatus('')
    setMutationError('')
    setManualAddPending(false)
    setManualAddError('')
    manualAddRequestRef.current = null
    setReviewFilter('confirmed')
    setPendingCount(null)
    setPendingEditing(false)
  }, [project.id])

  function refreshAssets() {
    setMutationStatus('')
    setPage(1)
    assetRows.refresh()
    setPendingRevision((value) => value + 1)
  }

  async function addManualTerm(form: HTMLFormElement) {
    if (manualAddRequestRef.current) return
    const request = {}
    const data = new FormData(form)
    manualAddRequestRef.current = request
    setManualAddPending(true)
    setManualAddError('')
    try {
      const saved = await onAddTerm(data)
      if (manualAddRequestRef.current !== request || !form.isConnected) return
      if (!saved) {
        setManualAddError('词条新增失败，输入已保留，可修改后重试。')
        return
      }
      form.reset()
      refreshAssets()
    } catch (error) {
      if (manualAddRequestRef.current === request && form.isConnected) setManualAddError(`词条新增失败：${errorText(error)} 输入已保留。`)
    } finally {
      if (manualAddRequestRef.current === request) {
        manualAddRequestRef.current = null
        setManualAddPending(false)
      }
    }
  }

  function openConfirmedImport(event: React.MouseEvent<HTMLButtonElement>) {
    confirmedImportTriggerRef.current = event.currentTarget
    setConfirmedImportOpen(true)
  }

  function closeConfirmedImport() {
    setConfirmedImportOpen(false)
    requestAnimationFrame(() => confirmedImportTriggerRef.current?.focus())
  }

  function toggleDisplayLanguage(code: LanguageCode) {
    setPage(1)
    setDisplayLanguages((value) => value.includes(code) ? value.filter((item) => item !== code) : [...value, code])
  }

  async function deleteAllLanguages(row: WideGlossaryRow): Promise<boolean> {
    setMutationError('')
    const query = new URLSearchParams({ source_key: row.source_key })
    try {
      const summary = await api<{ count: number; languages: LanguageCode[]; revision: string }>(
        `/api/projects/${project.id}/glossary/by-source-key?${query.toString()}`,
        undefined,
        '读取术语语言范围',
      )
      if (!summary.count) {
        refreshAssets()
        return false
      }
      const labels = summary.languages.map((language) => languageSpec(language).short)
      const approved = await confirm(
        `将删除当前术语的 ${labels.join('、')}，共 ${summary.count} 条语言记录。此操作不可撤销。`,
        { title: '删除全部语言', confirmLabel: '删除全部', cancelLabel: '取消', tone: 'warn' },
      )
      if (!approved) return false
      query.set('expected_revision', summary.revision)
      const result = await api<{ deleted_count: number }>(
        `/api/projects/${project.id}/glossary/by-source-key?${query.toString()}`,
        { method: 'DELETE' },
        '删除术语全部语言',
      )
      refreshAssets()
      return result.deleted_count > 0
    } catch (error) {
      if (isArchiveRevisionConflict(error)) {
        refreshAssets()
        setMutationError('归档内容已变化，已刷新列表；请重新确认删除范围。')
      } else {
        setMutationError(`删除全部语言失败：${errorText(error)}`)
      }
      return false
    }
  }

  async function loadLatestGlossaryRow(row: WideGlossaryRow): Promise<GlossaryLatestRow> {
    const query = new URLSearchParams({ q: row.source, page_size: '200', languages: supportedLanguages.map((language) => language.code).join(',') })
    let latestRevision = ''
    for (let currentPage = 1, totalPages = 1; currentPage <= totalPages; currentPage += 1) {
      query.set('page', String(currentPage))
      const latest = await api<{ rows: WideGlossaryRow[]; revision: string; total_pages: number }>(
        `/api/projects/${project.id}/glossary/wide?${query.toString()}`,
        undefined,
        '读取术语最新内容',
      )
      const latestRow = latest.rows.find((item) => item.source_key === row.source_key)
      if (latestRow) return { row: latestRow, revision: latest.revision }
      latestRevision = latest.revision
      totalPages = latest.total_pages
    }
    return { row: null, revision: latestRevision }
  }

  async function saveWideRow(row: WideGlossaryRow, draft: GlossaryWideDraft, targetLanguages: LanguageCode[], expectedRevision: string): Promise<AssetSaveResult> {
    setMutationStatus('')
    setMutationError('')
    const targets = targetLanguages.reduce<Record<string, string>>((result, language) => {
      if (row.translations[language]?.record) result[language] = draft.targets[language] || ''
      return result
    }, {})
    try {
      await api(
        `/api/projects/${project.id}/glossary/by-source-key?${new URLSearchParams({ source_key: row.source_key }).toString()}`,
        {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            expected_revision: expectedRevision,
            shared: { term_key: draft.term_key, source: draft.source, category: draft.category, note: draft.note },
            targets,
          }),
        },
        '保存术语多语言行',
      )
      refreshAssets()
      setMutationStatus('词条已保存')
      return 'saved'
    } catch (error) {
      if (isArchiveRevisionConflict(error)) {
        return 'conflict'
      } else {
        setMutationError(`保存术语失败：${errorText(error)}`)
      }
      return 'failed'
    }
  }

  return (
    <>
      <div className="card">
        <div className="card-title">
          <div className="left">项目术语表（已确认 {reviewFilter === 'confirmed' && searchQuery.trim() ? assetRows.totalRows : unfilteredTotal} 条术语）</div>
          <div className="row-actions compact-actions glossary-primary-actions">
            {canCurate ? <button type="button" className="btn btn-primary btn-sm" disabled={busy || pendingEditing} onClick={openConfirmedImport}>导入术语表</button> : null}
            <a className="btn btn-ghost btn-sm" href={`/api/projects/${project.id}/glossary/export?format=xlsx`} title="导出当前项目全部已确认术语">导出 XLSX</a>
            <button type="button" className="btn btn-ghost btn-sm" aria-expanded={exportOpen} onClick={() => setExportOpen((value) => !value)}>{exportOpen ? '收起其他格式' : '其他格式'}</button>
          </div>
        </div>
        {exportOpen ? <div className="row-actions glossary-export-options">
          <span className="muted-inline">导出全部已确认术语：</span>
          <a className="btn btn-ghost btn-sm" href={`/api/projects/${project.id}/glossary/export?format=csv`}>CSV</a>
          <a className="btn btn-ghost btn-sm" href={`/api/projects/${project.id}/glossary/export?format=json`}>JSON</a>
        </div> : null}
        <div className="row-actions" role="group" aria-label="术语复核筛选">
          <button type="button" className={reviewFilter === 'confirmed' ? 'btn btn-primary btn-sm' : 'btn btn-ghost btn-sm'} disabled={pendingEditing} aria-pressed={reviewFilter === 'confirmed'} onClick={() => setReviewFilter('confirmed')}>已确认</button>
          <button type="button" className={reviewFilter === 'pending' ? 'btn btn-primary btn-sm' : 'btn btn-ghost btn-sm'} aria-pressed={reviewFilter === 'pending'} onClick={() => setReviewFilter('pending')}>待复核{pendingCount === null ? '' : `（${pendingCount}）`}</button>
        </div>
        {reviewFilter === 'confirmed' ? <WideTableSearchBar
          testId="glossary-search"
          value={searchQuery}
          onChange={(value) => { setSearchQuery(value); setPage(1) }}
          totalRows={unfilteredTotal}
          filteredRows={assetRows.totalRows}
          placeholder="搜索编号、中文、译文、分类或备注"
        /> : null}
        <ActionStatus status={mutationStatus || status} busy={busy} />
        {reviewFilter === 'pending' ? <PendingGlossaryReview key={project.id} projectId={project.id} canCurate={canCurate} refreshVersion={pendingRevision} onEditingChange={setPendingEditing} onConfirmed={refreshAssets} /> : <>
        {assetRows.loading ? <div className="muted-left" role="status">正在读取项目术语…</div> : null}
        {assetRows.error ? <div className="info-line warn" role="alert">术语读取失败：{assetRows.error}</div> : null}
        {mutationError ? <div className="info-line warn" role="alert">{mutationError}</div> : null}
        {canCurate ? (
          <details className="manual-maintenance" data-testid="manual-glossary-tools">
            <summary>手动新增 / 多语言维护</summary>
            <form key={project.id} className="manual-add-form" aria-busy={manualAddPending} onSubmit={(event) => {
              event.preventDefault()
              void addManualTerm(event.currentTarget)
            }}>
              <fieldset className="manual-add-fields" disabled={manualAddPending}>
                <div className="glossary-form">
                  <input name="term_key" placeholder="编号（可选）" />
                  <input name="source" placeholder="中文术语" required />
                  <input name="target" placeholder={lang.targetHeader} />
                  <input name="category" placeholder="分类" />
                  <input name="note" placeholder="备注" />
                  <input name="language" type="hidden" value={selectedLanguage} />
                  <button className="btn btn-primary btn-sm">{manualAddPending ? '正在新增…' : `+ 新增 ${lang.short}`}</button>
                </div>
                <div className="language-inline-select">
                  <span>新增 / 生成语言：</span>
                  <LanguageSelector selectedLanguage={selectedLanguage} setSelectedLanguage={setSelectedLanguage} />
                </div>
              </fieldset>
              {manualAddError ? <div className="info-line warn" role="alert">{status.startsWith('词条新增失败：') ? `${status} 输入已保留。` : manualAddError}</div> : null}
            </form>
          </details>
        ) : null}
        <WideTableLanguageControls
          testIdPrefix="glossary"
          availableLanguages={availableDisplayLanguages}
          selectedLanguages={displayLanguages}
          onToggle={toggleDisplayLanguage}
        />
        <div className="table-scroll asset-table-scroll">
          <table className="glossary-table glossary-wide-table">
            <thead>
              <tr>
                <th>编号</th>
                <th>中文</th>
                {visibleLanguages.map((code) => {
                  const spec = languageSpec(code)
                  return (
                    <React.Fragment key={code}>
                      <th>{spec.targetHeader}</th>
                    </React.Fragment>
                  )
                })}
                <th>分类</th>
                <th>备注</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <WideGlossaryTermRow
                  key={row.source_key}
                  row={row}
                  revision={assetRows.revision}
                  visibleLanguages={visibleLanguages}
                  canCurate={canCurate}
                  selectedLanguage={selectedLanguage}
                  onSave={saveWideRow}
                  onLoadLatest={loadLatestGlossaryRow}
                  onDeleteTerm={onDeleteTerm}
                  onDeleteAll={deleteAllLanguages}
                  onChanged={refreshAssets}
                />
              ))}
              {!assetRows.loading && !assetRows.totalRows && !searchQuery.trim() ? <tr><td colSpan={colSpan} className="muted">暂无术语。可上传已有术语表、从语言表生成，或手工新增。</td></tr> : null}
              {!assetRows.loading && !rows.length && searchQuery.trim() ? <tr><td colSpan={colSpan} className="muted">暂无匹配结果</td></tr> : null}
            </tbody>
          </table>
        </div>
        <WideTablePager testIdPrefix="glossary" page={page} totalRows={assetRows.totalRows} onPageChange={setPage} />
        {canCurate ? <details className="manual-maintenance glossary-candidate-tools" open={toolsOpen} onToggle={(event) => setToolsOpen(event.currentTarget.open)}>
          <summary>从完整语言表提取术语候选</summary>
          {toolsOpen ? <>
            <GlossaryToolsPanel
              project={project}
              canCurate={canCurate}
              onGlossaryImport={onGlossaryImport}
              selectedLanguage={selectedLanguage}
              onAssetChanged={refreshAssets}
            />
            {glossaryPreview.length ? <GlossaryPreview rows={glossaryPreview} selectedLanguage={selectedLanguage} /> : null}
          </> : null}
        </details> : null}
        </>}
      </div>
      {confirmedImportOpen && canCurate ? <ArchiveImportFlow
        project={project}
        kind="glossary"
        defaultLanguage={selectedLanguage}
        initialArtifact={termArtifact}
        onReadback={async (readbackProject) => { await onGlossaryImport({ readbackOnly: true, readbackProject }); refreshAssets() }}
        onClose={closeConfirmedImport}
        onReviewPending={() => { setConfirmedImportOpen(false); setReviewFilter('pending'); setPendingRevision((value) => value + 1) }}
      /> : null}
    </>
  )
}

export const GlossaryTab = React.memo(GlossaryTabImpl)

export function GlossaryToolsPanel({
  project,
  canCurate = true,
  onGlossaryImport,
  selectedLanguage,
  onAssetChanged,
}: {
  project: Project
  canCurate?: boolean
  onGlossaryImport: (options?: ArchiveImportReadbackOptions) => void | Promise<boolean>
  selectedLanguage: LanguageCode
  onAssetChanged: () => void
}) {
  const [candidateLanguage, setCandidateLanguage] = useState<LanguageCode>(selectedLanguage)
  const candidateFlow = useProjectGlossaryCandidates({
    project,
    language: candidateLanguage,
    onReadback: async () => { await onGlossaryImport({ readbackOnly: true }); onAssetChanged() },
  })
  const storedCandidateSources = (project.artifacts || [])
    .filter(artifactExists)
    .filter((artifact) => artifactRole(artifact) === 'language_source')
    .filter((artifact) => /\.xlsx$/i.test(artifactFileName(artifact)))
  const candidateSources = candidateFlow.artifact && !storedCandidateSources.some((artifact) => artifact.id === candidateFlow.artifact?.id)
    ? [candidateFlow.artifact, ...storedCandidateSources]
    : storedCandidateSources

  return (
    <div className="glossary-tools-panel">
      {canCurate ? <div className="action-card archive-tool-block">
        <div className="archive-tool-block-head">
          <div>
            <strong>扫描术语候选</strong>
            <span>完整语言表先生成候选，再逐条人工确认；不会直接写入项目术语库。</span>
          </div>
        </div>
        <div className="inline-form">
          <label>
            <span>选择完整语言表</span>
            <select
              aria-label="选择完整语言表"
              value={candidateFlow.artifact?.id || ''}
              disabled={candidateFlow.busy}
              onChange={(event) => candidateFlow.selectArtifact(candidateSources.find((artifact) => artifact.id === event.target.value) || null)}
            >
              <option value="">请选择项目内 XLSX</option>
              {candidateSources.map((artifact) => <option key={artifact.id} value={artifact.id}>{artifactPickerLabel(artifact)}</option>)}
            </select>
          </label>
          <label className={`btn btn-ghost ${candidateFlow.busy ? 'disabled' : ''}`}>
            <span>上传完整语言表</span>
            <input
              aria-label="上传完整语言表"
              type="file"
              accept=".xlsx"
              disabled={candidateFlow.busy}
              hidden
              onChange={(event) => {
                const file = event.target.files?.[0]
                if (file) void candidateFlow.uploadFile(file)
                event.currentTarget.value = ''
              }}
            />
          </label>
        </div>
        {candidateFlow.artifact ? <div className="asset-meta">已选择：<span>{artifactFileName(candidateFlow.artifact)}</span></div> : null}
        <div className="language-inline-select">
          <span>候选目标语言：</span>
          <LanguageSelector selectedLanguage={candidateLanguage} setSelectedLanguage={setCandidateLanguage} />
        </div>
        <div className="row-actions">
          <button type="button" className="btn btn-primary" disabled={!candidateFlow.artifact || candidateFlow.busy} onClick={() => void candidateFlow.scan()}>扫描候选</button>
        </div>
        {!candidateFlow.batch ? (
          <div role="status" aria-label="候选扫描状态" aria-live="polite" className="archive-import-live">{candidateFlow.status}</div>
        ) : null}
        {candidateFlow.batch ? (
          <GlossaryCandidateReview
            batch={candidateFlow.batch}
            candidates={candidateFlow.candidates}
            language={candidateLanguage}
            busy={candidateFlow.busy}
            status={candidateFlow.status}
            canCurate={canCurate}
            onUpdateCandidate={candidateFlow.updateCandidate}
            onResolveCandidates={candidateFlow.resolveCandidates}
            onTranslateMissingCandidates={candidateFlow.translateMissing}
          />
        ) : null}
      </div> : null}
    </div>
  )
}

function WideGlossaryTermRowImpl({
  row,
  revision,
  visibleLanguages,
  canCurate = true,
  selectedLanguage,
  onSave,
  onLoadLatest,
  onDeleteTerm,
  onDeleteAll,
  onChanged,
}: {
  row: WideGlossaryRow
  revision: string
  visibleLanguages: LanguageCode[]
  canCurate?: boolean
  selectedLanguage: LanguageCode
  onSave: (row: WideGlossaryRow, draft: GlossaryWideDraft, targetLanguages: LanguageCode[], expectedRevision: string) => Promise<AssetSaveResult>
  onLoadLatest: (row: WideGlossaryRow) => Promise<GlossaryLatestRow>
  onDeleteTerm: (term: GlossaryTerm) => Promise<boolean>
  onDeleteAll: (row: WideGlossaryRow) => Promise<boolean>
  onChanged: () => void
}) {
  const [editing, setEditing] = useState(false)
  const [actionBusy, setActionBusy] = useState(false)
  const [draft, setDraft] = useState(() => glossaryRowDraft(row))
  const loadedLanguages = useRef(new Set(Object.keys(row.translations)))
  const [editRevision, setEditRevision] = useState(revision)
  const [conflict, setConflict] = useState(false)
  const [latest, setLatest] = useState<GlossaryLatestRow | null>(null)
  const [latestError, setLatestError] = useState('')
  const pending = useRef(false)

  useEffect(() => {
    if (!editing) {
      setDraft(glossaryRowDraft(row))
      loadedLanguages.current = new Set(Object.keys(row.translations))
      return
    }
    // Loading another visible language must not turn its saved value into an empty edit.
    const addedLanguages = supportedLanguages.filter(({ code }) => row.translations[code] && !loadedLanguages.current.has(code))
    if (addedLanguages.length) {
      setDraft((value) => ({
        ...value,
        targets: addedLanguages.reduce((targets, { code }) => ({ ...targets, [code]: row.translations[code]!.target }), value.targets),
      }))
      addedLanguages.forEach(({ code }) => loadedLanguages.current.add(code))
    }
  }, [editing, row.source_key, row.term_key, row.source, row.category, row.note, JSON.stringify(row.translations)])

  function beginEditing() {
    setDraft(glossaryRowDraft(row))
    loadedLanguages.current = new Set(Object.keys(row.translations))
    setEditRevision(revision)
    setConflict(false)
    setLatest(null)
    setLatestError('')
    setEditing(true)
  }

  function cancelEditing() {
    setDraft(glossaryRowDraft(row))
    setConflict(false)
    setLatest(null)
    setLatestError('')
    setEditing(false)
  }

  async function readLatest() {
    setLatest(null)
    setLatestError('')
    try {
      setLatest(await onLoadLatest(row))
    } catch (error) {
      setLatestError(`最新内容读取失败：${errorText(error)}。你的草稿仍保留。`)
    }
  }

  async function save(useDraft = false) {
    if (pending.current || (conflict && (!useDraft || !latest?.row))) return
    pending.current = true
    setActionBusy(true)
    try {
      const result = await onSave(row, draft, visibleLanguages, useDraft ? latest!.revision : editRevision)
      if (result === 'saved') {
        setConflict(false)
        setEditing(false)
      } else if (result === 'conflict') {
        setConflict(true)
        await readLatest()
      }
    } finally {
      pending.current = false
      setActionBusy(false)
    }
  }

  function adoptLatest() {
    if (!latest?.row || actionBusy) return
    setDraft(glossaryRowDraft(latest.row))
    loadedLanguages.current = new Set(Object.keys(latest.row.translations))
    setEditRevision(latest.revision)
    setConflict(false)
    setLatest(null)
  }

  async function retryReadLatest() {
    if (pending.current) return
    pending.current = true
    setActionBusy(true)
    try {
      await readLatest()
    } finally {
      pending.current = false
      setActionBusy(false)
    }
  }

  async function removeCurrentLanguage() {
    const currentRecord = row.translations[selectedLanguage]?.record
    if (!currentRecord) return
    setActionBusy(true)
    try {
      if (await onDeleteTerm(currentRecord)) onChanged()
    } finally {
      setActionBusy(false)
    }
  }

  async function removeAllLanguages() {
    setActionBusy(true)
    try {
      await onDeleteAll(row)
    } finally {
      setActionBusy(false)
    }
  }

  function sharedCell(key: 'term_key' | 'source' | 'category' | 'note') {
    if (!editing) return <span className="readonly-cell">{row[key] || '-'}</span>
    return <input className="cell-input" value={draft[key]} disabled={actionBusy} onChange={(event) => setDraft((value) => ({ ...value, [key]: event.target.value }))} />
  }

  function targetCell(code: LanguageCode) {
    if (!editing) return <span className="readonly-cell">{row.translations[code]?.target || '-'}</span>
    if (!row.translations[code]?.record) {
      return <input className="cell-input" value="" disabled aria-label={`${languageSpec(code).short} 无归档记录`} title="无该语言记录，请先手动新增" placeholder="无该语言记录" />
    }
    return <input className="cell-input" value={draft.targets[code] || ''} disabled={actionBusy} onChange={(event) => setDraft((value) => ({ ...value, targets: { ...value.targets, [code]: event.target.value } }))} />
  }

  const latestDraft = latest?.row ? glossaryRowDraft(latest.row) : null
  const differences = latestDraft ? [
    ...(['term_key', 'source', 'category', 'note'] as const).map((key) => ({
      label: { term_key: '编号', source: '中文', category: '分类', note: '备注' }[key],
      remote: latestDraft[key],
      local: draft[key],
    })),
    ...visibleLanguages.map((language) => ({ label: languageSpec(language).short, remote: latestDraft.targets[language], local: draft.targets[language] })),
  ].filter((item) => item.remote !== item.local) : []

  return (
    <>
    <tr className={row.conflicts.length ? 'has-conflict' : ''}>
      <td>{sharedCell('term_key')}{row.conflicts.length ? <span className="conflict-badge" title={row.conflicts.map((item) => `${item.field}: ${item.values.join(' / ')}`).join('\n')}>字段冲突</span> : null}</td>
      <td>{sharedCell('source')}</td>
      {visibleLanguages.map((code) => (
        <React.Fragment key={code}>
          <td>{targetCell(code)}</td>
        </React.Fragment>
      ))}
      <td>{sharedCell('category')}</td>
        <td>{sharedCell('note')}</td>
        <td>
          <div className="table-actions">
            {canCurate ? (
              <>
                {editing ? (
                  <>
                    <button type="button" className="btn btn-primary btn-sm" disabled={actionBusy || conflict} onClick={() => void save()}>保存</button>
                    {!conflict ? <button type="button" className="btn btn-sm" disabled={actionBusy} onClick={cancelEditing}>取消</button> : null}
                  </>
                ) : (
                  <button type="button" className="btn btn-sm" disabled={actionBusy} onClick={beginEditing}>编辑</button>
                )}
                <button
                  type="button"
                  className="btn btn-sm"
                  aria-label={`删除当前语言（${languageSpec(selectedLanguage).short}）`}
                  disabled={actionBusy || conflict || !row.translations[selectedLanguage]?.record}
                  onClick={() => void removeCurrentLanguage()}
                >
                  删 {languageSpec(selectedLanguage).short}
                </button>
                <button
                  type="button"
                  className="btn btn-sm btn-danger"
                  aria-label="删除全部语言"
                  disabled={actionBusy || conflict}
                  onClick={() => void removeAllLanguages()}
                >
                  删全部
                </button>
              </>
            ) : null}
          </div>
        </td>
    </tr>
    {conflict ? <tr data-testid="glossary-edit-conflict">
      <td colSpan={5 + visibleLanguages.length}>
        <div className="warn-line" role="alert">术语库已有更新，你的草稿已保留。请核对最新内容后选择处理方式。</div>
        {actionBusy ? <div className="muted-left" role="status">正在读取最新内容…</div> : null}
        {latestError ? <div className="info-line warn" role="alert">{latestError}</div> : null}
        {latest && !latest.row ? <div className="info-line warn">原词条已删除或中文已变更，无法直接重新保存。请保留所需草稿，再返回列表定位词条。</div> : null}
        {latestDraft ? <>
          {differences.length ? <table aria-label="术语冲突对照">
            <thead><tr><th>字段</th><th>服务器最新</th><th>我的草稿</th></tr></thead>
            <tbody>{differences.map((item) => <tr key={item.label}><td>{item.label}</td><td>{item.remote || '（空）'}</td><td>{item.local || '（空）'}</td></tr>)}</tbody>
          </table> : <div className="muted-left">当前词条内容与你的草稿一致；本次更新来自术语库的其他记录。</div>}
        </> : null}
        <div className="row-actions wrap">
          {latest?.row ? <>
            <button type="button" className="btn btn-ghost btn-sm" disabled={actionBusy} onClick={adoptLatest}>采用最新内容</button>
            <button type="button" className="btn btn-primary btn-sm" disabled={actionBusy} onClick={() => void save(true)}>用我的草稿重新保存</button>
          </> : <button type="button" className="btn btn-ghost btn-sm" disabled={actionBusy} onClick={() => void retryReadLatest()}>重试读取最新内容</button>}
          <button type="button" className="btn btn-ghost btn-sm" disabled={actionBusy} onClick={() => { setConflict(false); setEditing(false); onChanged() }}>放弃草稿并刷新列表</button>
        </div>
      </td>
    </tr> : null}
    </>
  )
}

export const WideGlossaryTermRow = React.memo(WideGlossaryTermRowImpl)

function TranslationArchiveTabImpl({
  project,
  archiveArtifact,
  busy,
  status,
  onUploadArchive,
  onImportArchive,
  onAddTranslation,
  onUpdateTranslation,
  onDeleteTranslation,
  selectedLanguage,
  setSelectedLanguage,
  onGoQA,
  confirm
}: {
  project: Project
  archiveArtifact: Artifact | null
  setArchiveArtifact: (artifact: Artifact | null) => void
  busy: boolean
  status: string
  onUploadArchive: (file: File) => Promise<Artifact | null>
  onImportArchive: (artifact?: Artifact | null, options?: ArchiveImportReadbackOptions) => Promise<boolean>
  onAddTranslation: (form: FormData) => Promise<boolean>
  onUpdateTranslation: (entry: TranslationEntry, updates: Partial<TranslationEntry>) => Promise<void>
  onDeleteTranslation: (entry: TranslationEntry) => Promise<boolean>
  selectedLanguage: LanguageCode
  setSelectedLanguage: (language: LanguageCode) => void
  onGoQA?: () => void
  confirm: (message: string, options?: ConfirmDialogOptions) => Promise<boolean>
}) {
  const { can } = useAuth()
  const canCurate = can(ASSETS_CURATE)
  const [importOpen, setImportOpen] = useState(false)
  const importTriggerRef = useRef<HTMLButtonElement | null>(null)
  const [exportOpen, setExportOpen] = useState(false)
  const [exportLanguage, setExportLanguage] = useState<LanguageCode | 'all'>('all')
  const [searchQuery, setSearchQuery] = useState('')
  const [displayLanguages, setDisplayLanguages] = useState<LanguageCode[]>([])
  const [page, setPage] = useState(1)
  const [unfilteredTotal, setUnfilteredTotal] = useState(0)
  const [mutationError, setMutationError] = useState('')
  const [manualAddPending, setManualAddPending] = useState(false)
  const [manualAddError, setManualAddError] = useState('')
  const manualAddRequestRef = useRef<object | null>(null)
  const requestedLanguages = supportedLanguages
    .map((language) => language.code)
    .filter((code) => code === 'en' || code === selectedLanguage || displayLanguages.includes(code))
  const assetRows = useProjectAssetRows(
    project.id,
    'translations',
    true,
    page,
    WIDE_TABLE_PAGE_SIZE,
    searchQuery,
    requestedLanguages,
  )
  const rows = assetRows.rows as WideTranslationRow[]
  const availableDisplayLanguages = assetRows.recordLanguages.filter((code) => code !== 'en')
  const visibleLanguages = supportedLanguages
    .map((language) => language.code)
    .filter((code) => code === 'en' || (availableDisplayLanguages.includes(code) && displayLanguages.includes(code)))
  const lang = languageSpec(selectedLanguage)
  const colSpan = 5 + visibleLanguages.length

  useEffect(() => {
    if (!searchQuery.trim() && !assetRows.loading) setUnfilteredTotal(assetRows.totalRows)
  }, [assetRows.loading, assetRows.totalRows, searchQuery])

  useEffect(() => {
    setSearchQuery('')
    setDisplayLanguages([])
    setPage(1)
    setUnfilteredTotal(0)
    setMutationError('')
    setManualAddPending(false)
    setManualAddError('')
    manualAddRequestRef.current = null
  }, [project.id])

  function refreshAssets() {
    setPage(1)
    assetRows.refresh()
  }

  async function addManualTranslation(form: HTMLFormElement) {
    if (manualAddRequestRef.current) return
    const request = {}
    const data = new FormData(form)
    manualAddRequestRef.current = request
    setManualAddPending(true)
    setManualAddError('')
    try {
      const saved = await onAddTranslation(data)
      if (manualAddRequestRef.current !== request || !form.isConnected) return
      if (!saved) {
        setManualAddError('译文新增失败，输入已保留，可修改后重试。')
        return
      }
      form.reset()
      refreshAssets()
    } catch (error) {
      if (manualAddRequestRef.current === request && form.isConnected) setManualAddError(`译文新增失败：${errorText(error)} 输入已保留。`)
    } finally {
      if (manualAddRequestRef.current === request) {
        manualAddRequestRef.current = null
        setManualAddPending(false)
      }
    }
  }

  function toggleDisplayLanguage(code: LanguageCode) {
    setPage(1)
    setDisplayLanguages((value) => value.includes(code) ? value.filter((item) => item !== code) : [...value, code])
  }

  async function deleteAllLanguages(row: WideTranslationRow): Promise<boolean> {
    setMutationError('')
    const query = new URLSearchParams({ source_key: row.source_key })
    try {
      const summary = await api<{ count: number; languages: LanguageCode[]; revision: string }>(
        `/api/projects/${project.id}/translations/by-source-key?${query.toString()}`,
        undefined,
        '读取译文语言范围',
      )
      if (!summary.count) {
        refreshAssets()
        return false
      }
      const labels = summary.languages.map((language) => languageSpec(language).short)
      const approved = await confirm(
        `将删除当前译文的 ${labels.join('、')}，共 ${summary.count} 条语言记录。此操作不可撤销。`,
        { title: '删除全部语言', confirmLabel: '删除全部', cancelLabel: '取消', tone: 'warn' },
      )
      if (!approved) return false
      query.set('expected_revision', summary.revision)
      const result = await api<{ deleted_count: number }>(
        `/api/projects/${project.id}/translations/by-source-key?${query.toString()}`,
        { method: 'DELETE' },
        '删除译文全部语言',
      )
      refreshAssets()
      return result.deleted_count > 0
    } catch (error) {
      if (isArchiveRevisionConflict(error)) {
        refreshAssets()
        setMutationError('归档内容已变化，已刷新列表；请重新确认删除范围。')
      } else {
        setMutationError(`删除全部语言失败：${errorText(error)}`)
      }
      return false
    }
  }

  async function loadLatestTranslationRow(row: WideTranslationRow): Promise<TranslationLatestRow> {
    const query = new URLSearchParams({ q: row.source, page_size: '200', languages: supportedLanguages.map((language) => language.code).join(',') })
    let latestRevision = ''
    for (let currentPage = 1, totalPages = 1; currentPage <= totalPages; currentPage += 1) {
      query.set('page', String(currentPage))
      const latest = await api<{ rows: WideTranslationRow[]; revision: string; total_pages: number }>(
        `/api/projects/${project.id}/translations/wide?${query.toString()}`,
        undefined,
        '读取译文归档最新内容',
      )
      const latestRow = latest.rows.find((item) => item.source_key === row.source_key)
      if (latestRow) return { row: latestRow, revision: latest.revision }
      latestRevision = latest.revision
      totalPages = latest.total_pages
    }
    return { row: null, revision: latestRevision }
  }

  async function saveWideRow(row: WideTranslationRow, draft: TranslationWideDraft, targetLanguages: LanguageCode[], expectedRevision: string): Promise<AssetSaveResult> {
    setMutationError('')
    const targets = targetLanguages.reduce<Record<string, string>>((result, language) => {
      if (row.translations[language]?.record) result[language] = draft.targets[language] || ''
      return result
    }, {})
    try {
      await api(
        `/api/projects/${project.id}/translations/by-source-key?${new URLSearchParams({ source_key: row.source_key }).toString()}`,
        {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            expected_revision: expectedRevision,
            shared: { entry_key: draft.entry_key, source: draft.source, note: draft.note },
            targets,
          }),
        },
        '保存译文多语言行',
      )
      refreshAssets()
      return 'saved'
    } catch (error) {
      if (isArchiveRevisionConflict(error)) {
        return 'conflict'
      } else {
        setMutationError(`保存译文失败：${errorText(error)}`)
      }
      return 'failed'
    }
  }

  function openImport(event: React.MouseEvent<HTMLButtonElement>) {
    importTriggerRef.current = event.currentTarget
    setImportOpen(true)
  }

  function closeImport() {
    setImportOpen(false)
    requestAnimationFrame(() => importTriggerRef.current?.focus())
  }

  return (
    <div className="card">
      <div className="card-title">
        <div className="left">项目译文归档（{searchQuery.trim() ? assetRows.totalRows : unfilteredTotal} 条原文）</div>
        <div className="card-actions">
          {canCurate ? <button type="button" className="btn btn-primary btn-sm" onClick={openImport}>导入译文</button> : null}
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => setExportOpen((value) => !value)}>{exportOpen ? '收起导出' : '导出'}</button>
        </div>
      </div>
      <WideTableSearchBar
        testId="archive-search"
        value={searchQuery}
        onChange={(value) => { setSearchQuery(value); setPage(1) }}
        totalRows={unfilteredTotal}
        filteredRows={assetRows.totalRows}
        placeholder="搜索编号、中文、译文或备注"
      />
      {exportOpen ? <TranslationArchiveExportPanel project={project} exportLanguage={exportLanguage} setExportLanguage={setExportLanguage} /> : null}
      <ActionStatus status={status} busy={busy} />
      {assetRows.loading ? <div className="muted-left" role="status">正在读取译文归档…</div> : null}
      {assetRows.error ? <div className="info-line warn" role="alert">译文归档读取失败：{assetRows.error}</div> : null}
      {mutationError ? <div className="info-line warn" role="alert">{mutationError}</div> : null}
      {importOpen && canCurate ? (
        <ArchiveImportFlow
          project={project}
          kind="translations"
          defaultLanguage={selectedLanguage}
          initialArtifact={archiveArtifact}
          onReadback={async (readbackProject) => { await onImportArchive(null, { readbackOnly: true, readbackProject }); refreshAssets() }}
          onClose={closeImport}
        />
      ) : null}
      {!assetRows.loading && !assetRows.totalRows && !searchQuery.trim() ? (
        <div className="empty-action-card asset-empty-state" data-testid="archive-empty-state">
          <div>
            <strong>还没有译文归档</strong>
            <span>可导入已有译文表，或先运行 QA。标准交付会写入可信归档；带问题交付也会归档，并明确标记为“待复核”。</span>
          </div>
          <div className="row-actions compact-actions">
            {canCurate ? <button type="button" className="btn btn-primary btn-sm" onClick={openImport}>导入译文</button> : null}
            {onGoQA ? <button type="button" className="btn btn-ghost btn-sm" onClick={onGoQA}>去校对</button> : null}
          </div>
        </div>
      ) : null}
      {canCurate ? (
        <details className="manual-maintenance" data-testid="manual-archive-tools">
          <summary>手动维护归档</summary>
          <form key={project.id} className="manual-add-form" aria-busy={manualAddPending} onSubmit={(event) => {
            event.preventDefault()
            void addManualTranslation(event.currentTarget)
          }}>
            <fieldset className="manual-add-fields" disabled={manualAddPending}>
              <div className="glossary-form">
                <input name="entry_key" placeholder="编号（可选）" />
                <input name="source" placeholder="中文原文" required />
                <input name="target" placeholder={lang.targetHeader} />
                <input name="note" placeholder="备注" />
                <input name="language" type="hidden" value={selectedLanguage} />
                <button className="btn btn-primary btn-sm">{manualAddPending ? '正在新增…' : `+ 新增 ${lang.short}`}</button>
              </div>
              <div className="language-inline-select">
                <span>新增语言：</span>
                <LanguageSelector selectedLanguage={selectedLanguage} setSelectedLanguage={setSelectedLanguage} />
              </div>
            </fieldset>
            {manualAddError ? <div className="info-line warn" role="alert">{status.startsWith('译文新增失败：') ? `${status} 输入已保留。` : manualAddError}</div> : null}
          </form>
        </details>
      ) : null}
      {assetRows.totalRows || searchQuery.trim() ? (
        <>
          <WideTableLanguageControls
            testIdPrefix="archive"
            availableLanguages={availableDisplayLanguages}
            selectedLanguages={displayLanguages}
            onToggle={toggleDisplayLanguage}
          />
          <div className="table-scroll asset-table-scroll">
            <table className="glossary-table translation-archive-table translation-wide-table">
              <thead>
                <tr>
                  <th>编号</th>
                  <th>中文</th>
                  {visibleLanguages.map((code) => {
                    const spec = languageSpec(code)
                    return (
                      <React.Fragment key={code}>
                        <th>{spec.targetHeader}</th>
                      </React.Fragment>
                    )
                  })}
                  <th>来源</th>
                  <th>备注</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <WideTranslationEntryRow
                    key={row.source_key}
                    row={row}
                    revision={assetRows.revision}
                    visibleLanguages={visibleLanguages}
                    canCurate={canCurate}
                    selectedLanguage={selectedLanguage}
                    onSave={saveWideRow}
                    onLoadLatest={loadLatestTranslationRow}
                    onDelete={onDeleteTranslation}
                    onDeleteAll={deleteAllLanguages}
                    onChanged={refreshAssets}
                  />
                ))}
                {!assetRows.loading && !rows.length ? <tr><td colSpan={colSpan} className="muted">暂无匹配结果</td></tr> : null}
              </tbody>
            </table>
          </div>
          <WideTablePager testIdPrefix="archive" page={page} totalRows={assetRows.totalRows} onPageChange={setPage} />
        </>
      ) : null}
    </div>
  )
}

export const TranslationArchiveTab = React.memo(TranslationArchiveTabImpl)

export function TranslationArchiveExportPanel({
  project,
  exportLanguage,
  setExportLanguage
}: {
  project: Project
  exportLanguage: LanguageCode | 'all'
  setExportLanguage: (language: LanguageCode | 'all') => void
}) {
  const suffix = exportLanguage === 'all' ? '' : `&language=${exportLanguage}`
  const label = exportLanguage === 'all' ? '全部语言' : languageSpec(exportLanguage).short
  return (
    <div className="glossary-tools-panel">
      <div className="action-card">
        <div className="inline-form">
          <label>
            <span>导出范围</span>
            <select value={exportLanguage} onChange={(event) => setExportLanguage(event.target.value as LanguageCode | 'all')}>
              <option value="all">全部语言</option>
              {supportedLanguages.map((language) => <option key={language.code} value={language.code}>{language.short}</option>)}
            </select>
          </label>
        </div>
        <div className="row-actions">
          <a className="btn btn-ghost" href={`/api/projects/${project.id}/translations/export?format=xlsx${suffix}`}>导出 {label} XLSX</a>
          <a className="btn btn-ghost" href={`/api/projects/${project.id}/translations/export?format=csv${suffix}`}>导出 {label} CSV</a>
        </div>
      </div>
    </div>
  )
}

function WideTranslationEntryRowImpl({
  row,
  revision,
  visibleLanguages,
  canCurate = true,
  selectedLanguage,
  onSave,
  onLoadLatest,
  onDelete,
  onDeleteAll,
  onChanged,
}: {
  row: WideTranslationRow
  revision: string
  visibleLanguages: LanguageCode[]
  canCurate?: boolean
  selectedLanguage: LanguageCode
  onSave: (row: WideTranslationRow, draft: TranslationWideDraft, targetLanguages: LanguageCode[], expectedRevision: string) => Promise<AssetSaveResult>
  onLoadLatest: (row: WideTranslationRow) => Promise<TranslationLatestRow>
  onDelete: (entry: TranslationEntry) => Promise<boolean>
  onDeleteAll: (row: WideTranslationRow) => Promise<boolean>
  onChanged: () => void
}) {
  const [editing, setEditing] = useState(false)
  const [actionBusy, setActionBusy] = useState(false)
  const [draft, setDraft] = useState(() => translationRowDraft(row))
  const loadedLanguages = useRef(new Set(Object.keys(row.translations)))
  const [editRevision, setEditRevision] = useState(revision)
  const [conflict, setConflict] = useState(false)
  const [latest, setLatest] = useState<TranslationLatestRow | null>(null)
  const [latestError, setLatestError] = useState('')
  const pending = useRef(false)

  useEffect(() => {
    if (!editing) {
      setDraft(translationRowDraft(row))
      loadedLanguages.current = new Set(Object.keys(row.translations))
      return
    }
    // Newly displayed languages need their saved values, without replacing an existing draft.
    const addedLanguages = supportedLanguages.filter(({ code }) => row.translations[code] && !loadedLanguages.current.has(code))
    if (addedLanguages.length) {
      setDraft((value) => ({
        ...value,
        targets: addedLanguages.reduce((targets, { code }) => ({ ...targets, [code]: row.translations[code]!.target }), value.targets),
      }))
      addedLanguages.forEach(({ code }) => loadedLanguages.current.add(code))
    }
  }, [editing, row.source_key, row.entry_key, row.source, row.note, JSON.stringify(row.translations)])

  function beginEditing() {
    setDraft(translationRowDraft(row))
    loadedLanguages.current = new Set(Object.keys(row.translations))
    setEditRevision(revision)
    setConflict(false)
    setLatest(null)
    setLatestError('')
    setEditing(true)
  }

  function cancelEditing() {
    setDraft(translationRowDraft(row))
    setConflict(false)
    setLatest(null)
    setLatestError('')
    setEditing(false)
  }

  async function readLatest() {
    setLatest(null)
    setLatestError('')
    try {
      setLatest(await onLoadLatest(row))
    } catch (error) {
      setLatestError(`最新内容读取失败：${errorText(error)}。你的草稿仍保留。`)
    }
  }

  async function save(useDraft = false) {
    if (pending.current || (conflict && (!useDraft || !latest?.row))) return
    pending.current = true
    setActionBusy(true)
    try {
      const result = await onSave(row, draft, visibleLanguages, useDraft ? latest!.revision : editRevision)
      if (result === 'saved') {
        setConflict(false)
        setEditing(false)
      } else if (result === 'conflict') {
        setConflict(true)
        await readLatest()
      }
    } finally {
      pending.current = false
      setActionBusy(false)
    }
  }

  function adoptLatest() {
    if (!latest?.row || actionBusy) return
    setDraft(translationRowDraft(latest.row))
    loadedLanguages.current = new Set(Object.keys(latest.row.translations))
    setEditRevision(latest.revision)
    setConflict(false)
    setLatest(null)
    onChanged()
  }

  async function retryReadLatest() {
    if (pending.current) return
    pending.current = true
    setActionBusy(true)
    try {
      await readLatest()
    } finally {
      pending.current = false
      setActionBusy(false)
    }
  }

  async function removeCurrentLanguage() {
    const currentRecord = row.translations[selectedLanguage]?.record
    if (!currentRecord) return
    setActionBusy(true)
    try {
      if (await onDelete(currentRecord)) onChanged()
    } finally {
      setActionBusy(false)
    }
  }

  async function removeAllLanguages() {
    setActionBusy(true)
    try {
      await onDeleteAll(row)
    } finally {
      setActionBusy(false)
    }
  }

  function sharedCell(key: 'entry_key' | 'source' | 'note') {
    if (!editing) return <span className="readonly-cell">{row[key] || '-'}</span>
    return <input className="cell-input" value={draft[key]} disabled={actionBusy} onChange={(event) => setDraft((value) => ({ ...value, [key]: event.target.value }))} />
  }

  function targetCell(code: LanguageCode) {
    if (!editing) return <span className="readonly-cell">{row.translations[code]?.target || '-'}</span>
    if (!row.translations[code]?.record) {
      return <input className="cell-input" value="" disabled aria-label={`${languageSpec(code).short} 无归档记录`} title="无该语言记录，请先手动新增" placeholder="无该语言记录" />
    }
    return <input className="cell-input" value={draft.targets[code] || ''} disabled={actionBusy} onChange={(event) => setDraft((value) => ({ ...value, targets: { ...value.targets, [code]: event.target.value } }))} />
  }

  const latestDraft = latest?.row ? translationRowDraft(latest.row) : null
  const differences = latestDraft ? [
    ...(['entry_key', 'source', 'note'] as const).map((key) => ({
      label: { entry_key: '编号', source: '中文', note: '备注' }[key],
      remote: latestDraft[key],
      local: draft[key],
    })),
    ...visibleLanguages.map((language) => ({ label: languageSpec(language).short, remote: latestDraft.targets[language], local: draft.targets[language] })),
  ].filter((item) => item.remote !== item.local) : []

  return (
    <>
    <tr className={row.conflicts.length ? 'has-conflict' : ''}>
      <td>{sharedCell('entry_key')}{row.conflicts.length ? <span className="conflict-badge" title={row.conflicts.map((item) => `${item.field}: ${item.values.join(' / ')}`).join('\n')}>字段冲突</span> : null}</td>
      <td>{sharedCell('source')}</td>
      {visibleLanguages.map((code) => (
        <React.Fragment key={code}>
          <td>{targetCell(code)}</td>
        </React.Fragment>
      ))}
      <td>
        <div className="provenance-list">
          {rowRecords<TranslationEntry>(row).map((record) => (
            <ArchiveProvenanceBadge key={record.id} sourceType={record.source_type} reviewStatus={record.review_status} languageLabel={languageSpec(record.language).short} />
          ))}
        </div>
      </td>
      <td>{sharedCell('note')}</td>
      <td>
        <div className="table-actions">
          {canCurate ? (
            <>
              {editing ? (
                <>
                  <button type="button" className="btn btn-primary btn-sm" disabled={actionBusy || conflict} onClick={() => void save()}>保存</button>
                  {!conflict ? <button type="button" className="btn btn-sm" disabled={actionBusy} onClick={cancelEditing}>取消</button> : null}
                </>
              ) : (
                <button type="button" className="btn btn-sm" disabled={actionBusy} onClick={beginEditing}>编辑</button>
              )}
              <button
                type="button"
                className="btn btn-sm"
                aria-label={`删除当前语言（${languageSpec(selectedLanguage).short}）`}
                disabled={actionBusy || conflict || !row.translations[selectedLanguage]?.record}
                onClick={() => void removeCurrentLanguage()}
              >
                删 {languageSpec(selectedLanguage).short}
              </button>
              <button
                type="button"
                className="btn btn-sm btn-danger"
                aria-label="删除全部语言"
                disabled={actionBusy || conflict}
                onClick={() => void removeAllLanguages()}
              >
                删全部
              </button>
            </>
          ) : null}
        </div>
      </td>
    </tr>
    {conflict ? <tr data-testid="translation-edit-conflict">
      <td colSpan={5 + visibleLanguages.length}>
        <div className="warn-line" role="alert">译文归档已有更新，你的草稿已保留。请核对最新内容后选择处理方式。</div>
        {actionBusy ? <div className="muted-left" role="status">正在读取最新内容…</div> : null}
        {latestError ? <div className="info-line warn" role="alert">{latestError}</div> : null}
        {latest && !latest.row ? <div className="info-line warn">原记录已删除或中文已变更，无法直接重新保存。请保留所需草稿，再返回列表定位记录。</div> : null}
        {latestDraft ? <>
          {differences.length ? <table aria-label="译文归档冲突对照">
            <thead><tr><th>字段</th><th>服务器最新</th><th>我的草稿</th></tr></thead>
            <tbody>{differences.map((item) => <tr key={item.label}><td>{item.label}</td><td>{item.remote || '（空）'}</td><td>{item.local || '（空）'}</td></tr>)}</tbody>
          </table> : <div className="muted-left">当前记录内容与你的草稿一致；本次更新来自归档的其他记录。</div>}
        </> : null}
        <div className="row-actions wrap">
          {latest?.row ? <>
            <button type="button" className="btn btn-ghost btn-sm" disabled={actionBusy} onClick={adoptLatest}>采用最新内容</button>
            <button type="button" className="btn btn-primary btn-sm" disabled={actionBusy} onClick={() => void save(true)}>用我的草稿重新保存</button>
          </> : <button type="button" className="btn btn-ghost btn-sm" disabled={actionBusy} onClick={() => void retryReadLatest()}>重试读取最新内容</button>}
          <button type="button" className="btn btn-ghost btn-sm" disabled={actionBusy} onClick={() => { cancelEditing(); onChanged() }}>放弃草稿并刷新列表</button>
        </div>
      </td>
    </tr> : null}
    </>
  )
}

export const WideTranslationEntryRow = React.memo(WideTranslationEntryRowImpl)
